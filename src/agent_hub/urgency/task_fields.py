"""The step of the urgency area after a change of a task's fields (`agent_hub.tasks.fields.TASK_AFTER`; ADR-1148 section
4 point 3): when a request changed the task's `urgency` and the feature `urgency_quota_pause` is on, the hub decides the
access of the task's live main sessions again at once, with the trigger `urgency` - a raise to an urgency whose
threshold the figure reaches, or to `urgent`, releases a hold at once (cause `urgency`), a lowered one may begin one -
instead of waiting up to 60 s for the periodic review. Only this decision knows the urgency before the change
(`previous` of the extension point), so only it releases at once for a raise (`raised_from`); every later look ends a
hold by the figure after the minimum hold. The decision made again locks the
task rows and records only an order that differs (`agent_hub.models.access.decide_again`); its frames and hints go
out with the request's `effects` after its commit, and so do the notification rows of a move to another access
(`model.switched`): a signal per row on the same `effects`, published by `agent_hub.urgency.signals`. The area
registers no field of its own."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

import psycopg

from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, TaskRow
from agent_hub.urgency import rule, signals

if TYPE_CHECKING:
    from agent_hub.notifications.rules import Notification

Connection = psycopg.Connection[Any]
URGENCY = "urgency"
LIVE_MAIN = (
    "SELECT id FROM hub.session WHERE task_id = %s AND depth = 0 AND device_id IS NOT NULL"
    " AND state NOT IN ('stopped', 'failed') ORDER BY id"
)
"""The live main sessions of a task that are placed on a device: those the hub decides an access for."""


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
    """Decide the access of the task's live main sessions again when the request changed its urgency (module
    docstring); nothing while the feature is off or for any other change. For a raise the decisions carry the urgency
    before it (`raised_from`): only they may end a hold at once by the figure (ADR-1148 section 3 point 3)."""
    del actor  # the hub decides, whoever changed the urgency
    if URGENCY not in changed or not rule.enabled():
        return
    from agent_hub.models.access import decide_again  # noqa: PLC0415 - the decision imports the tasks area

    sessions = [UUID(str(row[0])) for row in connection.execute(LIVE_MAIN, (task.id,)).fetchall()]
    if sessions:
        before = str(previous[URGENCY])
        raised_from = before if rule.raised(before, str(changed[URGENCY])) else None
        notices: list[Notification] = []
        decide_again(
            connection,
            sessions,
            now,
            trigger=rule.TRIGGER,
            effects=effects,
            notices=notices,
            raised_from=raised_from,
        )
        # the rows of a switch go out after the request's commit (`agent_hub.urgency.signals`)
        signals.announce(effects, notices)
