"""The query fields and functions of the tasks area (ADR-906 section 6; work package WM-10): the first entries of
the extension point `<area>/query_fields.py` (`agent_hub.tasks.query`), over the columns a task has on the base.

Fields: the task itself (`task`, by ID or handle number), its `number`, `workgroup`, `topic`, `status`, `priority`
(the urgency), `assignee`, `reporter` (the owner, the person who created it), the times `created`, `updated` (the last
activity) and `closed`, the `state` of its agent, and its `overview` and `situation` among the open tasks (ADR-108),
which the hub derives from the attention record and the rows carry in `attention`. A package that adds a column to
tasks adds its field in a file of its own area.

Functions: `currentUser()`; `now()` and the reader's day and week - `startOfDay`, `endOfDay`, `startOfWeek`,
`endOfWeek`, each with an optional duration that moves now first (`startOfDay(-1d)` is the start of yesterday) -, all
resolved for the time zone of the request (`agent_hub.tasks.days`); and the list function
`linkedTasks(task[, kind])`, the tasks linked to one (ADR-455 section 4). The rows carry no links, so a predicate with
it is the hub's alone. It looks only at a task in a workgroup the caller reads: a task the caller cannot read is
answered like one that does not exist, with an empty list (ADR-906 section 12, invariant 2).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from agent_hub.attention.derive import CLOSED, DONE, OVERVIEW, SITUATIONS
from agent_hub.attention.read import situation_clause
from agent_hub.sessions.derive import TASK_STATES
from agent_hub.tasks import days
from agent_hub.tasks.fields import STATUSES, URGENCIES
from agent_hub.tasks.links import KINDS
from agent_hub.tasks.query import CODE, DURATION, ID, NUMBER, TASK, TIME, USER, QueryField, QueryFunction, Reader

_OPEN = f"NOT (a.category = '{DONE}' AND a.reason = '{CLOSED}')"
"""An attention record of an open task: a closed task is in no overview and no situation
(`agent_hub.attention.derive.overview_of`, `situation_of`)."""


def _attention(condition: str, params: list[Any]) -> tuple[str, list[Any]]:
    return f"EXISTS (SELECT 1 FROM hub.task_attention a WHERE a.task_id = t.id AND {condition} AND {_OPEN})", params


def _overview(code: str) -> tuple[str, list[Any]]:
    return _attention("a.category = ANY(%s)", [list(OVERVIEW[code])])


def _situation(code: str) -> tuple[str, list[Any]]:
    return _attention(*situation_clause(code))


FIELDS = {
    "task": QueryField(TASK, "t.id", row="task_id"),
    "number": QueryField(NUMBER, "t.number", row="number", order=True),
    "workgroup": QueryField(ID, "t.wg_id", row="wg_id", group=True),
    "topic": QueryField(ID, "t.topic_id", nullable=True, row="topic_id", group=True, aliases=("project",)),
    "status": QueryField(CODE, "t.status", codes=STATUSES, row="status", group=True),
    "priority": QueryField(
        CODE, "t.urgency", codes=URGENCIES, ranked=True, row="urgency", group=True, order=True, aliases=("urgency",)
    ),
    "assignee": QueryField(USER, "t.assignee_id", nullable=True, row="assignee_id", group=True),
    "reporter": QueryField(USER, "t.owner_id", row="owner_id", group=True, aliases=("owner",)),
    "created": QueryField(TIME, "t.created_at", row="created_at", order=True),
    "updated": QueryField(TIME, "t.last_activity_at", row="last_activity_at", order=True, aliases=("activity",)),
    "closed": QueryField(TIME, "t.closed_at", nullable=True, row="closed_at", order=True),
    "state": QueryField(CODE, "t.state", codes=tuple(TASK_STATES), row="state", group=True),
    "overview": QueryField(CODE, codes=tuple(OVERVIEW), nullable=True, row="attention.overview", match=_overview),
    "situation": QueryField(CODE, codes=tuple(SITUATIONS), nullable=True, row="attention.situation", match=_situation),
}


def _moved(reader: Reader, args: tuple[Any, ...]) -> datetime:
    """Now, moved by the optional duration of a day function."""
    return days.shifted(reader.now, reader.zone, args[0]) if args else reader.now


def _edge(edge: Any, unit: str) -> Any:
    def value(reader: Reader, args: tuple[Any, ...]) -> datetime:
        return edge(unit, _moved(reader, args), reader.zone)  # type: ignore[no-any-return]

    return value


def _linked(reader: Reader, args: tuple[Any, ...]) -> tuple[str, list[Any]]:
    """The tasks linked to the named one, in either direction, of one kind when it is named (module docstring)."""
    ref = args[0]
    named, value = (
        ("x.id = %s", ref.id) if ref.id is not None else ("x.org_id = t.org_id AND x.number = %s", ref.number)
    )
    kind = " AND l.kind = %s" if len(args) > 1 else ""
    sql = (
        "SELECT CASE WHEN l.from_task_id = x.id THEN l.to_task_id ELSE l.from_task_id END"
        " FROM hub.task x JOIN hub.task_link l ON x.id IN (l.from_task_id, l.to_task_id)"
        f" WHERE {named} AND x.wg_id = ANY(%s){kind}"
    )
    return sql, [value, reader.readable(), *args[1:]]


def _day_function(edge: Any, unit: str) -> QueryFunction:
    return QueryFunction(TIME, args=(DURATION,), optional=1, reader=True, value=_edge(edge, unit))


FUNCTIONS = {
    "currentUser": QueryFunction(USER, reader=True, value=lambda reader, _args: reader.user),
    "now": QueryFunction(TIME, reader=True, value=lambda reader, _args: reader.now),
    "startOfDay": _day_function(days.start_of, days.DAY),
    "endOfDay": _day_function(days.end_of, days.DAY),
    "startOfWeek": _day_function(days.start_of, days.WEEK),
    "endOfWeek": _day_function(days.end_of, days.WEEK),
    "linkedTasks": QueryFunction(TASK, args=(TASK, CODE), optional=1, codes=KINDS, members=_linked),
}
