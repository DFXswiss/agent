"""The step of the urgency area after a change of a task's fields (`agent_hub.tasks.fields.TASK_AFTER`; ADR-1148 section
4 point 3): when a request changed the task's `urgency` and the feature `urgency_quota_pause` is on, the hub decides the
access of the task's live main sessions again at once, with the trigger `urgency` - a raise to an urgency whose
threshold the figure reaches, or to `urgent`, releases a hold at once (cause `urgency`), a lowered one may begin one -
instead of waiting up to 60 s for the periodic review. Only this decision knows the urgency before the change
(`previous` of the extension point), so only it releases at once for a raise (`raised_from`); every later look ends a
hold by the figure after the minimum hold. The request only records the signal of the change on its `effects`
(`agent_hub.urgency.signals.changed`); the decision runs right after the answer on the notification worker, in a
transaction of its own (ADR-1191 section 4, "accept and return": a task with several live sessions would hold the
request beyond 100 ms). The area registers no field of its own."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

import psycopg

from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, TaskRow
from agent_hub.urgency import rule, signals

Connection = psycopg.Connection[Any]
URGENCY = "urgency"


def after_update(  # noqa: PLR0917 - the signature of the extension point `agent_hub.tasks.fields.TASK_AFTER`
    connection: Connection,
    task: TaskRow,
    changed: Mapping[str, Any],
    now: datetime,
    actor: Actor,
    effects: Effects,
    *,
    previous: Mapping[str, Any],
) -> None:
    """Record the decision of the task's live main sessions for after the commit when the request changed its urgency
    (module docstring); nothing while the feature is off or for any other change. For a raise the decisions carry the
    urgency before it (`raised_from`): only they may end a hold at once by the figure (ADR-1148 section 3 point 3)."""
    del connection, now, actor  # the hub decides after the answer, whoever changed the urgency
    if URGENCY not in changed or not rule.enabled():
        return
    before = str(previous[URGENCY])
    signals.changed(effects, task.id, before if rule.raised(before, str(changed[URGENCY])) else None)
