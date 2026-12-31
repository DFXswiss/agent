"""After-commit work of the sessions area on internal signals (ADR-027 section 4; ADR-4581).

- `device.presence` (`device_id`, `online`; `agent_hub.stream.presence`) and `device.retired` (`device_id`;
  `agent_hub.platform.retire`): a device went away, returned or was retired. Whether a running operation of a resting
  session counts for its task depends on that device (`agent_hub.sessions.derive.works_sql`), and neither a session
  nor an operation of the task is written then. So the states of the tasks with a running operation of a session on
  the device follow now (`agent_hub.sessions.taskstate.settle_all`), with their `task` frames and attention records,
  and no reader waits for an interval. The same holds for a task whose session on the device is being woken for the end
  of a step (ADR-4685): its record says whether that device can be asked at all (`blocked/wake_pending` or
  `blocked/wake_unknown`). Then the records follow that depend on the device while no task state does: a turn, a start,
  a waiting prompt or a running test there (`agent_hub.attention.signals.follow_device`, ADR-4783).

The work runs on the notification worker with the hub context it is bound to (`agent_hub.notifications.signals`), so a
failure is logged and never reaches the emitter. One statement reads the tasks, from the running operations (the
partial index `operation_task_running`) to their sessions; they are settled `BATCH` per transaction under the global
audit lock, taken before the task rows as every writer of an operation's state takes it. A batch that fails is logged
and leaves the batches after it their turn: the job of the operations compares the stored states beside this path, logs
what it still had to correct and derives it again (`agent_hub.operations.jobs.settle_lagging`).

The worker's queue is bounded by the devices it names, not by how often they are named (as the entries of
`agent_hub.scheduler.signals`): a signal adds its device to `_pending` under `_lock`, and only a device that was not
pending queues a piece of work. The work takes the device off before it reads, so a signal that comes while it runs
is pending again and gives one more pass, which reads the device as it is then. A device that flaps while the worker
waits for the audit lock therefore costs one pass, not one per signal. A signal without a bound context queues nothing
and leaves nothing pending. Work the worker drops because the pool of its context is closed leaves its device pending:
that process ends, and the comparison of the job finds its tasks in the process that follows. The wait for the audit
lock itself is the one of every audited writer of the hub (`agent_hub.audit.chain.wait_audit_lock`), on the worker's
thread and outside every request.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from agent_hub import signals
from agent_hub.attention import signals as records
from agent_hub.audit.chain import wait_audit_lock
from agent_hub.notifications import signals as worker
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, settle_all

LOG = logging.getLogger("agent_hub.sessions")
BATCH = 10
"""Tasks per transaction: every audited writer waits while their states follow under the audit lock."""
DEVICE_TASKS = (
    "WITH waited AS MATERIALIZED (SELECT o.session_id FROM hub.operation o"
    " WHERE o.state IN ('accepted', 'executing')"
    " UNION SELECT p.session_id FROM hub.session_ping p WHERE p.next_at < 'infinity')"
    " SELECT DISTINCT r.task_id FROM waited JOIN hub.session r ON r.id = waited.session_id"
    " WHERE r.device_id = %s ORDER BY r.task_id"
)
"""The tasks with a running operation of a session on the device, and those of which a session on the device is being
woken for the end of a step (ADR-4685). The statement starts from the running operations, read once by the partial index
`operation_task_running`, whose predicate names the same literal states, and from the open wakes, read once by the
partial index `session_ping_due`, and reaches each of their sessions by its primary key: the materialized part keeps the
planner from starting at every session that was ever placed on the device (`session_device`), which grows with the
device's history (`tests/platform/hub/operations/test_task_state_timing.py` holds the plan and measures it)."""
_lock = threading.Lock()
_pending: set[UUID] = set()
"""The devices whose tasks a queued piece of work has yet to read (module docstring)."""


def follow_device(context: Any, device_id: UUID) -> int:
    """Derive again the tasks that depend on the device (`DEVICE_TASKS`); how many tasks it looked at. A batch that
    fails is logged with its tasks and does not end the batches after it (module docstring)."""
    with context.pool.connection() as connection:
        tasks = [row[0] for row in connection.execute(DEVICE_TASKS, (device_id,)).fetchall()]
    for start in range(0, len(tasks), BATCH):
        batch = tasks[start : start + BATCH]
        effects = Effects()
        try:
            with context.pool.connection() as connection, connection.transaction():
                wait_audit_lock(connection)
                settle_all(connection, batch, context.clock(), HUB, effects)
        except Exception:
            LOG.error(
                "sessions.follow_device_failed device=%s tasks=%s",
                device_id,
                ",".join(str(task) for task in batch),
                exc_info=True,
            )
            continue
        effects.flush()
    return len(tasks)


def on_device(_name: str, ids: Mapping[str, Any]) -> None:
    """`device.presence` and `device.retired`: the task states that depend on the device follow, one pending piece of
    work per device (module docstring)."""
    device = UUID(str(ids["device_id"]))

    def work(context: Any) -> None:
        with _lock:
            _pending.discard(device)
        follow_device(context, device)
        records.follow_device(context, device)

    with _lock:
        if device in _pending:
            return
        _pending.add(device)
    if not worker.queue(work):
        with _lock:  # no context is bound: nothing was queued, and the next signal must queue again
            _pending.discard(device)


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {
    "device.presence": [on_device],
    "device.retired": [on_device],
}
