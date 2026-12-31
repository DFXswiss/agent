"""After-commit work of the sessions area on internal signals (ADR-027 section 4; ADR-4581, ADR-4759).

- `device.presence` (`device_id`, `online`; `agent_hub.stream.presence`) and `device.retired` (`device_id`;
  `agent_hub.platform.retire`): a device went away, returned or was retired. Whether the hub knows that a turn, a
  running operation or a test works depends on that device (`agent_hub.sessions.work`), and neither a session nor an
  operation of the task is written then. So the states of the tasks with a part on the device follow now
  (`agent_hub.sessions.taskstate.settle_all`), with their `task` frames and attention records, and no reader waits for
  an interval.
- `run.placement` (`task_id`; `agent_hub.runplace.routes`, `agent_hub.capacity.starts`): the VM of a test of the task
  began the test or its attempt ended. The writers of an attempt never take the audit lock a task state needs, so the
  state follows here.

The work runs on the notification worker with the hub context it is bound to (`agent_hub.notifications.signals`), so a
failure is logged and never reaches the emitter. One statement reads the tasks of a device by partial indexes; they are
settled `BATCH` per transaction under the global audit lock, taken before the task rows as every writer of an
operation's state takes it. The job of the operations compares the stored states beside this path and logs what it
still finds (`agent_hub.operations.jobs.settle_lagging`).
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
    "SELECT s.task_id FROM hub.session s WHERE s.device_id = %(device)s AND s.state NOT IN ('stopped', 'failed')"
    " AND s.state NOT IN ('idle', 'suspended', 'stopping')"
    " UNION SELECT o.task_id FROM hub.operation o JOIN hub.session r ON r.id = o.session_id"
    " WHERE o.state IN ('accepted', 'executing') AND r.device_id = %(device)s"
    " UNION SELECT p.task_id FROM hub.run_placement p WHERE p.target = %(device)s"
    " AND p.state IN ('placed', 'accepted', 'running') ORDER BY 1"
)
"""The tasks with a part on the device: a session that is not at rest (`session_device_open`), a running operation of
one of its sessions (`operation_task_running`), and a test placed on it (`run_placement_target`). The literal states are
those of the partial indexes."""


def follow_tasks(context: Any, tasks: Sequence[UUID]) -> None:
    """Derive the tasks again, `BATCH` per transaction."""
    for start in range(0, len(tasks), BATCH):
        effects = Effects()
        with context.pool.connection() as connection, connection.transaction():
            wait_audit_lock(connection)
            settle_all(connection, tasks[start : start + BATCH], context.clock(), HUB, effects)
        effects.flush()


def follow_device(context: Any, device_id: UUID) -> int:
    """Derive again the tasks with a part on the device; how many tasks it looked at."""
    with context.pool.connection() as connection:
        tasks = [row[0] for row in connection.execute(DEVICE_TASKS, {"device": device_id}).fetchall()]
    follow_tasks(context, tasks)
    return len(tasks)


def on_device(_name: str, ids: Mapping[str, Any]) -> None:
    """`device.presence` and `device.retired`: the task states that depend on the device follow."""
    device = UUID(str(ids["device_id"]))

    def work(context: Any) -> None:
        follow_device(context, device)

    worker.queue(work)


def on_placement(_name: str, ids: Mapping[str, Any]) -> None:
    """`run.placement`: the state of the test's task follows."""
    task = UUID(str(ids["task_id"]))

    def work(context: Any) -> None:
        follow_tasks(context, [task])

    worker.queue(work)


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {
    "device.presence": [on_device],
    "device.retired": [on_device],
    "run.placement": [on_placement],
}
