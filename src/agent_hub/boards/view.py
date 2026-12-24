"""The board the hub computes (ADR-906 section 3; work package WM-05): its columns with their cards, counts and WIP
marks, its swimlanes, and the full list of one column and of the lanes.

Every figure but one is the hub's over the tasks of the board's topic in the workgroups the caller reads (invariant 2
of ADR-906 section 12: no card, lane or count tells of a task the caller cannot read), under the same filters for every
figure of one answer. The one exception is the WIP count of a column (`wip_count`, `over_limit`), which invariant 2
names: the hub's over all tasks of the column, the same for every reader.

- **The status a task stands in** is the one the stored configuration gives it (`hub.board_status_key`, the twin of
  `agent_hub.workflows.store.final_status`): a task whose status goes and that waits for the job `workflows.moves`
  stands where its move takes it. A task stands in the column whose map shows its status; a task whose status no live
  column shows is not on the board.
- **A column** answers its status keys, its WIP limit, `count` - the hub's number of its cards for this reader under
  the request's filters -, `wip_count` - the hub's number of all tasks of the topic in the column, in every workgroup
  and without the request's filters (`_view_figures`) - and `over_limit`, true when `wip_count` is above the limit: a
  mark, never a refusal (a status change applies whatever a board's limit says), the same for every reader. `wip_count`
  tells a number and never a card, key, title or field of a task the reader cannot read. `cards` are the first `CARDS`
  cards of the column by rank, each a task row, with the per-reader parts beside them (`readers`).
- **Swimlanes** (the board's `swimlane`): `assignee` (a user ID), `epic` (the task's epic, derived from its parents
  when it is asked - an epic the caller reads, since a tree lives in one workgroup), `urgency` (a code), or `none`. A
  card without a value is in the lane `none`. The lanes are ordered by their number of cards, largest first, then by
  key, the lane `none` last; the view answers the first `LANES` and the number of all (`lanes_total`), the lanes route
  every lane page by page. `lane` filters the view and a column to one lane.
- **The query** (`query`, `tz`: the hub part of a query of ADR-906 section 6, as the task list takes it) filters every
  figure but the WIP count; an order of the query is refused (`400 request_invalid` at `/query/order`): a board is
  ordered by rank.
- **The sprint of a Scrum board** (ADR-906 section 4; work package WM-07): a stored board of mode `scrum` shows the
  tasks of one sprint - the one `sprint` names (a sprint of the board, `400 request_invalid` at `/sprint` otherwise),
  else its active sprint, else none, and then no card. `sprint` of the answer is that sprint (null for none and for a
  board of another mode, which takes no `sprint`: `400` at `/sprint`), and its WIP counts are over the tasks of that
  sprint. `summary.sprint` is its health for the reader (`agent_hub.workplan.health`, on the reader's day of `tz`).
- **The estimate** (work package WM-07): every column and the summary answer `estimate`, the hub's figure of the same
  cards in the board's unit (`estimate_unit`: points, remaining time in seconds, or tasks;
  `agent_hub.workplan.store.UNIT_SQL`).

A statement that takes longer than the query core allows is stopped (`agent_hub.tasks.query.bounded`).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.attention.read import readable_workgroups
from agent_hub.attention.store import with_attention
from agent_hub.boards import store
from agent_hub.clock import system_clock
from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError
from agent_hub.monitoring.capacity import _no_jit
from agent_hub.orgs import rights
from agent_hub.sessions import rows
from agent_hub.tasks import query as task_query
from agent_hub.tasks import reader
from agent_hub.tasks.fields import STATUSES, URGENCIES
from agent_hub.workplan import store as sprints
from agent_hub.workplan.health import health_of

Connection = psycopg.Connection[Any]
CARDS = 10
"""The cards of one column in the view."""
LANES = 10
"""The lanes in the view."""
PAGE_DEFAULT, PAGE_MAX = 50, 200
"""The cards of a column and the lanes one page of their list answers by default and at most."""
NO_VALUE = "none"
"""The key of the lane of the cards without a value."""
CURSOR_MAX = 256
LANE_SQL = {
    "assignee": "t.assignee_id::text",
    "urgency": "t.urgency",
    "epic": "(CASE WHEN p.issue_type = 'epic' OR (p.issue_type = 'custom'"
    " AND p.type_id IN (SELECT o.id FROM hub.issue_type o WHERE o.level = 'epic'))"
    " THEN p.id ELSE p.parent_id END)::text",
}
"""The key of a card's lane per swimlane (`none`: no lanes). The epic's is read from the card's parent `p`
(`LANE_JOIN`): the parent itself where it is of level epic, else the parent's parent -
`hub.task_level(p.issue_type, p.type_id) = 'epic'` written out, so the planner reads the own types once instead of
calling the function for every card (E-87)."""
LANE_JOIN = {"epic": " LEFT JOIN hub.task p ON p.id = t.parent_id"}
"""The join a swimlane's key needs (`LANE_SQL`)."""
STATUS_KEY = (
    "CASE WHEN t.status_id IS NULL THEN t.status WHEN m.status_id IS NOT NULL THEN COALESCE(m.key, t.status)"
    " ELSE hub.board_status_key(t.topic_id, t.status_id, t.status) END"
)
"""The status a task `t` of the board's topic stands in: `hub.board_status_key(t.topic_id, t.status_id, t.status)`,
with the function evaluated once per status of the organization (`MAP_CTE`, joined as `m`) instead of once per task -
the function's sub-selects keep the planner from inlining it, and per task it took 165 to 224 ms per statement over a
topic of 30,000 tasks (E-87). Without a status ID the function answers the category; a status ID the map does not hold
is answered by the function itself, so the value is the function's for every task. The cards of `_cards` stand where
this places them, read per status instead (`CARD_STATUSES`)."""
MAP_CTE = (
    "m AS MATERIALIZED (SELECT s.id AS status_id, hub.board_status_key(%s, s.id, NULL) AS key"
    " FROM hub.workflow_status s WHERE s.org_id = %s)"
)
"""The statuses of the board's organization with the key each stands in for the board's topic (`STATUS_KEY`), as a CTE
`m` of a statement that reads them more than once."""
STATUS_KEY_ROW = (
    "CASE WHEN t.status_id IS NULL THEN t.status"
    " WHEN EXISTS (SELECT 1 FROM m WHERE m.status_id = t.status_id)"
    " THEN COALESCE((SELECT m.key FROM m WHERE m.status_id = t.status_id), t.status)"
    " ELSE hub.board_status_key(t.topic_id, t.status_id, t.status) END"
)
"""`STATUS_KEY` for one task `t` at a time, over the CTE `m` (`MAP_CTE`): no join, so a walk of the topic's tasks in the
order of an index (`task_org_topic_rank`) keeps that order and stops at its limit."""


