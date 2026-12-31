"""Jobs of the monitor area (ADR-027 section 4; ADR-940 sections 3, 6 and 7).

`monitor.sweep` every `SWEEP_INTERVAL_SECONDS`: first the runs and wakes of monitors that may no longer run are ended
(`store.end_orphans`); then for every task with the mode on that is not closed, in its own transaction with the task
locked first (`store.sweep`): the daily cost cap, a run that was not reported in time, a monitor none of whose runs was
reported for too long (the monitor of the monitors) and the next run that is due, and - in the same transaction - the
placement of the task's main session for a due run while it has no live one, again after a failed one with a backoff
and a cap (`agent_hub.monitorops.placement`, P2 and ADR-1495), and after it the dead-man alert to the owner's hosted
orchestrator (`agent_hub.monitorops.deadman`, ADR-1495). The notices go to the owners after each commit, the `task`
frame of a changed monitor state to the browsers of the org - built after the placement in that transaction, so it
carries the current row, and left out when the placement recorded the task's frame itself; a device that got a run or a
wake is told (`reconcile {}`), a device a session was placed on gets its start hint, and the device that is to hand a
notice, a restart prompt or a dead-man message gets `notice_now`. Last, for every owner whose notices or dead-man
messages wait while the newest main session of the owner's hosted orchestrator has ended, that session is placed again,
each in its own transaction with the orchestrator's task locked (`agent_hub.monitorops.orchestrator`, ADR-1495).
A task or an orchestrator the pass would change nothing for takes no lock (`moves`, `orchestrator.wanted`). A step
waits for a lock only for a moment; one left over comes first in a pass that follows soon (`agent_hub.jobs.turns`,
ADR-4716 section 7).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.jobs.turns import Turns, bound
from agent_hub.monitor import store
from agent_hub.monitorops import deadman, messages, orchestrator, placement
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.notifications.rules import publish_rows
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import read_task

SWEEP_INTERVAL_SECONDS = 15.0
ORPHANS: Turns[str] = Turns("monitor.sweep")
"""The step that ends the runs and wakes nothing may run any more, when another transaction's lock left it over."""
SWEPT: Turns[UUID] = Turns("monitor.sweep")
"""The monitored tasks another transaction's lock left over."""
HEALED: Turns[tuple[UUID, UUID]] = Turns("monitor.sweep")
"""The owners' orchestrators another transaction's lock left over."""


def sweep(context: Any) -> int:
    """One pass (module docstring); the number of runs and wakes it told a device of."""
    now = context.clock()
    online = context.config.device_online_seconds
    with ORPHANS.round() as first, first.step("orphans") as wait_ms, transaction(context.pool) as connection:
        bound(connection, wait_ms)
        store.end_orphans(connection, now)
    with transaction(context.pool) as connection:
        tasks = store.candidates(connection)
    moved: list[UUID] = []
    waiting = Effects()
    for task_id in tasks:
        with transaction(context.pool) as connection:
            if moves(connection, task_id, now):
                moved.append(task_id)
                continue
            devices = messages.restart_devices(connection, task_id)
        for device in sorted(set(devices)):
            waiting.hint(device, NOTICE_HINT, {})
    waiting.flush()
    told = 0
    with SWEPT.round() as pass_:
        for task_id in pass_.turns(moved):
            with pass_.step(task_id) as wait_ms:
                told += _sweep_task(context, task_id, now, online, wait_ms)
    heal_orchestrators(context, now, online)
    return told


def moves(connection: Any, task_id: UUID, now: datetime) -> bool:
    """Whether the step of a monitored task would write something, by the conditions of its parts read without a lock
    (ADR-4716 section 7). Most monitors have nothing to do in most passes, and each took the global audit lock before.
    The answer is a look, not the decision: the step reads everything again under the locks."""
    task, monitor = read_task(connection, task_id), store.load(connection, task_id)
    if task is None or monitor is None or not store.active(connection, task):
        return False
    return (
        store.moves(connection, monitor, now)
        or placement.wanted(connection, monitor, now) is not None
        or deadman.moves(connection, monitor, now)
    )


def _sweep_task(context: Any, task_id: UUID, now: datetime, online: int, wait_ms: int) -> int:
    """One monitored task in its own transaction and what goes out after its commit (module docstring); the number of
    runs and wakes it told a device of. A lock held longer than `wait_ms` is raised (`SWEPT`)."""
    effects = Effects()
    with transaction(context.pool) as connection:
        bound(connection, wait_ms)
        swept = store.sweep(connection, task_id, now)
        placed = placement.place(connection, task_id, now, online_seconds=online, effects=effects)
        # the dead-man alert after the placement, so its "Neustart läuft|gescheitert" knows this sweep's placement
        notified = [*swept.notified, *deadman.sweep(connection, task_id, now)]
        notified += messages.restart_devices(connection, task_id)
        # built after the placement, so the last `task` frame is the current row; a placement recorded it already
        frame = None if placed or swept.before is None else store.changed_frame(connection, *swept.before)
    if frame is not None:
        effects.org_frame(frame["org_id"], "task", frame)
    for device in swept.devices:
        effects.hint(device, "reconcile", {})
    for device in sorted(set(notified)):
        effects.hint(device, NOTICE_HINT, {})
    effects.flush()
    publish_rows(swept.notices, context.pool)
    return len(swept.devices)


def heal_orchestrators(context: Any, now: datetime, online: int) -> int:
    """Place the hosted orchestrators whose notices wait while their newest main session has ended
    (`agent_hub.monitorops.orchestrator`), each in its own transaction; the number placed."""
    with transaction(context.pool) as connection:
        found = orchestrator.candidates(connection)
        waiting = [pair for pair in found if orchestrator.wanted(connection, pair[1], now) is not None]
    placed = 0
    with HEALED.round() as pass_:
        for owner, task_id in pass_.turns(waiting):
            effects = Effects()
            with pass_.step((owner, task_id)) as wait_ms:
                with transaction(context.pool) as connection:
                    bound(connection, wait_ms)
                    created = orchestrator.place(
                        connection, owner, task_id, now, online_seconds=online, effects=effects
                    )
                effects.flush()
                placed += created is not None
    return placed


JOBS = (Job("monitor.sweep", SWEEP_INTERVAL_SECONDS, sweep, wakeable=True),)
