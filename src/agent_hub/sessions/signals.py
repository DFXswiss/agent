"""After-commit work of the sessions area on internal signals (ADR-027 section 4; ADR-4581, ADR-4759).

- `device.presence` (`device_id`, `online`; `agent_hub.stream.presence`) and `device.retired` (`device_id`;
  `agent_hub.platform.retire`): a device went away, returned or was retired. Whether the hub knows that a turn, a
  running operation or a test works depends on that device (`agent_hub.sessions.work`), and neither a session nor an
  operation of the task is written then. So the states of the tasks with a part on the device follow now
  (`agent_hub.sessions.taskstate.settle_all`), with their `task` frames and attention records, and no reader waits for
  an interval. The same holds for a task whose session on the device is being woken for the end of a step (ADR-4685):
  its record says whether that device can be asked at all (`blocked/wake_pending` or `blocked/wake_unknown`). Then the
  records follow that depend on the device while no part of the task does: a waiting prompt or a due continuation of a
  resting session there (`agent_hub.attention.signals.follow_device`, ADR-4783).
- `run.placement` (`task_id`; `agent_hub.runplace.routes`, `agent_hub.runplace.jobs`, `agent_hub.capacity.starts`): an
  attempt of a test of the task was placed, began the test or ended. The writers of an attempt never take the audit
  lock a task state needs, so the state follows here.

The work runs on the notification worker with the hub context it is bound to (`agent_hub.notifications.signals`), so a
failure is logged and never reaches the emitter. One statement reads the tasks of a device by partial indexes; they are
settled `BATCH` per transaction under the global audit lock, taken before the task rows as every writer of an
operation's state takes it. A batch that fails is logged and leaves the batches after it their turn: the job of the
operations compares the stored states beside this path, logs what it still had to correct and derives it again
(`agent_hub.operations.jobs.settle_lagging`).

The worker's queue is bounded by the devices and tasks it names, not by how often they are named (as the entries of
`agent_hub.scheduler.signals`): a signal adds its device or task to `_pending` under `_lock`, and only one that was not
pending queues a piece of work. The work takes it off before it reads, so a signal that comes while it runs is pending
again and gives one more pass, which reads the rows as they are then. A device that flaps while the worker waits for
the audit lock therefore costs one pass, not one per signal. A signal without a bound context queues nothing and leaves
nothing pending. Work the worker drops because the pool of its context is closed leaves its entry pending: that process
ends, and the comparison of the job finds its tasks in the process that follows. The wait for the audit lock itself is
the one of every audited writer of the hub (`agent_hub.audit.chain.wait_audit_lock`), on the worker's thread and
outside every request.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Any
from uuid import UUID

from agent_hub import signals
from agent_hub.attention import signals as records
from agent_hub.audit.chain import wait_audit_lock
from agent_hub.notifications import signals as worker
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, settle_all
from agent_hub.sessions.work import retired_resting_sql

LOG = logging.getLogger("agent_hub.sessions")
BATCH = 10
"""Tasks per transaction: every audited writer waits while their states follow under the audit lock."""
DEVICE_TASKS = (
    "WITH waited AS MATERIALIZED (SELECT o.session_id FROM hub.operation o"
    " WHERE o.state IN ('accepted', 'executing')"
    " UNION SELECT p.session_id FROM hub.session_ping p WHERE p.next_at < 'infinity')"
    " SELECT r.task_id FROM waited CROSS JOIN LATERAL"
    " (SELECT q.task_id, q.device_id FROM hub.session q WHERE q.id = waited.session_id OFFSET 0) r"
    " WHERE r.device_id = %(device)s"
    " UNION SELECT s.task_id FROM hub.session s WHERE s.device_id = %(device)s"
    " AND s.state NOT IN ('stopped', 'failed') AND s.state NOT IN ('idle', 'suspended', 'stopping')"
    " UNION SELECT p.task_id FROM hub.run_placement p WHERE p.target = %(device)s"
    " AND p.state IN ('placed', 'accepted', 'running') ORDER BY 1"
)
"""The tasks with a part on the device: a running operation of one of its sessions, a session of it that is being woken
for the end of a step (ADR-4685), a session that is not at rest (`session_device_open`), and a test placed on it
(`run_placement_target`). The literal states are those of the partial indexes. The running operations are read once by
`operation_task_running`, the open wakes once by `session_ping_due`, and both reach each of their sessions by its
primary key: the materialized part keeps the planner from starting at every session that was ever placed on the device
(`session_device`), which grows with the device's history, and the lookup of its own for each (`OFFSET 0`) keeps it from
joining them with a scan of every session of the hub, which it took for a few hundred of them
(`tests/platform/hub/operations/test_task_state_timing.py` holds the plan and measures it)."""
RETIRED_RESTING = f"{retired_resting_sql('%(device)s')} ORDER BY 1"
"""The tasks with a resting session on the device once it is retired (`agent_hub.sessions.work.retired_resting_sql`,
the partial index `session_device_resting`): such a session has ended for the hub, and no part of its task says so.
Nothing is read for a device that is not retired, so its presence costs a lookup of its own row."""
_lock = threading.Lock()
_pending: set[UUID] = set()
"""The devices and tasks whose states a queued piece of work has yet to read (module docstring)."""


def follow_tasks(context: Any, tasks: Sequence[UUID], failed: str) -> None:
    """Derive the tasks again, `BATCH` per transaction. A batch that fails is logged with its tasks as `failed` and
    does not end the batches after it (module docstring)."""
    for start in range(0, len(tasks), BATCH):
        batch = tasks[start : start + BATCH]
        effects = Effects()
        try:
            with context.pool.connection() as connection, connection.transaction():
                wait_audit_lock(connection)
                settle_all(connection, batch, context.clock(), HUB, effects)
        except Exception:
            LOG.error("sessions.%s tasks=%s", failed, ",".join(str(task) for task in batch), exc_info=True)
            continue
        effects.flush()


def follow_device(context: Any, device_id: UUID) -> int:
    """Derive again the tasks with a part on the device, and those with a resting session on it once it is retired
    (`RETIRED_RESTING`); how many tasks it looked at."""
    with context.pool.connection() as connection:
        found = {row[0] for row in connection.execute(DEVICE_TASKS, {"device": device_id}).fetchall()}
        found.update(row[0] for row in connection.execute(RETIRED_RESTING, {"device": device_id}).fetchall())
    tasks = sorted(found)
    follow_tasks(context, tasks, f"follow_device_failed device={device_id}")
    return len(tasks)


def _queue(key: UUID, follow: Callable[[Any], object]) -> None:
    """Queue `follow` as the one pending piece of work of the device or task `key` (module docstring)."""

    def work(context: Any) -> None:
        with _lock:
            _pending.discard(key)
        follow(context)

    with _lock:
        if key in _pending:
            return
        _pending.add(key)
    if not worker.queue(work):
        with _lock:  # no context is bound: nothing was queued, and the next signal must queue again
            _pending.discard(key)


def on_device(_name: str, ids: Mapping[str, Any]) -> None:
    """`device.presence` and `device.retired`: the task states that depend on the device follow, one pending piece of
    work per device (module docstring)."""
    device = UUID(str(ids["device_id"]))

    def follow(context: Any) -> None:
        follow_device(context, device)
        records.follow_device(context, device)

    _queue(device, follow)


def on_placement(_name: str, ids: Mapping[str, Any]) -> None:
    """`run.placement`: the state of the test's task follows, one pending piece of work per task."""
    task = UUID(str(ids["task_id"]))
    _queue(task, lambda context: follow_tasks(context, [task], "follow_placement_failed"))


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {
    "device.presence": [on_device],
    "device.retired": [on_device],
    "run.placement": [on_placement],
}