@dataclass(frozen=True)
class Asked:
    """The filters of a request: the lane (None: all), the condition of the query's hub part, and for a Scrum board
    the sprint it shows (`scrum` true, `sprint` None: no sprint, so no card)."""

    lane: str | None = None
    where: tuple[list[str], list[Any]] = ([], [])
    scrum: bool = False
    sprint: UUID | None = None


def named_sprint(connection: Connection, org: UUID, board: dict[str, Any], text: str | None) -> UUID | None:
    """The sprint a request names for a board: None, or a sprint of the stored board (`400 request_invalid` at
    `/sprint` for any other text, of any length)."""
    if text is None:
        return None
    try:
        if len(text) != 36:
            raise ValueError("no ID")
        sprint = UUID(text)
        if str(sprint) != text:
            raise ValueError("no ID in its canonical form")
    except ValueError:
        raise _invalid("/sprint") from None
    held = sprints.find(connection, sprint)
    if held is None or held.org_id != org or str(held.board_id) != board["board_id"]:
        raise _invalid("/sprint")
    return sprint


def shown_sprint(
    connection: Connection, org: UUID, board: dict[str, Any], text: str | None
) -> tuple[bool, sprints.Sprint | None]:
    """`(scrum, sprint)` of a request (module docstring): whether the board is a stored Scrum board, and the sprint it
    shows - the named one, else the active one, else none. A board of another mode takes no `sprint` (`400` at
    `/sprint`)."""
    scrum = not board["computed"] and board["mode"] == "scrum"
    if not scrum:
        if text is not None:
            raise _invalid("/sprint")
        return False, None
    named = named_sprint(connection, org, board, text)
    if named is not None:
        return True, sprints.find(connection, named)
    return True, sprints.active_of(connection, UUID(board["board_id"]))


