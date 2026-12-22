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

from agent_hub.attention.derive import CLOSED, DONE, OVERVIEW, SITUATIONS, situation_reasons
from agent_hub.sessions.derive import TASK_STATES
from agent_hub.tasks import days
from agent_hub.tasks.fields import STATUSES, URGENCIES
from agent_hub.tasks.links import KINDS
from agent_hub.tasks.query import (
    CODE,
    CODE_RE,
    DURATION,
    ID,
    NUMBER,
    TASK,
    TIME,
    USER,
    QueryField,
    QueryFunction,
    Reader,
)


def _text(code: str) -> str:
    """A code of the attention tables as a text of a statement: only a code in form is written into one."""
    if CODE_RE.fullmatch(code) is None:
        raise ValueError(f"not a code: {code!r}")
    return f"'{code}'"


def _texts(codes: Any) -> str:
    return ", ".join(_text(code) for code in codes)


def _situation_when(code: str) -> str:
    category, reasons, negated = situation_reasons(code)
    reason = f" AND a.reason {'NOT IN' if negated else 'IN'} ({_texts(reasons)})" if reasons else ""
    return f"WHEN a.category = {_text(category)}{reason} THEN {_text(code)}"


_CLOSED = f"WHEN a.category = {_text(DONE)} AND a.reason = {_text(CLOSED)} THEN NULL"
ATTENTION = (
    "att",
    # the reasons of a situation leave `done/closed` out already (`situation_reasons`); the categories of an
    # overview do not, so the closed record is named first there
    f"SELECT CASE {' '.join(_situation_when(code) for code in SITUATIONS)} END AS situation,"
    f" CASE {_CLOSED} "
    + " ".join(f"WHEN a.category IN ({_texts(categories)}) THEN {_text(code)}" for code, categories in OVERVIEW.items())
    + " END AS overview FROM hub.task_attention a WHERE a.task_id = t.id",
)
"""The derived source of `overview` and `situation` (`QueryField.derived`): the attention record of the task as its
two codes - what `agent_hub.attention.derive.overview_of` and `situation_of` answer for it, null for a closed task
(it is in no overview and no situation) and for a task without a record. A test keeps the three equal for every
record."""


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
    "overview": QueryField(
        CODE, "att.overview", codes=tuple(OVERVIEW), nullable=True, row="attention.overview", derived=ATTENTION
    ),
    "situation": QueryField(
        CODE, "att.situation", codes=tuple(SITUATIONS), nullable=True, row="attention.situation", derived=ATTENTION
    ),
}


def _moved(reader: Reader, args: tuple[Any, ...]) -> datetime:
    """Now, moved by the optional duration of a day function."""
    return days.shifted(reader.now, reader.zone, args[0]) if args else reader.now


def _edge(edge: Any, unit: str) -> Any:
    def value(reader: Reader, args: tuple[Any, ...]) -> datetime:
        return edge(unit, _moved(reader, args), reader.zone)  # type: ignore[no-any-return]

    return value


def _linked(reader: Reader, args: tuple[Any, ...]) -> tuple[str, list[Any]]:
    """The tasks linked to the named one, in either direction, of one kind when it is named (module docstring).

    The sub-select names no task of the row, so the database runs it once per request. A handle names the task of
    that number in a workgroup the caller reads; a link joins two tasks of one organization
    (`agent_hub.tasks.links.create`), so a task of the list is linked to the task of that number in its own
    organization - the number of a handle is one of the row's organization - also where the caller reads several.

    A handle is looked up through the organizations of the readable workgroups (`hub.wg`): the number is unique per
    organization (`task_org_number`, `(org_id, number)`), so the task of a handle is one probe of that key, not a walk
    through all of it (ADR-1191: forty-nine handles in one group read about 10,000 index pages that way, 0.2 to 2 ms
    each)."""
    ref = args[0]
    if ref.id is not None:
        source, named, value = "hub.task x", "x.id = %s AND x.wg_id = ANY(%s)", ref.id
    else:
        source = "hub.wg w JOIN hub.task x USING (org_id)"
        named, value = "x.number = %s AND w.id = ANY(%s) AND x.wg_id = w.id", ref.number
    kind = " AND l.kind = %s" if len(args) > 1 else ""
    sql = (
        "SELECT CASE WHEN l.from_task_id = x.id THEN l.to_task_id ELSE l.from_task_id END"
        f" FROM {source} JOIN hub.task_link l ON x.id IN (l.from_task_id, l.to_task_id)"
        f" WHERE {named}{kind}"
    )
    return sql, [value, reader.readable(), *args[1:]]


def _day_function(edge: Any, unit: str) -> QueryFunction:
    return QueryFunction(
        TIME, args=(DURATION,), optional=1, reader=True, value=_edge(edge, unit), ends=edge is days.end_of
    )


FUNCTIONS = {
    "currentUser": QueryFunction(USER, reader=True, value=lambda reader, _args: reader.user),
    "now": QueryFunction(TIME, reader=True, value=lambda reader, _args: reader.now),
    "startOfDay": _day_function(days.start_of, days.DAY),
    "endOfDay": _day_function(days.end_of, days.DAY),
    "startOfWeek": _day_function(days.start_of, days.WEEK),
    "endOfWeek": _day_function(days.end_of, days.WEEK),
    "linkedTasks": QueryFunction(TASK, args=(TASK, CODE), optional=1, codes=KINDS, members=_linked),
}
