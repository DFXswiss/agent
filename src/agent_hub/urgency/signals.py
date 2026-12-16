"""After-commit work of the urgency area on internal signals (ADR-027 section 4; ADR-1148 section 4 point 3).

A change of a task's urgency decides the access of its live main sessions again at once, but not inside the request:
the decision of each session walks its accesses and takes tens of milliseconds, so a task with several live sessions
would hold `PUT /v1/tasks/{task}/fields` beyond 100 ms (ADR-1191 section 4, "accept and return"). The step of the task
fields records one signal on the request's `Effects` (`changed`), which the route sends after its commit; the
subscriber here queues the decision on the notification worker with the hub context it is bound to
(`agent_hub.notifications.signals`, like the watchers area), so it runs right after the answer, in a transaction of
its own: it reads the task's live main sessions then, decides again for them (`agent_hub.models.access.decide_again`
with the trigger `urgency` and, for a raise, the urgency before it), and after its commit sends their frames and hints
and publishes the notification rows of a move to another access (`model.switched`,
`agent_hub.notifications.rules.publish_rows`). The decision checks the feature switch again: switched off meanwhile,
nothing is decided.

The same signal carries every hold that a decision inside a request or a device call would begin or end: such a
decision only reads the rule (`agent_hub.models.access.decide` without `after_answer`) and records the signal for the
session's task once (`after_answer`), so the hold begins or ends here, after the answer (ADR-1148 section 4 point 4).
Only this worker, the periodic access review and the job `urgency.sweep` decide with `after_answer`.

- `urgency.changed` (`task_id`, `raised_from`: the urgency before a raise, `none` for any other change).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from agent_hub import signals
from agent_hub.db.pool import transaction
from agent_hub.notifications import rules
from agent_hub.notifications import signals as worker
from agent_hub.sessions.effects import Effects
from agent_hub.urgency import rule

CHANGED = "urgency.changed"
NO_RAISE = "none"
"""`raised_from` of a change that raised nothing (a signal carries identifier text, never an empty one)."""
LIVE_MAIN = (
    "SELECT id FROM hub.session WHERE task_id = %s AND depth = 0 AND device_id IS NOT NULL"
    " AND state NOT IN ('stopped', 'failed') ORDER BY id"
)
"""The live main sessions of a task that are placed on a device: those the hub decides an access for."""


def changed(effects: Effects, task: UUID, raised_from: str | None) -> None:
    """Record the signal that decides the task's live main sessions again after the commit of the request."""
    effects.signal(CHANGED, task_id=task, raised_from=raised_from or NO_RAISE)


def after_answer(effects: Effects, task: UUID) -> None:
    """Record, once per task and request, the same signal for a hold of the task that a decision inside the request
    would begin or end and left for after the answer (`agent_hub.models.access.decide` without `after_answer`): one
    entry in memory, no statement."""
    entry = (CHANGED, {"task_id": task, "raised_from": NO_RAISE})
    if entry not in effects.signals:
        effects.signal(CHANGED, task_id=task, raised_from=NO_RAISE)


def on_changed_work(task: UUID, raised_from: str | None) -> worker.Work:
    """The decision made again for the live main sessions of `task` (module docstring)."""

    def run(context: Any) -> None:
        from agent_hub.models.access import decide_again  # noqa: PLC0415 - the decision imports the tasks area

        effects, notices = Effects(), list[rules.Notification]()
        with transaction(context.pool) as connection:
            if not rule.enabled():
                return
            sessions = [UUID(str(row[0])) for row in connection.execute(LIVE_MAIN, (task,)).fetchall()]
            if not sessions:
                return
            decide_again(
                connection,
                sessions,
                context.clock(),
                trigger=rule.TRIGGER,
                effects=effects,
                notices=notices,
                raised_from=raised_from,
                after_answer=True,
            )
        effects.flush()
        rules.publish_rows(notices, context.pool)

    return run


def on_changed(_name: str, ids: Mapping[str, Any]) -> None:
    """`urgency.changed`: the decision of the task's live main sessions, queued on the notification worker."""
    raised_from = str(ids["raised_from"])
    worker.queue(on_changed_work(UUID(str(ids["task_id"])), None if raised_from == NO_RAISE else raised_from))


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {CHANGED: [on_changed]}
