"""Reading the attention records of an org (03-api.md section 4.6, ADR-076 sections 4 and 6).

Only tasks of the workgroups the caller reads appear (the rule of `wg:read`, `agent_hub.orgs.rights.wg_access`: an
active member with an unrevoked access; archived workgroups stay readable) - in the lists and in every counter.

- `list_attention`: the records of one category with their task rows, at most `limit` (default 50, max 100), ordered
  by the category's list order (`agent_hub.attention.derive.CATEGORIES`): `since ASC, task_id ASC` for
  `needs_decision` (longest waiting first), `since DESC, task_id DESC` otherwise. Filters: `mine` (the records that
  wait for the caller: of the tasks the caller owns, except one that waits for a person its ref names, and those whose
  ref names the caller - `needs_decision/assigned`, a task captured for the person, ADR-351, and
  `needs_decision/confirmation`, a send the person decides on, ADR-4759) and `since` (records whose
  `since`, the beginning of the reason they name, is at or after it). The cursor `next_before` has the form of the task
  lists (`agent_hub.device.tasks.encode_cursor`: the `since` of the page's last row and its task ID) and continues in
  the list order. The first page (without `before`) names the `total` of the list under all its filters, counted up to
  `TOTAL_MAX` + 1, which says "more than `TOTAL_MAX`"; a later page names none.
  With `overview` instead of `category` the list holds the open tasks of one overview (`working`, `pending`,
  `unknown`, `waiting`, `no_agent`; `agent_hub.attention.derive.OVERVIEW`): the records of its categories without
  `done/closed`, in the order of these categories (they share it). With `situation` (HOT-53;
  `agent_hub.attention.derive.SITUATIONS`) the list holds the open tasks of one situation: the records of its category
  with its reasons; `situation=closed` the closed tasks (`done/closed`, newest first - with `since` the tasks finished
  since then).
- `summary`: `needs_decision`, `needs_decision_mine`, `blocked`, `working` and `done_since` (the `done` records with
  `since` at or after the parameter, default the last 24 hours; a closed task's `since` is its close, by whoever booked
  it), `closed_since` (the part of them that is closed: "Finished today", the list `situation=closed`), the overview
  of the open tasks: `open_working`, `open_pending`, `open_unknown`, `open_waiting` and `open_no_agent` (every open task
  in exactly one of them, `overview_counts`), and the situations of the open tasks: `open_answer`, `open_person`,
  `open_merge`, `open_decision`, `open_stuck`, `open_paused`, `open_pull`, `open_result`, `open_todo`, `open_working`,
  `open_pending` and `open_unknown` (every open task in exactly one of them as well), and `open_total`, every open task
  (the sum of the situations; rule E-58: the hub computes it, its clients show it). `needs_decision` and
  `needs_decision_mine` also count the caller's own records of open deploy requests (`deploy_approvals`, ADR-849 section
  7), which wait for the caller like a task's decision; the open tasks' counters count tasks only, and
  `needs_decision_mine_tasks` is the part of `needs_decision_mine` that counts tasks: the number of the list
  `category=needs_decision&mine=1` (contracts/changes/LISTS-WAITING-TASKS.md).
- `summary_across` (`GET /v1/me/attention/summary`): the counters of `summary` for every org the caller is an active
  member of (`orgs`: each with its `org_id`, in the order of `GET /v1/me`, newest org first) and their sums (`total`) -
  the start page's tiles over every organization of the user.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.attention.derive import (
    ASCENDING,
    BLOCKED,
    CATEGORIES,
    CLOSED,
    DONE,
    NAMED_PERSON,
    NEEDS_DECISION,
    OVERVIEW,
    SITUATION_MERGE,
    SITUATIONS,
    WORK_DONE,
    WORK_MERGE,
    WORK_OF_OVERVIEW,
    WORKING,
    overview_of,
    situation_of,
    situation_reasons,
)
from agent_hub.attention.store import ROW_COLUMNS, ROW_WIDTH, attention_json
from agent_hub.device.tasks import decode_cursor, encode_cursor
from agent_hub.orgs.logs import member_orgs
from agent_hub.sessions import rows

Connection = psycopg.Connection[Any]
LIST_DEFAULT = 50
LIST_MAX = 100
TOTAL_MAX = 1000
"""How many records the `total` of a list names: `TOTAL_MAX` + 1 says "more than `TOTAL_MAX`" (ADR-1191: a count without
a bound grows with the list)."""
DONE_WINDOW = timedelta(hours=24)
_ROW_WIDTH = ROW_WIDTH
"""The attention columns come first, so a wider task row (more task columns of other packages) cannot shift them."""


READABLE = (
    "SELECT a.wg_id FROM hub.wg_access a JOIN hub.wg w ON w.id = a.wg_id"
    " JOIN hub.org_member m ON m.org_id = w.org_id AND m.principal_id = a.user_id AND m.removed_seq IS NULL"
    " WHERE w.org_id = %s AND a.user_id = %s AND a.revoked_seq IS NULL"
)
"""The workgroups of an org (first parameter) a user (second) reads: the statement of `readable_workgroups`, for a
statement that reads them together with other rows (`agent_hub.boards.ranks.anchor_gap`)."""


def readable_workgroups(connection: Connection, org: UUID, user: UUID) -> list[UUID]:
    """The workgroups of the org the user reads (module docstring)."""
    found = connection.execute(READABLE + " ORDER BY a.wg_id", (org, user)).fetchall()
    return [row[0] for row in found]


def page_sql(where: str, direction: str, categories: int) -> str:
    """The statement of one page of `list_attention`: the page's tasks first, from the attention records alone, then
    their columns and the figures of their links once for the whole page (`rows.pr_links_join`). Its last column is the
    number of records the walk found.

    `where` holds the conditions of one category over `hub.task_attention a`. Each category of an overview is a branch
    of its own that ends after the rows of the walk: with one category as a plain comparison the index
    `task_attention_list` gives the branch its order, which it cannot for a list of categories. The branches are merged
    and cut to the walk (`found`), and the page is the start of it. So one walk gives the first page and its total,
    also for a filter that leaves few records and therefore reads the whole category, and both come from one snapshot.

    Joined with `hub.task` before the cut, as until #2832, the statement read every task of the platform and sorted
    every record of the category with its task for one page, so its time grew with both (ADR-1191, inventory V-PR2832).
    """
    order = f"ORDER BY a.since {direction}, a.task_id {direction} LIMIT %s"
    branch = f"(SELECT a.task_id AS id, a.since FROM hub.task_attention a WHERE {where} {order})"
    return (
        f"WITH found AS MATERIALIZED (SELECT id, since FROM ({' UNION ALL '.join([branch] * categories)}) branches"
        f" ORDER BY since {direction}, id {direction} LIMIT %s),"
        f" page AS MATERIALIZED (SELECT id, since FROM found ORDER BY since {direction}, id {direction} LIMIT %s)"
        f" SELECT {ROW_COLUMNS}, {rows.task_columns('pl')}, (SELECT count(*) FROM found)"
        " FROM page JOIN hub.task_attention a ON a.task_id = page.id"
        f" JOIN hub.task t ON t.id = page.id {rows.pr_links_join('page', 'pl')}"
        f" ORDER BY a.since {direction}, a.task_id {direction}"
    )


def list_attention(
    connection: Connection,
    org: UUID,
    user: UUID,
    *,
    category: str | None,
    mine: bool,
    since: datetime | None,
    before: str | None,
    limit: int,
    overview: str | None = None,
    situation: str | None = None,
) -> dict[str, Any]:
    """One category - or one overview of the open tasks (`overview`), or one situation (`situation`), instead of
    `category` - of the org's records with their task rows (module docstring); the caller checked `org:member` and
    passes exactly one of the three."""
    if situation is not None:
        categories = [DONE if situation == CLOSED_LIST else SITUATIONS[situation][0]]
    else:
        categories = [cast(str, category)] if overview is None else list(OVERVIEW[overview])
    ascending = CATEGORIES[categories[0]][0] == ASCENDING  # the categories of an overview share their order
    clauses = ["a.org_id = %s", "a.category = %s", "a.wg_id = ANY(%s)"]
    readable = readable_workgroups(connection, org, user)
    params: list[Any] = []
    if overview is not None:
        clauses.append("NOT (a.category = %s AND a.reason = %s)")
        params.extend([DONE, CLOSED])
    if situation is not None:
        clause, values = situation_clause(situation)
        clauses.append(clause)
        params.extend(values)
    if mine:
        clauses.append("(a.owner_id = %s AND a.reason <> ALL(%s) OR a.reason = ANY(%s) AND a.ref_id = %s)")
        params.extend([user, list(NAMED_PERSON), list(NAMED_PERSON), user])
    if since is not None:
        clauses.append("a.since >= %s")
        params.append(since)
    if before is not None:
        at, task = decode_cursor(before)
        clauses.append(f"(a.since, a.task_id) {'>' if ascending else '<'} (%s, %s)")
        params.extend([at, task])
    direction = "ASC" if ascending else "DESC"
    walk = TOTAL_MAX + 1 if before is None else limit + 1  # the first page counts the list too
    found = connection.execute(
        page_sql(" AND ".join(clauses), direction, len(categories)),
        [*(value for name in categories for value in (org, name, readable, *params, walk)), walk, limit + 1],
    ).fetchall()
    page = found[:limit]
    items = [
        {"task": rows.task_row_json(row[_ROW_WIDTH:-1]), "attention": attention_json(row[:_ROW_WIDTH])} for row in page
    ]
    more = len(found) > limit  # then the page is full (limit >= 1)
    last = page[-1][:_ROW_WIDTH] if more else None
    answer = {"items": items, "next_before": None if last is None else encode_cursor(last[5], last[0])}
    # a list without a record has no row that names its number
    return {**answer, "total": int(found[0][-1]) if found else 0} if before is None else answer


def overview_counts(connection: Connection, org: UUID, wgs: list[UUID]) -> dict[str, int]:
    """The open tasks of the workgroups by overview (`agent_hub.attention.derive.overview_of`): every record of an open
    task counts in exactly one of `open_working`, `open_pending`, `open_unknown`, `open_waiting` and `open_no_agent` -
    and by situation (`situation_of`) in exactly one of `open_answer`, `open_person`, `open_merge`, `open_decision`,
    `open_stuck`, `open_paused`, `open_pull`, `open_result`, `open_todo`, `open_working`, `open_pending` and
    `open_unknown` (the last three are the overviews of the same names); `open_total` is every open task, the sum of the
    situations."""
    counts = dict.fromkeys(OVERVIEW, 0)
    situations = dict.fromkeys(SITUATIONS, 0)
    found = connection.execute(
        "SELECT category, reason, count(*) FROM hub.task_attention WHERE org_id = %s AND wg_id = ANY(%s)"
        " GROUP BY category, reason",
        (org, wgs),
    ).fetchall()
    for category, reason, count in found:
        name = overview_of(category, reason)
        if name is not None:
            counts[name] += int(count)
        situation = situation_of(category, reason)
        if situation is not None:
            situations[situation] += int(count)
    return {
        **{f"open_{name}": count for name, count in situations.items()},
        **{f"open_{name}": count for name, count in counts.items()},
        "open_total": sum(situations.values()),
    }


CLOSED_LIST = "closed"
"""The list value `situation=closed`: the closed tasks (`done/closed`), the list of "Finished today" with `since`."""
LIST_SITUATIONS = (*SITUATIONS, CLOSED_LIST)


def situation_clause(situation: str, alias: str = "a") -> tuple[str, list[Any]]:
    """The SQL condition (with its parameters) of the records of one situation (`situation_reasons`) or of the closed
    tasks (`CLOSED_LIST`)."""
    category, reasons, negated = (DONE, [CLOSED], False) if situation == CLOSED_LIST else situation_reasons(situation)
    clause = f"{alias}.category = %s AND {'NOT ' if negated else ''}{alias}.reason = ANY(%s)"
    return f"({clause})", [category, reasons]


def work_state_clause(state: str, alias: str = "a") -> tuple[str, list[Any]]:
    """The SQL condition (with its parameters) of the records of one task state of the design DFX Work
    (`agent_hub.attention.derive.work_state_of`): `done` the closed tasks, `merge` the situation `merge`, and
    `waiting`, `working`, `pending`, `unknown` and `noagent` the categories of their overview without `done/closed` and
    the situation `merge` - the same records `work_state_of` gives that state (a test compares both for every
    reason)."""
    if state == WORK_DONE:
        return situation_clause(CLOSED_LIST, alias)
    if state == WORK_MERGE:
        return situation_clause(SITUATION_MERGE, alias)
    overview = next(name for name, work in WORK_OF_OVERVIEW.items() if work == state)
    merge_category, merge_reasons = SITUATIONS[SITUATION_MERGE]
    clause = (
        f"({alias}.category = ANY(%s) AND NOT ({alias}.category = %s AND {alias}.reason = %s)"
        f" AND NOT ({alias}.category = %s AND {alias}.reason = ANY(%s)))"
    )
    return clause, [list(OVERVIEW[overview]), DONE, CLOSED, merge_category, list(merge_reasons or ())]


def summary(connection: Connection, org: UUID, user: UUID, since: datetime | None, now: datetime) -> dict[str, int]:
    """The counters over the readable workgroups (module docstring); the caller checked `org:member`."""
    done_after = now - DONE_WINDOW if since is None else since
    wgs = readable_workgroups(connection, org, user)
    row = connection.execute(
        "SELECT count(*) FILTER (WHERE category = %(nd)s), count(*) FILTER (WHERE category = %(nd)s"
        " AND (owner_id = %(user)s AND reason <> ALL(%(named)s) OR reason = ANY(%(named)s) AND ref_id = %(user)s)),"
        " count(*) FILTER (WHERE category = %(blocked)s),"
        " count(*) FILTER (WHERE category = %(working)s), count(*) FILTER (WHERE category = %(done)s),"
        " count(*) FILTER (WHERE category = %(done)s AND reason = %(closed)s)"
        " FROM hub.task_attention WHERE org_id = %(org)s AND wg_id = ANY(%(wgs)s)"
        " AND (category <> %(done)s OR since >= %(after)s)",
        {
            "nd": NEEDS_DECISION,
            "blocked": BLOCKED,
            "working": WORKING,
            "done": DONE,
            "closed": CLOSED,
            "user": user,
            "named": list(NAMED_PERSON),
            "org": org,
            "wgs": wgs,
            "after": done_after,
        },
    ).fetchone()
    counters = dict(zip(COUNTERS, (int(value) for value in cast(tuple[int, ...], row)), strict=True))
    # the caller's records of open deploy requests wait for the caller like a task's decision (ADR-849 section 7)
    deploys = deploy_approvals(connection, org, user, wgs, now)
    counters[MINE_TASKS] = counters["needs_decision_mine"]
    counters["needs_decision"] += deploys
    counters["needs_decision_mine"] += deploys
    return {**counters, **overview_counts(connection, org, wgs)}


DEPLOY_MINE = (
    "SELECT target_id, request, wg_id, since, not_after FROM hub.deploy_attention"
    " WHERE user_id = %s AND org_id = %s AND wg_id = ANY(%s::uuid[]) AND not_after > %s"
)
"""The caller's records of open deploy requests in the workgroups the caller reads (ADR-849 section 7): the statement
of `deploy_approvals` and of the list `agent_hub.deploy.attention.list_mine`, one range of `deploy_attention_user`. A
record whose request expired before the job `deploy.attention` ended it is left out."""


def deploy_approvals(connection: Connection, org: UUID, user: UUID, wgs: list[UUID], now: datetime) -> int:
    """How many records of open deploy requests wait for the caller in the org (module docstring)."""
    found = connection.execute(f"SELECT count(*) FROM ({DEPLOY_MINE}) mine", (user, org, wgs, now)).fetchone()
    return int(cast(tuple[int], found)[0])


COUNTERS = ("needs_decision", "needs_decision_mine", "blocked", "working", "done_since", "closed_since")
"""The counters of `summary` read from the categories; `overview_counts` adds the open tasks."""
MINE_TASKS = "needs_decision_mine_tasks"
"""The tasks of `needs_decision_mine`, without the deploy requests (module docstring)."""
SUMMARY_FIELDS = tuple(
    dict.fromkeys((*COUNTERS, MINE_TASKS, *(f"open_{name}" for name in (*SITUATIONS, *OVERVIEW)), "open_total"))
)
"""Every field of `summary` (a name that is both a situation and an overview stands once)."""


def summary_across(connection: Connection, user: UUID, since: datetime | None, now: datetime) -> dict[str, Any]:
    """The counters of every org the user is an active member of and their sums (module docstring)."""
    orgs = sorted(member_orgs(connection, user), key=lambda org: (org.created_at, org.id), reverse=True)
    each = [(org.id, summary(connection, org.id, user, since, now)) for org in orgs]
    total = {name: sum(counts[name] for _org, counts in each) for name in SUMMARY_FIELDS}
    return {"total": total, "orgs": [{"org_id": str(org), "summary": counts} for org, counts in each]}
