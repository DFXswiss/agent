"""What the hub computes over sprints (ADR-906 section 4; work package WM-07): the backlog of a board, the tasks of a
sprint page by page, and sprint health.

Every figure is the hub's over the tasks of the board's topic in the workgroups the caller reads (invariant 2 of
ADR-906 section 12: no row, count or estimate tells of a task the caller cannot read), in the board's unit
(`estimate_unit`: the sum of the story points, the sum of the remaining estimates in seconds - the original estimate
where a task has no remaining one -, or the number of tasks; `agent_hub.workplan.store.UNIT_SQL`).

- **The backlog** (`GET /v1/orgs/{org}/boards/{board}/backlog`): for a board of mode `scrum`, the sprints that take
  tasks - the active one first, then the planned ones by number -, each with its `count`, its `estimate` and its first
  `SPRINT_ROWS` tasks by rank, and below them the backlog proper: the open tasks of the topic in no sprint (an epic is
  in no sprint and stands in no backlog), with its `count`, `estimate` and first `BACKLOG_ROWS` tasks by rank -
  `count` and `estimate` over its first `COUNT_MAX` tasks by rank, `more` true when it holds more (a figure over every
  task of a topic would grow with the topic, rule E-87); `sprints_planned` is the number of the board's planned
  sprints. For a board of mode `kanban` (and the computed
  default board) there are no sprints, and the backlog is the tasks of the topic not yet begun: those in the category
  `todo`. The hub part of a query (`query`, `tz`) filters every row and figure; its order is refused (a backlog is
  ordered by rank). `readers` are the per-reader parts of every task of the answer.
- **One part page by page** (`GET …/backlog/tasks`): the backlog proper, or with `sprint` one sprint of the board, by
  rank after the task a cursor names (the rank is hub-internal: a cursor names the page's last task, never a rank),
  with `total` and `estimate`, the part's count and estimate under the same filters, likewise over its first
  `COUNT_MAX` tasks, and `more`.
- **Sprint health** (`GET /v1/orgs/{org}/sprints/{sprint}/health`, and `summary.sprint` of the board view): over the
  current tasks of the sprint the caller reads - the estimate in the board's unit in all and per category, the number
  of tasks per category, and the days of the sprint (its first and last day counted) with those elapsed and remaining
  on the reader's day (`tz`, UTC without one; invariant 15), null for a sprint without days.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.attention.read import readable_workgroups
from agent_hub.boards import store as boards
from agent_hub.boards import view as boards_view
from agent_hub.orgs import rights
from agent_hub.tasks import query as task_query
from agent_hub.tasks import reader
from agent_hub.workplan import store
from agent_hub.workplan.health import health_of

Connection = psycopg.Connection[Any]
SPRINT_ROWS = 5
"""The first tasks of each sprint in the backlog."""
BACKLOG_ROWS = 10
"""The first tasks of the backlog proper."""
PAGE_DEFAULT, PAGE_MAX = 50, 200
COUNT_MAX = 1000
"""The most tasks of a part of the backlog the hub counts and sums (`_figures`): `count` (`total` of a page) and
`estimate` are over its first `COUNT_MAX` tasks by rank, and `more` says that it holds more. A sprint holds far fewer
(`agent_hub.workplan.store.CAPACITY`); the backlog proper of a topic of 100,000 tasks holds them all."""


def _part(
    board: dict[str, Any],
    readable: Sequence[UUID],
    where: tuple[list[str], list[Any]],
    sprint: UUID | Sequence[UUID] | None,
) -> tuple[str, list[Any]]:
    """The statement of one part's tasks (`id`, `sprint_id`, `rank` and the columns the unit sums) under the request's
    filters: the tasks of `sprint` (of each of several sprints, for the statements over every sprint of the backlog,
    `_sprint_parts`), or the backlog proper (module docstring)."""
    clauses = ["t.topic_id = %s", "t.wg_id = ANY(%s::uuid[])", *where[0]]
    params: list[Any] = [board["topic_id"], list(readable), *where[1]]
    if isinstance(sprint, UUID):
        clauses.append("t.sprint_id = %s")
        params.append(sprint)
    elif sprint is not None:
        clauses.append("t.sprint_id = ANY(%s::uuid[])")
        params.append(list(sprint))
    elif board["mode"] == "scrum" and not board["computed"]:
        clauses += [
            "t.sprint_id IS NULL",
            "t.status <> 'completed'",
            "hub.task_level(t.issue_type, t.type_id) <> 'epic'",
        ]
    else:
        clauses += ["t.status = 'todo'", "hub.task_level(t.issue_type, t.type_id) <> 'epic'"]
    sql = (
        "SELECT t.id, t.sprint_id, t.rank, t.status, t.points, t.remaining_seconds, t.estimate_seconds FROM hub.task t"
        f" WHERE {' AND '.join(clauses)}"
    )
    return sql, params


def _sprint_parts(
    connection: Connection, unit: str, part: tuple[str, list[Any]], limit: int
) -> tuple[dict[UUID, tuple[int, int]], dict[UUID, list[UUID]]]:
    """The figures and the first `limit` tasks by rank of every sprint of `part` (a part over several sprints): two
    statements for all of them, whatever their number - one statement per sprint would cost a round trip and a plan
    each, the most of the backlog's time at a volume like production's (rule E-87)."""
    sql, params = part
    figures = {
        row[0]: (int(row[1]), int(row[2]))
        for row in connection.execute(
            f"SELECT sprint_id, count(*), {store.UNIT_SQL[unit]} FROM ({sql}) t GROUP BY sprint_id", params
        ).fetchall()
    }
    first: dict[UUID, list[UUID]] = {}
    for task, sprint in connection.execute(
        "SELECT id, sprint_id FROM (SELECT c.id, c.sprint_id,"
        f" row_number() OVER (PARTITION BY c.sprint_id ORDER BY c.rank) AS n FROM ({sql}) c) r"
        " WHERE n <= %s ORDER BY sprint_id, n",
        (*params, limit),
    ).fetchall():
        first.setdefault(sprint, []).append(task)
    return figures, first


def _figures(connection: Connection, unit: str, part: tuple[str, list[Any]]) -> tuple[int, int, bool]:
    """`(count, estimate, more)` of a part: over its first `COUNT_MAX` tasks by rank, and whether it holds more. One
    walk of the part along the rank (the index `task_backlog` of the backlog proper, `task_sprint` of a sprint,
    `task_todo` of the backlog of a board of another mode) that stops after `COUNT_MAX + 1` tasks, so the statement's
    time does not grow with the topic (rule E-87: a figure over every task of the topic took 135 ms at 100,000
    tasks)."""
    sql, params = part
    found = connection.execute(
        f"WITH w AS MATERIALIZED (SELECT * FROM ({sql}) c ORDER BY c.rank LIMIT %s)"
        f" SELECT count(*), {store.UNIT_SQL[unit]}, (SELECT count(*) FROM w) > %s"
        " FROM (SELECT * FROM w ORDER BY w.rank LIMIT %s) t",
        (*params, COUNT_MAX + 1, COUNT_MAX, COUNT_MAX),
    ).fetchone()
    count, estimate, more = cast(tuple[int, int, bool], found)
    return int(count), int(estimate), bool(more)


def _first(connection: Connection, part: tuple[str, list[Any]], limit: int, after: str | None = None) -> list[UUID]:
    sql, params = part
    page = "" if after is None else " WHERE rank > %s"
    found = connection.execute(
        f"SELECT id FROM ({sql}) c{page} ORDER BY rank LIMIT %s", (*params, *(() if after is None else (after,)), limit)
    ).fetchall()
    return [row[0] for row in found]


def _board(connection: Connection, user: UUID, org: UUID, ref: boards.BoardRef) -> tuple[dict[str, Any], list[UUID]]:
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    return boards.resolve(connection, org, ref), readable_workgroups(connection, org, user)


def backlog(
    connection: Connection, user: UUID, org: UUID, ref: boards.BoardRef, *, where: Any, options: reader.Reading
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/boards/{board}/backlog` (module docstring). `where` answers the query's condition for the
    workgroups the caller reads (called once); `options` are the reader's of the request (`tz`) for `readers`."""
    board, readable = _board(connection, user, org, ref)
    asked = where(readable)
    unit = board["estimate_unit"]
    sprints = (
        [] if board["computed"] or board["mode"] != "scrum" else store.open_of(connection, UUID(board["board_id"]))
    )
    sections = []
    shown: list[UUID] = []
    with task_query.bounded(connection, True):
        figures: dict[UUID, tuple[int, int]] = {}
        firsts: dict[UUID, list[UUID]] = {}
        if sprints:
            part = _part(board, readable, asked, [sprint.id for sprint in sprints])
            figures, firsts = _sprint_parts(connection, unit, part, SPRINT_ROWS)
        for sprint in sprints:
            count, estimate = figures.get(sprint.id, (0, 0))
            first = firsts.get(sprint.id, [])
            shown += first
            sections.append((sprint, count, estimate, first))
        part = _part(board, readable, asked, None)
        count, estimate, more = _figures(connection, unit, part)
        first = _first(connection, part, BACKLOG_ROWS)
        shown += first
    tasks, readers = boards_view._rows(connection, user, shown, options)
    by_id = {task["task_id"]: task for task in tasks}
    return {
        "board": board,
        "sprints": [
            {
                "sprint": sprint.json(),
                "count": found,
                "estimate": value,
                "tasks": [by_id[str(task)] for task in ids],
            }
            for sprint, found, value, ids in sections
        ],
        "backlog": {
            "count": count,
            "estimate": estimate,
            "more": more,
            "tasks": [by_id[str(task)] for task in first],
        },
        "sprints_planned": sum(1 for sprint in sprints if sprint.state == store.PLANNED),
        "readers": readers,
    }