def _invalid(pointer: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [pointer]})


def check_lane(swimlane: str, lane: str | None) -> str | None:
    """`lane` of a request for a board of `swimlane`: `none` or a value of the swimlane's kind - an urgency code, or an
    ID in its canonical form of 36 lower-case characters (`400 request_invalid` at `/lane` otherwise, an ID in upper
    case too, and for a board without lanes)."""
    if lane is None:
        return None
    if swimlane == store.NO_LANE:
        raise _invalid("/lane")
    if lane == NO_VALUE:
        return lane
    if swimlane == "urgency":
        if lane not in URGENCIES:
            raise _invalid("/lane")
        return lane
    try:
        if str(UUID(lane)) != lane:
            raise ValueError("no ID in its canonical form")
    except ValueError:
        raise _invalid("/lane") from None
    return lane


def _keys(board: dict[str, Any]) -> tuple[list[str], list[str]]:
    """The live columns' `(column IDs, status keys)` of a board, one pair per key."""
    columns: list[str] = []
    keys: list[str] = []
    for column in board["columns"]:
        if column["archived_at"] is None:
            for key in column["statuses"]:
                columns.append(column["column_id"])
                keys.append(key)
    return columns, keys


CARD_STATUSES = (
    "WITH RECURSIVE present(status_id) AS ("
    "(SELECT t.status_id FROM hub.task t WHERE t.org_id = %s AND t.topic_id = %s AND t.status_id IS NOT NULL"
    " ORDER BY t.status_id LIMIT 1)"
    " UNION ALL SELECT (SELECT t.status_id FROM hub.task t WHERE t.org_id = %s AND t.topic_id = %s"
    " AND t.status_id > p.status_id ORDER BY t.status_id LIMIT 1) FROM present p WHERE p.status_id IS NOT NULL),"
    " k(column_id, key) AS MATERIALIZED (SELECT * FROM unnest(%s::text[], %s::text[])),"
    " hit(status_id, column_id, category) AS MATERIALIZED (SELECT p.status_id, k.column_id,"
    " CASE WHEN p.key IS NULL THEN k.key END"
    " FROM (SELECT status_id, hub.board_status_key(%s, status_id, NULL) AS key FROM present"
    " WHERE status_id IS NOT NULL) p"
    " JOIN k ON k.key = COALESCE(p.key, k.key) AND (p.key IS NOT NULL OR k.key = ANY(%s::text[])))"
)
"""The statuses the tasks of the board's topic in the board's organization hold, each with the live column it stands in
(`hit`): the topic's distinct status IDs from a skip scan of `task_org_topic_status` (one probe per status, not one row
per task), each placed by `hub.board_status_key` once - the status of the task's own workflow, of another workflow of
the organization (its topic's mapping) and, until `workflows.topic_repair` has run, of another organization alike. A
status the function answers no key for stands where the task's category stands (`category`: the column of each
category key), as `STATUS_KEY` answers `t.status` then. `k` are the live columns' `(column_id, key)` pairs."""


