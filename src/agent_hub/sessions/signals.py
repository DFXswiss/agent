"""After-commit work of the sessions area on internal signals (ADR-027 section 4; ADR-4581).

- `device.presence` (`device_id`, `online`; `agent_hub.stream.presence`) and `device.retired` (`device_id`;
  `agent_hub.platform.retire`): a device went away, returned or was retired. Whether a running operation of a resting
  session counts for its task depends on that device (`agent_hub.sessions.derive.works_sql`), and neither a session
  nor an operation of the task is written then. So the states of the tasks with a running operation of a session on
  the device follow now (`agent_hub.sessions.taskstate.settle_all`), with their `task` frames and attention records,
  and no reader waits for an interval. The same holds for a task whose session on the device is being woken for the end
  of a step (ADR-4685): its record says whether that device can be asked at all (`blocked/wake_pending` or
  `blocked/wake_unknown`).

The work runs on the notification worker with the hub context it is bound to (`agent_hub.notifications.signals`), so a
failure is logged and never reaches the emitter. One statement reads the tasks, from the running operations (the
partial index `operation_task_running`) to their sessions; they are settled `BATCH` per transaction under the global
audit lock, taken before the task rows as every writer of an operation's state takes it. The job of the operations
compares the stored states beside this path and logs what it still finds (`agent_hub.operations.jobs.settle_lagging`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from agent_hub import signals
from agent_hub.audit.chain import wait_audit_lock
from agent_hub.notifications import signals as worker
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, settle_all

BATCH = 10
"""Tasks per transaction: every audited writer waits while their states follow under the audit lock."""
DEVICE_TASKS = (
    "SELECT o.task_id FROM hub.operation o JOIN hub.session r ON r.id = o.session_id"
    " WHERE o.state IN ('accepted', 'executing') AND r.device_id = %(device)s"
    " UNION SELECT r.task_id FROM hub.session_ping p JOIN hub.session r ON r.id = p.session_id"
    " WHERE p.next_at < 'infinity' AND r.device_id = %(device)s ORDER BY task_id"
)
"""The tasks with a running operation of a session on the device, read from the running operations by the partial
index `operation_task_running`, whose predicate names the same literal states, and those of which a session on the
device is being woken for the end of a step, read from the open wakes by the partial index `session_ping_due`."""


def follow_device(context: Any, device_id: UUID) -> int:
    """Derive again the tasks that depend on the device (`DEVICE_TASKS`); how many tasks it looked at."""
    with context.pool.connection() as connection:
        tasks = [row[0] for row in connection.execute(DEVICE_TASKS, {"device": device_id}).fetchall()]
    for start in range(0, len(tasks), BATCH):
        effects = Effects()
        with context.pool.connection() as connection, connection.transaction():
            wait_audit_lock(connection)
            settle_all(connection, tasks[start : start + BATCH], context.clock(), HUB, effects)
        effects.flush()
    return len(tasks)


def on_device(_name: str, ids: Mapping[str, Any]) -> None:
    """`device.presence` and `device.retired`: the task states that depend on the device follow."""
    device = UUID(str(ids["device_id"]))

    def work(context: Any) -> None:
        follow_device(context, device)

    worker.queue(work)


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {
    "device.presence": [on_device],
    "device.retired": [on_device],
}
