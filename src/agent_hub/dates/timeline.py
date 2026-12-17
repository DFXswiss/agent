"""The timeline the hub computes (ADR-906 section 5; work package WM-09): `GET /v1/orgs/{org}/topics/{topic}/timeline`.

**Rows.** The epics of the topic - the tasks of level `epic` (`hub.task_level`, ADR-906 section 2) whose topic it is -
in the workgroups the caller reads, by rank (ADR-906 section 3: the rank orders and is never answered; a page after
the row its cursor names, `{id}`, as the cards of a board column). With `parent`, the children of that epic by rank,
whatever their topic (ADR-906 section 2): the epic must be a task of level epic of the topic in a workgroup the caller
reads, else `404 not_found` - an epic the caller cannot read is answered like one that does not exist. Every page names
`total`, the number of rows of the whole list, and `next_cursor` (null on the last page).

**Spans.** A row's `span {start, due, from_children}` is its own bar where it has a date - `[start, due]`, a single date
a bar of one day -, else the bar from the earliest start to the latest due day of its direct children (each child's
own bar), `from_children` true; null when neither has a date. A tree lives in one workgroup (ADR-906 section 12,
invariant 3), so the children of a row are read with it: a span tells nothing of a task the caller cannot read.

**Dependencies** are the `blocks` links of ADR-455 (ADR-906 section 5): `links` are those between two rows of the
page, each `{link_id, from_task_id, to_task_id, late}` - `late` where the blocking task's span ends after the blocked
task's span starts -, by link ID, at most `LINKS_MAX`; a link to a task outside the page, and so every link to a task
the caller cannot read, is not answered and counted nowhere.

**Summary** - the three figures the timeline page opens with, over the epics of the topic the caller reads and their
children, for every page of the list alike: `epics_open` (the epics in no `completed` status), `due_in_window` (the
epics and children whose due date lies in the window) and `late_links` (the `blocks` links between two of those
tasks whose blocking span ends after the blocked one starts - each task's span as a row of the page has it).

**The window** (`from`, `to`: calendar days, `to` included) is the stretch the page shows: at most `WINDOW_MAX` days, a
day of the years the query language takes (`agent_hub.tasks.days.parse_day`; `400 request_invalid` at `/from` or
`/to`). Without both, the `WINDOW_DEFAULT` days from the reader's day of the request's `tz` (one given without the
other is `400` at the missing one). Rows are not filtered by it: a row without dates or outside it is a row to place.

`readers` stand beside the rows (`agent_hub.tasks.reader`), for the reader's day of `tz`: the progress of an epic's
children is `readers[].children`, the overdue mark `readers[].overdue`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.attention.read import readable_workgroups
from agent_hub.attention.store import with_attention
from agent_hub.boards.view import decode_cursor, encode_cursor
from agent_hub.errors import HubError
from agent_hub.orgs import rights
from agent_hub.sessions import rows
from agent_hub.tasks import days, reader
from agent_hub.tasks.fields import topic_known

Connection = psycopg.Connection[Any]
WINDOW_MAX = 731
"""The most days one window shows (two years with a leap day)."""
WINDOW_DEFAULT = 91
"""The days of the window a request without `from` and `to` shows: a quarter from the reader's day."""
PAGE_DEFAULT, PAGE_MAX = 50, 100
"""The rows one page answers by default and at most: fewer than the 200 of a list, so a page with its spans, readers
and summary stays within the bound of E-87 at the volume of production."""
LINKS_MAX = 1000
"""The most links one answer names (the links between the rows of one page)."""
EPIC = (
    "({t}.issue_type = 'epic' OR ({t}.issue_type = 'custom'"
    " AND {t}.type_id IN (SELECT o.id FROM hub.issue_type o WHERE o.level = 'epic')))"
)
"""A task `{t}` of level epic: `hub.task_level(issue_type, type_id) = 'epic'` written out, so the planner filters by
columns, reads the custom types once instead of calling the function for every task of the topic, and reads a topic's
epics through the index `task_topic_epic` (E-87)."""
SPAN = (
    "COALESCE({t}.start_date, {t}.due_date), COALESCE({t}.due_date, {t}.start_date),"
    " (SELECT min(COALESCE(c.start_date, c.due_date)) FROM hub.task c WHERE c.parent_id = {t}.id),"
    " (SELECT max(COALESCE(c.due_date, c.start_date)) FROM hub.task c WHERE c.parent_id = {t}.id)"
)
"""The own bar of a task `{t}` and the bar of its direct children (module docstring, "Spans")."""
SUMMARY = (
    "WITH epics AS (SELECT t.id, t.status, t.start_date, t.due_date FROM hub.task t WHERE {scope}),"
    " members AS (SELECT id, start_date, due_date FROM epics"
    " UNION ALL SELECT c.id, c.start_date, c.due_date FROM hub.task c JOIN epics e ON c.parent_id = e.id),"
    " below AS (SELECT c.parent_id, min(COALESCE(c.start_date, c.due_date)) AS first,"
    " max(COALESCE(c.due_date, c.start_date)) AS last"
    " FROM hub.task c JOIN members m ON c.parent_id = m.id GROUP BY c.parent_id),"
    " bars AS (SELECT m.id, m.due_date, COALESCE(m.start_date, m.due_date, b.first) AS first,"
    " COALESCE(m.due_date, m.start_date, b.last) AS last FROM members m LEFT JOIN below b ON b.parent_id = m.id)"
    " SELECT (SELECT count(*) FROM epics WHERE status <> 'completed'),"
    " (SELECT count(*) FROM bars WHERE due_date BETWEEN %s AND %s),"
    " (SELECT count(*) FROM hub.task_link l JOIN bars a ON a.id = l.from_task_id"
    " JOIN bars b ON b.id = l.to_task_id WHERE l.kind = 'blocks' AND a.last > b.first)"
)
"""The three figures of the summary over the rows of `{scope}` and their children, each task's span its first and last
day as `SPAN` gives it (null without one). The children's bars come from one grouped join, not from a sub-select per
task, so the statement stays far below the planner's cost of JIT compilation at the volume of production (E-87)."""


