"""After-commit work of the urgency area on internal signals (ADR-027 section 4; ADR-1148 section 4 point 3).

A change of a task's urgency decides the access of its live main sessions again inside the request's transaction
(`agent_hub.urgency.task_fields`). When that moves a session to another access, the decision writes the notification
rows of the switch (`model.switched` to the task's owner, `agent_hub.models.moves`), which every other caller of
`agent_hub.models.access.decide_again` publishes after its commit. The step of the task fields has no commit of its
own: it records one signal per row on the request's `Effects` (`announce`), which the route sends after the commit,
and the subscriber here publishes each row then (`agent_hub.notifications.rules.publish_rows`) - on the notification
worker with the hub context it is bound to (`agent_hub.notifications.signals`), like the watchers area. A row that is
gone (its transaction rolled back, so no signal was sent) is skipped.

- `urgency.notified` (`notification_id`): one row of the decision made again for the change of the urgency.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any
from uuid import UUID

from agent_hub import signals
from agent_hub.db.pool import transaction
from agent_hub.notifications import rules
from agent_hub.notifications import signals as worker
from agent_hub.sessions.effects import Effects

SIGNAL = "urgency.notified"


def announce(effects: Effects, notices: Iterable[rules.Notification]) -> None:
    """Record the signal that publishes each of `notices` after the commit of the request."""
    for notice in notices:
        effects.signal(SIGNAL, notification_id=notice.id)


def _published(notification_id: UUID) -> worker.Work:
    """The row, read after the commit, published."""

    def run(context: Any) -> None:
        with transaction(context.pool) as connection:
            found = connection.execute(
                f"SELECT {rules.COLUMNS} FROM hub.notification WHERE id = %s", (notification_id,)
            ).fetchone()
        rules.publish_rows([] if found is None else [rules.row(found)], context.pool)

    return run


def on_notified(_name: str, ids: Mapping[str, Any]) -> None:
    """`urgency.notified`: the frame and the push of one row."""
    worker.queue(_published(ids["notification_id"]))


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {SIGNAL: [on_notified]}