def _cards(board: dict[str, Any], org: UUID, readable: Sequence[UUID], asked: Asked) -> tuple[str, list[Any]]:
    """The statement of the board's cards (`id`, `rank`, `column_id`, `lane`, `category` and the values of their
    estimate: `points`, `remaining_seconds`, `estimate_seconds`) under the request's filters, of a Scrum board those of
    the sprint it shows. The tasks of the board's topic in the board's organization (a topic ref is unique only within
    it, ADR-906 section 1) are read per column along the index `task_org_topic_status`: those with a status ID by the
    statuses that stand in a live column (`CARD_STATUSES`), those without one by their category - the column
    `STATUS_KEY` gives each task, without evaluating it per task, so a column reads its own tasks only (E-87; [V32])."""
    columns, keys = _keys(board)
    lane = LANE_SQL.get(board["swimlane"], "NULL::text")
    clauses = ["t.wg_id = ANY(%s::uuid[])", *asked.where[0]]
    filters: list[Any] = [list(readable), *asked.where[1]]
    if asked.lane == NO_VALUE:
        clauses.append(f"{lane} IS NULL")
    elif asked.lane is not None:
        clauses.append(f"{lane} = %s")
        filters.append(asked.lane)
    if asked.scrum:
        clauses.append("t.sprint_id = %s")
        filters.append(asked.sprint)
    topic = board["topic_id"]
    shown = (
        f"t.id, t.rank, {lane} AS lane, t.status AS category, t.points, t.remaining_seconds, t.estimate_seconds"
        f" FROM hub.task t{LANE_JOIN.get(board['swimlane'], '')}"
    )
    where = " AND ".join(clauses)
    sql = (
        f"{CARD_STATUSES}"
        # a task with a status ID stands where its status stands (`hit`), one column's statuses at a time
        f" SELECT c.id, c.rank, h.column_id, c.lane, c.category, c.points, c.remaining_seconds, c.estimate_seconds"
        f" FROM hit h CROSS JOIN LATERAL (SELECT {shown} WHERE t.org_id = %s AND t.topic_id = %s"
        f" AND t.status_id = h.status_id AND (h.category IS NULL OR t.status = h.category) AND {where} OFFSET 0) c"
        # a task without one stands where its category stands
        f" UNION ALL SELECT c.id, c.rank, k.column_id, c.lane, c.category, c.points, c.remaining_seconds,"
        f" c.estimate_seconds FROM k CROSS JOIN LATERAL (SELECT {shown} WHERE t.org_id = %s AND t.topic_id = %s"
        f" AND t.status_id IS NULL AND t.status = k.key AND {where} OFFSET 0) c"
    )
    params: list[Any] = [
        org,
        topic,
        org,
        topic,
        columns,
        keys,
        topic,
        list(STATUSES),
        org,
        topic,
        *filters,
        org,
        topic,
        *filters,
    ]
    return sql, params


WORK_MEM = "32MB"
"""The memory of the board's statements in their transaction (`roomy`): the cards of a topic of 40,000 tasks with their
column, lane and category fit, so neither the view's one read nor the groupings and sorts spill to disk (measured: the
default of 4 MB wrote the view's 40,000 rows to temporary files twice, as `agent_hub.monitoring.capacity` found for its
grouping)."""

PREPARED = False
"""The board's statements over the tasks of its topic are never prepared (`prepare=False`, as
`agent_hub.pulls.overview._prepare`, `agent_hub.prflow.view.read` and `agent_hub.scheduler.reach`): PostgreSQL plans
them with the request's organization, topic and columns each time and never switches to a generic plan. psycopg
prepares a statement at its fifth execution on a connection, and the generic plan guesses one task per topic: over a
topic of 100,000 tasks the view's one read then took 726 ms instead of 45 ms and the count of a column's cards 2,466 ms
instead of 76 ms (M-PR2190 of the hub call inventory)."""


def roomy(connection: Connection) -> None:
    """`WORK_MEM` and no JIT compilation for the rest of the request's transaction. The planner's cost of the view's
    walk of `task_topic_rank` per column passes the thresholds of JIT compilation, which then took 30 to 490 ms of a
    statement whose work takes about 40 ms (measured): compiling costs more than these short reads take, as
    `agent_hub.monitoring.capacity._no_jit` found for its reads, whose step this reuses."""
    connection.execute("SELECT pg_catalog.set_config('work_mem', %s, true)", (WORK_MEM,))
    _no_jit(connection)


ViewFigures = tuple[
    dict[str, int], list[tuple[str, str]], dict[str, int], list[dict[str, Any]], int, dict[str, int], dict[str, int]
]
"""`(counts per column, first cards as (column, task) by column and rank, counts per category, the first lanes, the
number of lanes, WIP counts per column, estimates per column)` of a view."""


