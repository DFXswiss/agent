"""The chooser's rights count (ADR-098 section 3): a mode whose chooser lost `wg:write` is switched off.

A driver's operations act with the task's access and name the chooser for the audit only (ADR-636), but a mode must
not outlive its chooser's write access to the workgroup (ADR-098 section 3). A person loses write access to a
workgroup or leaves an organization only through the organization's membership log, so the subscriber of
`log.appended` (`org_id`) is the moment to look: every mode that is on for a task of the organization whose
`chosen_by` no longer holds `wg:write` on the task's workgroup (`agent_hub.orgs.rights.can`: removed, access revoked
or narrowed to `read`, the workgroup archived) is switched off with the reason `chooser_left` by the hub
(`modes.store.switch_off`, audit `task.mode_off`), with the `task` frame and `reconcile {}` to the task's devices after
the commit. A mode the hub itself switched on (way `hub`, `agent_hub.coordinator.enrol`) has no chooser whose rights
count, so it stays. The task of a mode `coordinator` is noted for the job `coordinator.step`
(`agent_hub.coordinator.noted`), so its session learns that it leads its pull requests itself again.

Each mode is switched off in a transaction of its own, which reads the chooser's right again under the task's lock
(`_ended`), so the global audit lock is held for one of them and never for the pass. The transaction never waits for the
mode's row, which a decision of the coordinator holds while it waits for the audit lock (`modes.store`): it is rolled
back then and tried again after `HELD_SECONDS`, at most `HELD_TRIES` times, far longer than a decision takes. A mode
still held after that is logged as an error, and so is one whose switch-off fails; neither stops the others.

Like `agent_hub.device.signals` the subscriber reads with the pool of the bound hub context and queues the work on one
background thread (`wait` drains it); without a bound context it does nothing (the next append looks again). A failure
is logged and never affects the append.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub import signals
from agent_hub.coordinator import noted
from agent_hub.db.pool import transaction
from agent_hub.device import signals as device_signals
from agent_hub.http import timing
from agent_hub.modes import store
from agent_hub.modes.choice import announce
from agent_hub.orgs import rights
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, TaskRow, lock_task

LOG = logging.getLogger("agent_hub.modes")
HELD_SECONDS = 0.2
"""The wait before the modes another transaction held are tried again, in which no lock is held."""
HELD_TRIES = 50
"""How often a held mode is tried (ten seconds in all): a decision holds its row for far less than a second."""
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="modes-chooser")
_pending: list[Future[None]] = []
_CHOSEN = (
    "SELECT chosen_by FROM hub.task_mode WHERE task_id = %s AND mode = %s AND state = 'on' AND way <> %s"
    " FOR UPDATE NOWAIT"
)
"""The chooser of a mode that is on, its row held and never waited for (module docstring)."""


def left(connection: Any, org_id: UUID) -> list[tuple[UUID, str]]:
    """Every mode of the org's tasks whose chooser lost `wg:write`, by the task and the mode's name, read without a
    lock."""
    rows = connection.execute(
        "SELECT m.task_id, m.mode, m.chosen_by, t.wg_id FROM hub.task_mode m JOIN hub.task t ON t.id = m.task_id"
        " WHERE t.org_id = %s AND m.state = 'on' AND m.way <> %s ORDER BY m.task_id, m.mode",
        (org_id, store.HUB_WAY),
    ).fetchall()
    return [
        (task_id, mode)
        for task_id, mode, chooser, wg_id in rows
        if not rights.can(connection, chooser, rights.WG_WRITE, wg_id=wg_id)
    ]


def _switch_off(context: Any, task_id: UUID, mode: str) -> None:
    """The mode off unless its chooser may write (again), in a transaction of its own (module docstring)."""
    effects = Effects()
    with transaction(context.pool) as connection:
        task = cast(TaskRow, lock_task(connection, task_id))  # a task is never deleted (E-66)
        row = connection.execute(_CHOSEN, (task_id, mode, store.HUB_WAY)).fetchone()
        if row is None or rights.can(connection, row[0], rights.WG_WRITE, wg_id=task.wg_id):
            return
        store.switch_off(connection, task, mode, actor=HUB, now=context.clock(), reason=store.CHOOSER_LEFT)
        announce(connection, effects, task)
    effects.flush()
    if mode == store.COORDINATOR:
        noted.note_task(task_id)  # a pull request the hub led is its task's own again (ADR-1517)


def _ended(context: Any, task_id: UUID, mode: str) -> bool:
    """`_switch_off` of one mode; whether it is done with: False while another transaction holds the mode's row, True
    also for a failure, which is logged."""
    try:
        _switch_off(context, task_id, mode)
    except psycopg.errors.LockNotAvailable:
        return False
    except Exception:
        LOG.error("mode %s of task=%s could not be switched off", mode, task_id, exc_info=True)
    return True


def run(context: Any, org_id: UUID) -> None:
    """One revocation pass for the org (module docstring)."""
    if context.pool.closed:
        return
    try:
        with transaction(context.pool) as connection:
            due = left(connection, org_id)
    except Exception:
        LOG.error("modes of a chooser without write access could not be switched off", exc_info=True)
        return
    for tried in range(HELD_TRIES):
        if tried:
            time.sleep(HELD_SECONDS)
        due = [(task_id, mode) for task_id, mode in due if not _ended(context, task_id, mode)]
        if not due:
            return
    for task_id, mode in due:
        LOG.error("mode %s of task=%s could not be switched off: its row stays held", mode, task_id)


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