@dataclass(frozen=True)
class Window:
    """The days a page shows, both included."""

    first: date
    last: date


def _invalid(pointer: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [pointer]})


def window(given_from: str | None, given_to: str | None, options: reader.Reading) -> Window:
    """The window of a request (module docstring, "The window")."""
    if given_from is None and given_to is None:
        today = options.day
        return Window(today, today + timedelta(days=WINDOW_DEFAULT - 1))
    first = None if given_from is None else days.parse_day(given_from)
    if first is None:
        raise _invalid("/from")
    last = None if given_to is None else days.parse_day(given_to)
    if last is None or last < first or (last - first).days + 1 > WINDOW_MAX:
        raise _invalid("/to")
    return Window(first, last)


def _span(own_start: Any, own_due: Any, child_start: Any, child_due: Any) -> dict[str, Any] | None:
    if own_start is not None:
        return {"start": own_start.isoformat(), "due": own_due.isoformat(), "from_children": False}
    if child_start is not None:
        return {"start": child_start.isoformat(), "due": child_due.isoformat(), "from_children": True}
    return None


def _scope(org: UUID, topic: UUID, readable: Sequence[UUID], parent: UUID | None) -> tuple[str, list[Any]]:
    """The condition over `hub.task t` of the rows of the list: the epics of the topic, or the children of one."""
    if parent is None:
        return (
            f"t.org_id = %s AND t.topic_id = %s AND t.wg_id = ANY(%s::uuid[]) AND {EPIC.format(t='t')}",
            [org, topic, list(readable)],
        )
    return "t.parent_id = %s AND t.wg_id = ANY(%s::uuid[])", [parent, list(readable)]


def _parent(connection: Connection, org: UUID, topic: UUID, readable: Sequence[UUID], text: str) -> UUID:
    """The epic of `parent`: a task of level epic of the topic in a workgroup the caller reads, else `404`."""
    try:
        epic = UUID(text)
        if str(epic) != text:
            raise ValueError("no ID in its canonical form")
    except ValueError:
        raise HubError("not_found") from None
    found = connection.execute(
        f"SELECT 1 FROM hub.task t WHERE t.id = %s AND t.org_id = %s AND t.topic_id = %s"
        f" AND t.wg_id = ANY(%s::uuid[]) AND {EPIC.format(t='t')}",
        (epic, org, topic, list(readable)),
    ).fetchone()
    if found is None:
        raise HubError("not_found")
    return epic