def _view_figures(
    connection: Connection, board: dict[str, Any], org: UUID, readable: Sequence[UUID], asked: Asked
) -> ViewFigures:
    """Every figure of the view from one read of the topic's tasks (E-87): the tasks of the board's topic in the board's
    organization (a topic ref is unique only within it, ADR-906 section 1) - of a Scrum
    board those of the sprint it shows (WM-07) - with their column, lane and category, and `shown` - in a workgroup the
    caller reads, under the request's query and lane (the cards of `_cards`). The WIP count of a column is over all of
    them - every workgroup, without the request's filters, the same for every reader of the board, the exception of a
    bound that ADR-906 section 12, invariant 2 names for it; it tells a number, never a task. Every other figure is
    over the shown ones only, the lanes in the order of `_lanes`: the figures six statements answered before, from one
    grouped pass over the topic (a group per column, category, lane and `shown`, with its estimate in the board's unit,
    `agent_hub.workplan.store.UNIT_SQL`) instead of six scans, and each column's first cards from a walk of the index
    `task_org_topic_rank` that stops after `CARDS` (`STATUS_KEY_ROW`). A board whose live columns show no status has no
    task on it: every figure is empty, without a statement (its column `CASE` would have no `WHEN`)."""
    columns, keys = _keys(board)
    if not keys:
        return {}, [], {}, [], 0, {}, {}
    sprint = " AND t.sprint_id = %s" if asked.scrum else ""
    sprint_params: list[Any] = [asked.sprint] if asked.scrum else []
    lane = LANE_SQL.get(board["swimlane"], "NULL::text")
    shown = ["t.wg_id = ANY(%s::uuid[])", *asked.where[0]]
    shown_params: list[Any] = [list(readable), *asked.where[1]]
    if asked.lane == NO_VALUE:
        shown.append(f"{lane} IS NULL")
    elif asked.lane is not None:
        shown.append(f"{lane} = %s")
        shown_params.append(asked.lane)
    shown_sql = f"COALESCE(({' AND '.join(shown)}), false)"
    joined = LANE_JOIN.get(board["swimlane"], "")
    live = list(dict.fromkeys(columns))
    # the column of a task as its number in `live` (a CASE, not a join: the planner then counts the topic's tasks
    # rightly, hashes instead of sorting and groups by a number)
    place: list[Any] = []
    for column_id, key in zip(columns, keys, strict=True):
        place += [key, live.index(column_id)]
    numbered = " ".join("WHEN %s THEN %s::int" for _key in keys)
    roomy(connection)
    found = connection.execute(
        f"WITH {MAP_CTE},"
        # the topic's tasks once, grouped: a group per column, category, lane and whether the caller is shown them
        f" g AS (SELECT col, category, lane, shown, count(*) AS n, {sprints.UNIT_SQL[board['estimate_unit']]} AS e"
        f" FROM (SELECT CASE {STATUS_KEY} {numbered} END AS col, t.status AS category, {lane} AS lane,"
        f" {shown_sql} AS shown, t.points, t.remaining_seconds, t.estimate_seconds"
        f" FROM hub.task t LEFT JOIN m ON m.status_id = t.status_id{joined}"
        f" WHERE t.org_id = %s AND t.topic_id = %s{sprint}) t"
        " WHERE col IS NOT NULL GROUP BY 1, 2, 3, 4),"
        " l AS (SELECT lane, sum(n)::bigint AS n FROM g WHERE shown GROUP BY lane)"
        " SELECT (SELECT COALESCE(jsonb_object_agg((%s::text[])[col + 1], n), '{}')"
        " FROM (SELECT col, sum(n)::bigint AS n FROM g WHERE shown GROUP BY col) x),"
        # each column's first cards along `task_org_topic_rank`, in the order of the rank, up to `CARDS`: a walk of the
        # index that stops at the limit, for the columns that have a card
        " (SELECT COALESCE(jsonb_agg(jsonb_build_array(f.column_id, f.id) ORDER BY f.column_id, f.rank), '[]')"
        " FROM (SELECT DISTINCT col, (%s::text[])[col + 1] AS column_id FROM g WHERE shown) live CROSS JOIN LATERAL"
        f" (SELECT live.column_id, t.id, t.rank FROM hub.task t{joined} WHERE t.org_id = %s AND t.topic_id = %s{sprint}"
        f" AND {shown_sql} AND CASE {STATUS_KEY_ROW} {numbered} END = live.col ORDER BY t.rank LIMIT %s) f),"
        " (SELECT COALESCE(jsonb_object_agg(category, n), '{}')"
        " FROM (SELECT category, sum(n)::bigint AS n FROM g WHERE shown GROUP BY category) x),"
        " (SELECT COALESCE(jsonb_agg(jsonb_build_array(lane, n) ORDER BY (lane IS NULL), n DESC, lane), '[]')"
        " FROM (SELECT lane, n FROM l ORDER BY (lane IS NULL), n DESC, lane LIMIT %s) x),"
        " (SELECT count(*) FROM l),"
        " (SELECT COALESCE(jsonb_object_agg((%s::text[])[col + 1], n), '{}')"
        " FROM (SELECT col, sum(n)::bigint AS n FROM g GROUP BY col) x),"
        " (SELECT COALESCE(jsonb_object_agg((%s::text[])[col + 1], e), '{}')"
        " FROM (SELECT col, sum(e)::bigint AS e FROM g WHERE shown GROUP BY col) x)",
        (
            board["topic_id"],
            org,
            *place,
            *shown_params,
            org,
            board["topic_id"],
            *sprint_params,
            live,
            live,
            org,
            board["topic_id"],
            *sprint_params,
            *shown_params,
            *place,
            CARDS,
            LANES,
            live,
            live,
        ),
        prepare=PREPARED,
    ).fetchone()
    counts, first, categories, lane_rows, total, wip, estimates = cast(tuple[Any, ...], found)
    if board["swimlane"] == store.NO_LANE:
        lane_rows, total = [], 0
    return (
        {str(key): int(value) for key, value in counts.items()},
        [(str(column), str(task)) for column, task in first],
        {str(key): int(value) for key, value in categories.items()},
        [{"key": NO_VALUE if key is None else key, "count": int(count)} for key, count in lane_rows],
        int(total),
        {str(key): int(value) for key, value in wip.items()},
        {str(key): int(value) for key, value in estimates.items()},
    )


