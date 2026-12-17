"""After-commit work of the watchers area on internal signals (ADR-027 section 4; ADR-906 section 9).

- `work.notified` (`task_id`, `at`; `agent_hub.notifications.work.announce`): a request wrote notification rows of
  the registered kinds about a task in its transaction; their `notification` frames go out now.
- `work.notified_ref` (`kind`, `ref`, `at`; `agent_hub.notifications.work.announce_ref`): the same for the rows of one
  occasion about many tasks (`work.notify_each`, the start and the end of a sprint), with one signal for all of them.
- `task.state` (`task_id`, `state`) with `closed`: the watchers of the task are told `task.status`
  (`agent_hub.watchers.changes.closed`), whoever closed it - a person, an agent, the system.

Both run on the notification worker with the hub context it is bound to (`agent_hub.notifications.signals`): rows are
written in their own transaction, frames are published after it committed, a failure is logged and never reaches the
emitter. While `work_management` is off nothing is read or written.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from agent_hub import signals
from agent_hub.db.pool import transaction
from agent_hub.features import WORK_MANAGEMENT
from agent_hub.notifications import rules, work
from agent_hub.notifications import signals as worker
from agent_hub.watchers import changes


def _publish(produce: Callable[[Any, Any], list[rules.Notification]]) -> worker.Work:
    """The rows `produce(connection, context)` answers in a transaction, published after it committed."""

    def run(context: Any) -> None:
        if not context.config.features.enabled(WORK_MANAGEMENT):
            return
        with transaction(context.pool) as connection:
            rows = produce(connection, context)
        rules.publish_rows(rows, context.pool)

    return run


def on_notified(_name: str, ids: Mapping[str, Any]) -> None:
    """`work.notified`: the frames of the rows a request wrote."""
    task, at = ids["task_id"], int(ids["at"])
    worker.queue(_publish(lambda connection, _context: work.rows_at(connection, task, at)))


def on_notified_ref(_name: str, ids: Mapping[str, Any]) -> None:
    """`work.notified_ref`: the frames of the rows of one occasion a request wrote (`work.notify_each`)."""
    kind, ref, at = str(ids["kind"]), str(ids["ref"]), int(ids["at"])
    worker.queue(_publish(lambda connection, _context: work.rows_of_ref(connection, kind, ref, at)))


def on_task_state(_name: str, ids: Mapping[str, Any]) -> None:
    """`task.state`: a closed task tells its watchers."""
    if ids["state"] == "closed":
        task = ids["task_id"]
        worker.queue(_publish(lambda connection, context: changes.closed(connection, context.config.features, task)))


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {
    work.SIGNAL: [on_notified],
    work.REF_SIGNAL: [on_notified_ref],
    "task.state": [on_task_state],
}