def _after(connection: Connection, org: UUID, readable: Sequence[UUID], text: str) -> str:
    """The rank after which the next page starts: the rank the cursor's row holds now (the cursor names that task,
    never a rank). A cursor whose task is no task of the organization the caller reads is `400` at `/cursor`."""
    data = decode_cursor(text)
    try:
        task = UUID(data.get("id"))
        if set(data) != {"id"} or str(task) != data["id"]:
            raise ValueError("not a cursor")
    except (ValueError, TypeError, AttributeError):
        raise _invalid("/cursor") from None
    held = connection.execute(
        "SELECT rank FROM hub.task WHERE id = %s AND org_id = %s AND wg_id = ANY(%s::uuid[])",
        (task, org, list(readable)),
    ).fetchone()
    if held is None:
        raise _invalid("/cursor")
    return str(held[0])


def _links(connection: Connection, spans: dict[UUID, dict[str, Any] | None]) -> list[dict[str, Any]]:
    """The `blocks` links between two rows of the page, by link ID, with `late` (module docstring)."""
    found = connection.execute(
        "SELECT id, from_task_id, to_task_id FROM hub.task_link WHERE kind = 'blocks'"
        " AND from_task_id = ANY(%s::uuid[]) AND to_task_id = ANY(%s::uuid[]) ORDER BY id LIMIT %s",
        (list(spans), list(spans), LINKS_MAX),
    ).fetchall()
    answered = []
    for link, blocking, blocked in found:
        first, second = spans[blocking], spans[blocked]
        late = first is not None and second is not None and first["due"] > second["start"]
        answered.append({"link_id": str(link), "from_task_id": str(blocking), "to_task_id": str(blocked), "late": late})
    return answered


def _summary(connection: Connection, org: UUID, topic: UUID, readable: Sequence[UUID], shown: Window) -> dict[str, int]:
    """The three figures over the epics of the topic the caller reads and their children (module docstring)."""
    scope, params = _scope(org, topic, readable, None)
    found = cast(
        tuple[int, int, int],
        connection.execute(SUMMARY.format(scope=scope), [*params, shown.first, shown.last]).fetchone(),
    )
    return {"epics_open": found[0], "due_in_window": found[1], "late_links": found[2]}


def timeline(
    connection: Connection,
    user: UUID,
    org: UUID,
    topic: UUID,
    *,
    parent: str | None,
    shown_from: str | None,
    shown_to: str | None,
    cursor: str | None,
    limit: int,
    options: reader.Reading,
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/topics/{topic}/timeline` (module docstring)."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    shown = window(shown_from, shown_to, options)
    if not topic_known(connection, org, topic):
        raise HubError("not_found")
    readable = readable_workgroups(connection, org, user)
    epic = None if parent is None else _parent(connection, org, topic, readable, parent)
    after = None if cursor is None else _after(connection, org, readable, cursor)
    scope, params = _scope(org, topic, readable, epic)
    total = cast(tuple[int], connection.execute(f"SELECT count(*) FROM hub.task t WHERE {scope}", params).fetchone())[0]
    page = "" if after is None else " AND t.rank > %s"
    found = connection.execute(
        f"SELECT {rows.TASK_COLUMNS}, {SPAN.format(t='t')} FROM hub.task t WHERE {scope}{page}"
        " ORDER BY t.rank LIMIT %s",
        (*params, *(() if after is None else (after,)), limit + 1),
    ).fetchall()
    shown_rows = found[:limit]
    tasks = with_attention(connection, [rows.task_row_json(row[:-4]) for row in shown_rows])
    spans = {cast(UUID, row[0]): _span(*row[-4:]) for row in shown_rows}
    ids = list(spans)
    return {
        "rows": [{"task": task, "span": spans[task_id]} for task, task_id in zip(tasks, ids, strict=True)],
        "readers": reader.readers(connection, user, ids, options),
        "links": _links(connection, spans),
        "summary": _summary(connection, org, topic, readable, shown),
        "window": {"from": shown.first.isoformat(), "to": shown.last.isoformat()},
        "next_cursor": encode_cursor({"id": str(ids[-1])}) if len(found) > limit else None,
        "total": total,
    }
