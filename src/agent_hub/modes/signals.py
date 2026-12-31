"""The chooser's rights count (ADR-098 section 3): a mode whose chooser lost `wg:write` is switched off.

A driver's operations act with the task's access and name the chooser for the audit only (ADR-636), but a mode must
not outlive its chooser's write access to the workgroup (ADR-098 section 3). A person loses write access to a
workgroup or leaves an organization only through the organization's membership log, so the subscriber of
`log.appended` (`org_id`) is the moment to look: every mode that is on for a task of the organization whose
`chosen_by` no longer holds `wg:write` on the task's workgroup (`agent_hub.orgs.rights.can`: removed, access revoked
or narrowed to `read`, the workgroup archived) is switched off with the reason `chooser_left` by the hub
(`modes.store.switch_off`, audit `task.mode_off`), with the `task` frame and `reconcile {}` to the task's devices after
the commit. A mode the hub itself switched on (way `hub`, `agent_hub.coordinator.enrol`) has no chooser whose rights
count, so it stays.

Like `agent_hub.device.signals` the subscriber reads with the pool of the bound hub context and queues the work on one
background thread (`wait` drains it); without a bound context it does nothing (the next append looks again). A failure
is logged and never affects the append.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, cast
from uuid import UUID

from agent_hub import signals
from agent_hub.db.pool import transaction
from agent_hub.device import signals as device_signals
from agent_hub.http import timing
from agent_hub.jobs import wake
from agent_hub.modes import store
from agent_hub.modes.choice import announce
from agent_hub.openpulls import SWEEP_JOB
from agent_hub.orgs import rights
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, TaskRow, lock_task

LOG = logging.getLogger("agent_hub.modes")
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="modes-chooser")
_pending: list[Future[None]] = []


def revoke_left(connection: Any, org_id: UUID, now: Any, effects: Effects) -> int:
    """Switch off every mode of the org's tasks whose chooser lost `wg:write`; the number switched off."""
    rows = connection.execute(
        "SELECT m.task_id, m.mode, m.chosen_by, t.wg_id FROM hub.task_mode m JOIN hub.task t ON t.id = m.task_id"
        " WHERE t.org_id = %s AND m.state = 'on' AND m.way <> %s ORDER BY m.task_id, m.mode",
        (org_id, store.HUB_WAY),
    ).fetchall()
    count = 0
    for task_id, mode, chooser, wg_id in rows:
        if rights.can(connection, chooser, rights.WG_WRITE, wg_id=wg_id):
            continue
        task = cast(TaskRow, lock_task(connection, task_id))  # the row was just read with its task
        store.switch_off(connection, task, mode, actor=HUB, now=now, reason=store.CHOOSER_LEFT)
        announce(connection, effects, task)
        count += 1
    return count


def run(context: Any, org_id: UUID) -> None:
    """One revocation pass for the org (module docstring)."""
    if context.pool.closed:
        return
    try:
        effects = Effects()
        with transaction(context.pool) as connection:
            ended = revoke_left(connection, org_id, context.clock(), effects)
        effects.flush()
        if ended:
            wake(SWEEP_JOB)  # a pull request the hub led is its task's own again (ADR-1517)
    except Exception:
        LOG.error("modes of a chooser without write access could not be switched off", exc_info=True)


def on_log_appended(_name: str, ids: Mapping[str, Any]) -> None:
    """Queue a revocation pass of the org (never blocks the emitter)."""
    context = device_signals.bound()
    if context is None:
        return
    _pending[:] = [future for future in _pending if not future.done()]
    # the worker thread carries no context: its statements count under `signal modes` (agent_hub.http.timing)
    _pending.append(_worker.submit(timing.owned("signal", "modes", run), context, ids["org_id"]))


def wait() -> None:
    """Wait until every queued pass has run."""
    while _pending:
        _pending.pop(0).result()


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {"log.appended": [on_log_appended]}