def backlog_tasks(
    connection: Connection,
    user: UUID,
    org: UUID,
    ref: boards.BoardRef,
    *,
    sprint: str | None,
    where: Any,
    cursor: str | None,
    limit: int,
    options: reader.Reading,
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/boards/{board}/backlog/tasks`: one part page by page (module docstring), `readers` for the
    reader's options of the request."""
    board, readable = _board(connection, user, org, ref)
    named = boards_view.named_sprint(connection, org, board, sprint)
    asked = where(readable)
    after = None if cursor is None else boards_view._card_cursor(connection, org, readable, cursor)
    part = _part(board, readable, asked, named)
    with task_query.bounded(connection, True):
        total, estimate, more = _figures(connection, board["estimate_unit"], part)
        found = _first(connection, part, limit + 1, after)
    shown = found[:limit]
    tasks, readers = boards_view._rows(connection, user, shown, options)
    return {
        "tasks": tasks,
        "readers": readers,
        "next_cursor": boards_view.encode_cursor({"id": str(shown[-1])}) if len(found) > limit else None,
        "total": total,
        "estimate": estimate,
        "more": more,
    }


def health(connection: Connection, user: UUID, org: UUID, sprint: UUID, *, now: datetime, zone: Any) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/sprints/{sprint}/health` (module docstring)."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    held = store.of_org(connection, org, sprint)
    unit = cast(tuple[Any, ...], store.board_row(connection, held.board_id))[4]
    readable = readable_workgroups(connection, org, user)
    return {"health": health_of(connection, held, unit, readable, now.astimezone(zone).date())}