def _rows(
    connection: Connection, user: UUID, ids: Sequence[UUID], options: reader.Reading | None = None
) -> tuple[list[dict[str, Any]], list[Any]]:
    """The task rows of `ids` in that order, with their attention, and the per-reader parts beside them for the
    reader's options of the request (`agent_hub.tasks.reader.Reading`). Without options the reader's day is the UTC day
    of the system clock, as for a request that names no `tz`; the board's routes and the backlog's
    (`agent_hub.workplan.view`) always pass the request's options."""
    if options is None:
        options = reader.reading(None, system_clock())
    if not ids:
        return [], []
    # the figures of the cards' links read once for the page (`rows.pr_links_join`, as the rank page of the task list)
    found = {
        row[0]: row
        for row in connection.execute(
            "WITH page AS MATERIALIZED (SELECT DISTINCT unnest(%s::uuid[]) AS id)"
            f" SELECT {rows.task_columns('pl')} FROM page JOIN hub.task t ON t.id = page.id"
            f" {rows.pr_links_join('page', 'pl')}",
            (list(ids),),
        ).fetchall()
    }
    tasks = with_attention(connection, [rows.task_row_json(found[task]) for task in ids])
    return tasks, reader.readers(connection, user, list(ids), options)


def _board(connection: Connection, user: UUID, org: UUID, ref: store.BoardRef) -> tuple[dict[str, Any], list[UUID]]:
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    return store.resolve(connection, org, ref), readable_workgroups(connection, org, user)


def _asked(
    connection: Connection,
    org: UUID,
    board: dict[str, Any],
    readable: Sequence[UUID],
    *,
    lane: str | None,
    where: Any,
    sprint: str | None,
) -> tuple[Asked, sprints.Sprint | None]:
    """The filters of a request and the sprint the board shows (module docstring)."""
    checked = check_lane(board["swimlane"], lane)
    scrum, shown = shown_sprint(connection, org, board, sprint)
    asked = Asked(checked, where(readable), scrum, None if shown is None else shown.id)
    return asked, shown


def view(
    connection: Connection,
    user: UUID,
    org: UUID,
    ref: store.BoardRef,
    *,
    lane: str | None,
    where: Any,
    options: reader.Reading,
    sprint: str | None = None,
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/boards/{board}/view` (module docstring). `where` answers the query's condition for the
    workgroups the caller reads (called once); `options` are the reader's of the request (`tz`) for `readers` and, with
    their day, for the health of the sprint shown."""
    board, readable = _board(connection, user, org, ref)
    asked, shown = _asked(connection, org, board, readable, lane=lane, where=where, sprint=sprint)
    with task_query.bounded(connection, True):
        counts, first, categories, lanes, total, wip, estimates = _view_figures(connection, board, org, readable, asked)
    # the cards in the order of the board's columns, each column's by rank: the order of `readers` follows the board,
    # never the IDs of its columns
    place = {column["column_id"]: index for index, column in enumerate(board["columns"])}
    first = sorted(first, key=lambda found: place[found[0]])
    ids = [UUID(task) for _column, task in first]
    tasks, readers = _rows(connection, user, ids, options)
    by_id = {task["task_id"]: task for task in tasks}
    per_column: dict[str, list[dict[str, Any]]] = {}
    for column, task in first:
        per_column.setdefault(column, []).append(by_id[str(task)])
    columns = []
    for column in board["columns"]:
        if column["archived_at"] is not None:
            continue
        load = wip.get(column["column_id"], 0)
        limit = column["wip_max"]
        columns.append(
            {
                "column_id": column["column_id"],
                "statuses": column["statuses"],
                "wip_max": limit,
                "count": counts.get(column["column_id"], 0),
                "estimate": estimates.get(column["column_id"], 0),
                "wip_count": load,
                "over_limit": limit is not None and load > limit,
                "cards": per_column.get(column["column_id"], []),
            }
        )
    health = None
    if shown is not None:
        health = health_of(connection, shown, board["estimate_unit"], readable, options.day)
    body: dict[str, Any] = {
        "board": board,
        "sprint": None if shown is None else shown.json(),
        "columns": columns,
        "summary": {
            "total": sum(counts.values()),
            "estimate": sum(estimates.values()),
            "by_category": {category: categories.get(category, 0) for category in ("todo", "inProgress", "completed")},
            "sprint": health,
        },
        "readers": readers,
    }
    if board["swimlane"] != store.NO_LANE:
        body["lanes"], body["lanes_total"] = lanes, total
    return body


def _lanes(
    connection: Connection,
    board: dict[str, Any],
    cards: str,
    params: list[Any],
    *,
    after: tuple[int, int, str] | None,
    limit: int,
) -> tuple[list[dict[str, Any]], int]:
    """A page of the lanes (`{key, count}` in their order, module docstring) after the place `after` (`(empty, -count,
    key)` of the last lane of the page before), and the number of all lanes."""
    if board["swimlane"] == store.NO_LANE:
        return [], 0
    grouped = f"SELECT lane, count(*) AS n FROM ({cards}) c GROUP BY lane"
    # the page and the number of all lanes from one grouping (the window counts before the page's place and limit)
    page = "" if after is None else " WHERE ((lane IS NULL)::int, -n, COALESCE(lane, '')) > (%s, %s, %s)"
    found = connection.execute(
        f"SELECT lane, n, total FROM (SELECT lane, n, count(*) OVER () AS total FROM ({grouped}) g) w{page}"
        " ORDER BY (lane IS NULL), n DESC, lane LIMIT %s",
        (*params, *(after or ()), limit),
        prepare=PREPARED,
    ).fetchall()
    if found:
        total = int(found[0][2])
    else:  # a page after the last lane names none, so the number comes on its own
        total = cast(
            tuple[int], connection.execute(f"SELECT count(*) FROM ({grouped}) g", params, prepare=PREPARED).fetchone()
        )[0]
    return [{"key": NO_VALUE if lane is None else lane, "count": count} for lane, count, _total in found], total


def encode_cursor(data: dict[str, Any]) -> str:
    return b64u_encode(canonical(data))


def decode_cursor(text: str) -> dict[str, Any]:
    """The object of a cursor of this module; anything else - of any length - is `400 request_invalid` at `/cursor`."""
    try:
        if len(text) > CURSOR_MAX:
            raise ValueError("too long")
        data = json.loads(b64u_decode(text))
        if not isinstance(data, dict) or encode_cursor(data) != text:
            raise ValueError("not a cursor")
    except (CryptoError, ValueError, TypeError):
        raise _invalid("/cursor") from None
    return data


def _card_cursor(connection: Connection, org: UUID, readable: Sequence[UUID], text: str) -> str:
    """The rank after which the next page of cards starts: the rank the cursor's task - the last card of the page
    before - holds now. The cursor names that task, never a rank (the rank is hub-internal); a cursor whose task is no
    task of the organization the caller reads is `400 request_invalid` at `/cursor`."""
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


def _lane_cursor(text: str) -> tuple[int, int, str]:
    data = decode_cursor(text)
    empty, count, key = data.get("e"), data.get("n"), data.get("k")
    if (
        empty not in (0, 1)
        or type(count) is not int
        or not 0 < count <= task_query.NUMBER_MAX
        or not isinstance(key, str)
    ):
        raise _invalid("/cursor")
    return cast(int, empty), -count, key


def column_cards(
    connection: Connection,
    user: UUID,
    org: UUID,
    ref: store.BoardRef,
    column: str,
    *,
    lane: str | None,
    where: Any,
    cursor: str | None,
    limit: int,
    options: reader.Reading,
    sprint: str | None = None,
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/boards/{board}/columns/{column}/cards`: the cards of one live column by rank, a page after
    the card `cursor` names (`_card_cursor`), with `total`, the column's count under the same filters (`404 not_found`
    for a column the board does not show), and `readers` for the reader's options of the request; a Scrum board's
    cards are those of the sprint it shows."""
    board, readable = _board(connection, user, org, ref)
    if column not in {found["column_id"] for found in board["columns"] if found["archived_at"] is None}:
        raise HubError("not_found")
    asked = _asked(connection, org, board, readable, lane=lane, where=where, sprint=sprint)[0]
    after = None if cursor is None else _card_cursor(connection, org, readable, cursor)
    cards, params = _cards(board, org, readable, asked)
    with task_query.bounded(connection, True):
        roomy(connection)
        total = cast(
            tuple[int],
            connection.execute(
                f"SELECT count(*) FROM ({cards}) c WHERE column_id = %s", (*params, column), prepare=PREPARED
            ).fetchone(),
        )[0]
        page = "" if after is None else " AND rank > %s"
        found = connection.execute(
            f"SELECT id, rank FROM ({cards}) c WHERE column_id = %s{page} ORDER BY rank LIMIT %s",
            (*params, column, *(() if after is None else (after,)), limit + 1),
            prepare=PREPARED,
        ).fetchall()
    shown = found[:limit]
    tasks, readers = _rows(connection, user, [task for task, _rank in shown], options)
    more = len(found) > limit
    return {
        "tasks": tasks,
        "readers": readers,
        "next_cursor": encode_cursor({"id": str(shown[-1][0])}) if more else None,
        "total": total,
    }


def lanes(
    connection: Connection,
    user: UUID,
    org: UUID,
    ref: store.BoardRef,
    *,
    where: Any,
    cursor: str | None,
    limit: int,
    sprint: str | None = None,
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/boards/{board}/lanes`: every lane of the board with its number of cards, page by page in the
    view's order (module docstring); `total` the number of all lanes. A board without swimlane answers none; a Scrum
    board's lanes are those of the sprint it shows."""
    board, readable = _board(connection, user, org, ref)
    asked = _asked(connection, org, board, readable, lane=None, where=where, sprint=sprint)[0]
    after = None if cursor is None else _lane_cursor(cursor)
    cards, params = _cards(board, org, readable, asked)
    with task_query.bounded(connection, True):
        roomy(connection)
        found, total = _lanes(connection, board, cards, params, after=after, limit=limit + 1)
    shown = found[:limit]
    more = len(found) > limit
    last = shown[-1] if shown else None
    following = (
        encode_cursor(
            {"e": int(last["key"] == NO_VALUE), "n": last["count"], "k": "" if last["key"] == NO_VALUE else last["key"]}
        )
        if more and last is not None
        else None
    )
    return {"lanes": shown, "next_cursor": following, "total": total}
