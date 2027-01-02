"""Reading tasks and sessions for browsers (03-api.md section 4.6).

- `list_tasks(wg)`: the tasks of the workgroup newest first (`created_at DESC, id DESC`, 02-data-model.md section 1
  rule 5), optional `state`, at most `limit` (default 50, max 200), cursor `next_before` in the form of the device
  task list (`agent_hub.device.tasks.encode_cursor`: b64u of canonical `{"at": <microseconds>, "id"}`). With
  `order="activity"` (KOR-32) the order is the latest activity (`last_activity_at DESC, id DESC`) and the cursor holds
  the last activity of the page's last row instead of its creation time (the task overview of the web client merges
  the lists of several workgroups by activity and pages each with its own cursor). The ticket filters of ADR-107
  (`status`, `urgency`, `assignee`, `topic`; `none` for tasks without a person or topic) combine with the state.
  `mine` ("My tasks") keeps the tasks the caller created or is assigned to (`MINE_SQL`); the counters take it too.
  `order="urgency"` (ADR-108) puts the most urgent first, then the latest activity; its cursor adds the rank.
  `order` = a consumption figure (`tokens`, `value`, `core_time`, `memory_peak`, `runtime`, `equivalent`; ADR-477
  sections 4 and 7) puts the largest first, then the ID; every row then carries `consumption`, the six figures (a CPU
  or memory never measured is null and orders last, as -1), and the cursor the figure. The figures are the kept ones
  (`agent_hub.consumption.figures`).
  `overview` (`working`, `waiting`, `no_agent`) keeps the open tasks of one overview of the start page: their
  attention record (`agent_hub.attention.derive.OVERVIEW`, the one rule of the three numbers) belongs to it;
  `situation` (HOT-53: `answer`, `person`, `merge`, `decision`, `stuck`, `paused`, `pull`, `result`, `todo`, `working`)
  the open tasks of one situation (`agent_hub.attention.derive.SITUATIONS`, the start page's tiles); `closed_since` the
  tasks closed at or after an instant (the route's `done_today`: the tasks `done_today` counts). Every row carries
  its `attention` (the `attention_row` with the state word, the overview, the situation and the next step; null while
  the backfill has not derived one), so a list never guesses a row's state from its filter.
- `list_org_tasks(org, wgs)`: the tasks of several workgroups of one organization in one list, by the latest activity,
  with the same filters and the bounded `total` of the tasks they leave (`GET /v1/orgs/{org}/tasks`).
- `count_tasks(wgs)`: the counters of the task dashboard per status, per urgency, per overview and per situation
  (ADR-108 section 1), per task state of the design DFX Work (`agent_hub.attention.derive.WORK_STATES`) and the tasks
  closed since the start of the reader's day (`done_today`, "Finished today").
- `get_task(task)`: the task row, its sessions as a tree order (depth, creation), each with its usage and its newest
  100 transitions, the newest 100 task transitions and the task's attention record (`attention_row`, null while the
  backfill has not derived one; the state of its agent on the web client's tab "Details"), `model_switch`, the task's
  newest model switch (`model_switch`, null without one), `retry_at`, the time the runner continues a refused turn of
  the task by itself, and `main_stop`, the class of the refusal when the last turn of the task's main session was
  refused by the model provider (`stop_facts`, each null without one), and `usage`, the task totals of the chat's usage
  strip
  (`agent_hub.consumption.totals.usage_totals`, over every session of the task), and `contents_expired_before`, the
  time before which the tool, hook and read records of its sessions are no longer stored
  (`agent_hub.storage.expired.expired_before`, null while it began later). `urgency_hold(task)` is the open hold
  of the task's main session by the urgency rule (ADR-1148 section 7 point 2), which the route adds while the switch
  `urgency_quota_pause` is on.
- `get_session(session)`: the session row, its newest 1000 transitions, usage, VM, the IDs of its first 1000
  children (oldest first), `undelivered_control`, a stop or interrupt the hub accepted that has not taken effect in
  time, with its reason (`agent_hub.sessions.controls.undelivered`; null without one), `device_online`, whether the
  session's device is online now (`agent_hub.stream.presence.is_online`, null without a device), and `subscriptions`,
  the subscriptions that served it (`agent_hub.subscriptions.sessions`, ADR-103 section 5) with `decision`,
  why it runs on its model access (`agent_hub.models.explain`, ADR-818 section 8), and `contents_expired_before` as
  for the task.

Rows hold metadata only; the title and every content stay in events.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.attention.derive import (
    CLOSED,
    DONE,
    OVERVIEW,
    SITUATIONS,
    WORK_DONE,
    WORK_STATES,
    overview_of,
    situation_of,
    work_state_of,
)
from agent_hub.attention.read import situation_clause, work_state_clause
from agent_hub.attention.store import row_json as attention_row_json
from agent_hub.attention.store import with_attention
from agent_hub.consumption import figures
from agent_hub.consumption.totals import usage_totals
from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical
from agent_hub.crypto.errors import CryptoError
from agent_hub.device.tasks import EPOCH, decode_cursor, encode_cursor
from agent_hub.errors import HubError
from agent_hub.log.platform import PlatformState
from agent_hub.models import explain
from agent_hub.sessions import controls, rows
from agent_hub.sessions.derive import main_stop_sql, retry_until_sql
from agent_hub.storage import expired
from agent_hub.stream import presence
from agent_hub.subscriptions import sessions as served
from agent_hub.tasks import kept, query, query_fields

Connection = psycopg.Connection[Any]
LIST_DEFAULT = 50
LIST_MAX = 200
TASK_TRANSITIONS = 100
SESSIONS_MAX = 100
SESSION_TRANSITIONS = 1000
CHILDREN_MAX = 1000
"""The IDs of a session's children in one answer; the number of children is a hub setting (ADR-088 section 2)."""


ORDERS = {"created": ("t.created_at", 6), "activity": ("t.last_activity_at", 8)}
"""List orders: the time column and its index in `rows.TASK_COLUMNS` (the cursor's time)."""
NONE = "none"
Condition = tuple[list[str], list[Any]]
"""Conditions over `hub.task t` with their parameters."""
NO_CONDITION: Condition = ([], [])
JoinedCondition = tuple[list[str], list[Any], list[str]]
"""Conditions with their parameters and the joins after `hub.task t` they read (`query.joined_condition`)."""
NO_JOINED_CONDITION: JoinedCondition = ([], [], [])
COUNTED_SOURCES = {query_fields.ATTENTION[0]: query_fields.ATTENTION_CODES}
"""The derived sources the counters' statement holds itself (`query.joined_condition`, `provided`): it joins the
attention record of each task as `a` (`_counted`), so `overview` and `situation` are read from that join."""


OVERVIEW_SQL = "a.category = ANY(%s) AND NOT (a.category = %s AND a.reason = %s)"
"""The attention record `a` of a task of one overview of the open tasks (`agent_hub.attention.derive.OVERVIEW`, the
start page's three numbers): it has a category of the overview and is not `done/closed`."""
RECORDED_SQL = "EXISTS (SELECT 1 FROM hub.task_attention a WHERE a.task_id = t.id AND a.wg_id = %s AND {}) IS TRUE"
"""A task of the listed workgroup whose attention record meets a condition over `a` (a record carries its task's
workgroup, which never changes). `IS TRUE` keeps the planner from joining the records: it reads the matching ones of the
workgroup once into a hash, or probes one per task where they do not fit its memory. As a join, an order walked one
probe per task until a rare match filled the page (`order=urgency` with `situation=merge` at 100,000 tasks: 90 ms
against 39 ms this way, #4177, ADR-1191)."""

DONE_SINCE_SQL = (
    "t.id = ANY(ARRAY(SELECT a.task_id FROM hub.task_attention a WHERE a.wg_id = %s AND a.category = %s"
    " AND a.reason = %s AND a.since >= %s))"
)
"""A task of the listed workgroup closed at or after an instant (contracts/changes/DFX-WORK-STATES.md, "Finished
today"): its record is `done/closed` and entered it then (a closed task's `since` is its close) - the tasks
`done_today` of `count_tasks` counts (`work_state_of` `done` and `fresh`). The IDs are read first, on the index
`task_attention_wg` (a record carries its task's workgroup, which never changes), as one value of the statement: a
reused connection runs the prepared statement with its generic plan, and an `EXISTS` per task there walked every
task of the workgroup (19.6 ms at 40,000 tasks against 0.3 ms this way; inventory M56, ADR-1191)."""
DONE_SINCE_ORG_SQL = DONE_SINCE_SQL.replace("a.wg_id = %s", "a.org_id = %s")
"""`DONE_SINCE_SQL` for the list of an organization (`list_org_tasks`), on the index `task_attention_list`; the list's
own condition keeps the workgroups the caller reads."""


_AGENTS_SQL = "ARRAY(SELECT id FROM hub.agent WHERE user_id = %s)"
MINE_SQL = (
    f"(t.owner_id = %s OR t.assignee_id = %s OR t.owner_id = ANY({_AGENTS_SQL}) OR t.assignee_id = ANY({_AGENTS_SQL}))"
)
"""A task of one person ("My tasks", the query `mine=1`; parameters: the user four times): the person created it or is
assigned to it - the task's owner or its person is that user or an agent account of that user (ADR-082: an agent acts
for its user). The agents are read once into an array, never per task row."""


@dataclass(frozen=True)
class TicketFilter:
    """The ticket filters of a list (ADR-107 section 5): a status, an urgency, a person and a topic (an ID, or `none`
    for tasks without one), the overview of the open tasks (`working`, `waiting`, `no_agent`; ADR-108) and their
    situation (`agent_hub.attention.derive.SITUATIONS`, HOT-53), the task state of the design DFX Work (`work_state`,
    `agent_hub.attention.derive.WORK_STATES`: the same tasks `by_work_state` counts), `closed_since`, the closed tasks
    whose record entered `done/closed` at or after that instant (`DONE_SINCE_SQL`; the list's `done_today`: the same
    tasks `done_today` of the counters counts), and `mine`, the user whose own tasks are kept (the caller, whom the
    route resolves from the authenticated request - never an ID of the query; `MINE_SQL`); None filters nothing."""

    status: str | None = None
    urgency: str | None = None
    assignee: UUID | str | None = None
    topic: UUID | str | None = None
    overview: str | None = None
    situation: str | None = None
    mine: UUID | None = None
    work_state: str | None = None
    closed_since: datetime | None = None

    def clauses(self, wg: UUID | None = None, org: UUID | None = None) -> tuple[list[str], list[Any]]:
        """The SQL conditions over `hub.task t` and their parameters; `wg` is the listed workgroup, whose attention
        records alone are then read (`RECORDED_SQL`, `DONE_SINCE_SQL`; only the list of one workgroup sets it), `org`
        the listed organization, whose attention records alone are then read (`list_org_tasks`; a record carries its
        task's organization)."""
        record, of = ("a.task_id = t.id", []) if org is None else ("a.org_id = %s AND a.task_id = t.id", [org])
        clauses: list[str] = []
        params: list[Any] = []
        if self.mine is not None:
            clauses.append(MINE_SQL)
            params.extend([self.mine] * 4)
        recorded: list[tuple[str, Sequence[Any]]] = []
        if self.overview is not None:
            recorded.append((OVERVIEW_SQL, (list(OVERVIEW[self.overview]), DONE, CLOSED)))
        if self.situation is not None:
            recorded.append(situation_clause(self.situation))
        if self.work_state is not None:
            recorded.append(work_state_clause(self.work_state))
        for condition, values in recorded:
            if wg is not None:
                clauses.append(RECORDED_SQL.format(condition))
                params.extend([wg, *values])
            else:
                clauses.append(f"EXISTS (SELECT 1 FROM hub.task_attention a WHERE {record} AND {condition})")
                params.extend([*of, *values])
        if self.closed_since is not None:
            clauses.append(DONE_SINCE_SQL)
            params.extend([wg, DONE, CLOSED, self.closed_since])
        given: tuple[tuple[str, UUID | str | None], ...] = (
            ("status", self.status),
            ("urgency", self.urgency),
            ("assignee_id", self.assignee),
            ("topic_id", self.topic),
        )
        for column, value in given:
            if value == NONE:
                clauses.append(f"t.{column} IS NULL")
            elif value is not None:
                clauses.append(f"t.{column} = %s")
                params.append(value)
        return clauses, params


URGENCY = "urgency"
URGENCY_RANKS = {"low": 0, "normal": 1, "high": 2, "urgent": 3}
RANK_SQL = "(CASE t.urgency WHEN 'urgent' THEN 3 WHEN 'high' THEN 2 WHEN 'normal' THEN 1 ELSE 0 END)"
"""The rank of a task's urgency for `order=urgency` (ADR-108 section 2): the most urgent first. The index
`task_wg_urgency` holds this expression, so a changed one needs an index of its own."""


def encode_rank_cursor(rank: int, at: datetime, task: UUID) -> str:
    """The cursor of `order=urgency`: the rank, the last activity in microseconds and the ID of a page's last row."""
    micros = (at - EPOCH) // timedelta(microseconds=1)
    return b64u_encode(canonical({"at": micros, "id": str(task), "rank": rank}))


def decode_rank_cursor(text: str) -> tuple[int, datetime, UUID]:
    """`(rank, last_activity_at, id)` of an urgency cursor; anything else is `400 request_invalid`."""
    try:
        data = json.loads(b64u_decode(text))
        rank, at, task = data["rank"], EPOCH + timedelta(microseconds=data["at"]), UUID(data["id"])
        if rank not in URGENCY_RANKS.values() or encode_rank_cursor(rank, at, task) != text:
            raise ValueError("not a cursor")
    except (CryptoError, ValueError, TypeError, KeyError, OverflowError):
        raise HubError("request_invalid", detail={"pointers": ["/before"]}) from None
    return rank, at, task


def encode_figure_cursor(value: int, task: UUID) -> str:
    """The cursor of an order by a consumption figure (ADR-477 section 4): the figure (-1: never measured) and the ID of
    a page's last row."""
    return b64u_encode(canonical({"id": str(task), "value": value}))


def decode_figure_cursor(text: str) -> tuple[int, UUID]:
    """`(value, id)` of a figure cursor; anything else is `400 request_invalid`."""
    try:
        data = json.loads(b64u_decode(text))
        value, task = data["value"], UUID(data["id"])
        if type(value) is not int or value < -1 or encode_figure_cursor(value, task) != text:
            raise ValueError("not a cursor")
    except (CryptoError, ValueError, TypeError, KeyError):
        raise HubError("request_invalid", detail={"pointers": ["/before"]}) from None
    return value, task


RANK = "rank"
"""`order=rank` (ADR-906 section 3, work package WM-05; a value of the route only while `work_management` is on): the
one order a person sets, ascending by `task.rank`. The rank is hub-internal: the list answers the order, never a rank,
and its cursor names the page's last task, never its rank (`encode_order_rank_cursor`)."""
RANK_CURSOR_MAX = 128
"""The longest cursor of `order=rank`: the base64url of `{"id": <a task ID>}`."""


def encode_order_rank_cursor(task: UUID) -> str:
    """The cursor of `order=rank`: the ID of a page's last task - a task the reader was just answered -, so the cursor
    tells nothing the page did not (no rank, ADR-906 section 12, invariant 2)."""
    return b64u_encode(canonical({"id": str(task)}))


def decode_order_rank_cursor(text: str) -> UUID:
    """The task of an `order=rank` cursor; anything else - of any length - is `400 request_invalid` at `/before`."""
    try:
        if len(text) > RANK_CURSOR_MAX:
            raise ValueError("too long")
        task = UUID(json.loads(b64u_decode(text))["id"])
        if encode_order_rank_cursor(task) != text:
            raise ValueError("not a cursor")
    except (CryptoError, ValueError, TypeError, KeyError, AttributeError):
        raise HubError("request_invalid", detail={"pointers": ["/before"]}) from None
    return task


def _by_rank(
    connection: Connection, wg: UUID, clauses: list[str], params: list[Any], *, before: str | None, limit: int
) -> dict[str, Any]:
    """`order=rank`: ascending by rank; the cursor names the page's last task. The next page starts after the rank that
    task holds when it is asked for; a cursor whose task is no task of the workgroup is `400 request_invalid` at
    `/before`, like any other cursor out of form (a task the reader cannot read is answered like an unknown one)."""
    if before is not None:
        task = decode_order_rank_cursor(before)
        held = connection.execute("SELECT rank FROM hub.task WHERE id = %s AND wg_id = %s", (task, wg)).fetchone()
        if held is None:
            raise HubError("request_invalid", detail={"pointers": ["/before"]})
        clauses.append("t.rank > %s")
        params.append(held[0])
    # the page's tasks by rank first, then their columns with the figures of their links read once for the whole page
    # (`rows.pr_links_join`): the same rows as one read per row, without scanning the links three times per row (WM-08)
    found = connection.execute(
        f"WITH page AS MATERIALIZED (SELECT t.id, t.rank FROM hub.task t WHERE {' AND '.join(clauses)}"
        f" ORDER BY t.rank LIMIT %s) SELECT {rows.task_columns('pl')} FROM page JOIN hub.task t ON t.id = page.id"
        f" {rows.pr_links_join('page', 'pl')} ORDER BY page.rank",
        (*params, limit + 1),
    ).fetchall()
    page = found[:limit]
    return {
        "tasks": with_attention(connection, [rows.task_row_json(row) for row in page]),
        "next_before": encode_order_rank_cursor(page[-1][0]) if len(found) > limit else None,
    }


def list_tasks(
    connection: Connection,
    wg: UUID,
    *,
    state: str | None,
    before: str | None,
    limit: int,
    order: str = "created",
    ticket: TicketFilter | None = None,
    where: Condition = NO_CONDITION,
    sort: Sequence[tuple[str, bool]] = (),
) -> dict[str, Any]:
    """The tasks of a workgroup, newest first (module docstring); the caller checked `wg:read`. `where` is the
    condition of a query's hub part and `sort` its order (`agent_hub.tasks.query`), which then replaces `order`."""
    clauses = ["t.wg_id = %s"]
    params: list[Any] = [wg]
    if state is not None:
        clauses.append("t.state = %s")
        params.append(state)
    more, values = (ticket or TicketFilter()).clauses(wg)
    clauses += [*more, *where[0]]
    params += [*values, *where[1]]
    if sort:
        return query.ordered_page(connection, clauses, params, sort, before=before, limit=limit)
    if order == URGENCY:
        if ticket is not None and ticket.urgency in URGENCY_RANKS:  # one rank: the index is read from there alone
            clauses.append(f"{RANK_SQL} = %s")
            params.append(URGENCY_RANKS[ticket.urgency])
        return _by_urgency(connection, clauses, params, before=before, limit=limit)
    if order == RANK:
        return _by_rank(connection, wg, clauses, params, before=before, limit=limit)
    if order in figures.ORDERS:
        return _by_figure(connection, wg, clauses, params, order, before=before, limit=limit)
    column, at_index = ORDERS[order]
    if before is not None:
        at, task = decode_cursor(before)
        clauses.append(f"({column}, t.id) < (%s, %s)")
        params.extend([at, task])
    params.append(limit + 1)
    found = rows.task_rows(connection, " AND ".join(clauses), params, ((column, True),))
    page = found[:limit]
    return {
        "tasks": with_attention(connection, [rows.task_row_json(row[:-1]) for row in page]),
        "next_before": encode_cursor(page[-1][at_index], page[-1][0]) if len(found) > limit else None,
    }


ORG_TOTAL_MAX = 1_000
"""The largest total `list_org_tasks` answers exactly; one more means more than it (`tests/platform/fixed_limits.json`,
as `agent_hub.automation.store.RUNS_TOTAL_MAX`)."""


HELD_MAX = 5_000
"""The most tasks `_held` names: with more of them the walk of `list_org_tasks`, which needs 1,001, ends early."""


def _held(connection: Connection, org: UUID, wgs: list[UUID], required: tuple[str, list[Any]]) -> list[UUID] | None:
    """The tasks of the workgroups `wgs` of the organization whose attention record meets `required`
    (`query.Required`). None when they are more than `HELD_MAX`, and when a task without a record meets it as well
    (`situation empty`): no record names it. `OFFSET 0` keeps the codes of a record a value of their own: merged into
    the condition they are derived again in each of its clauses."""
    condition, values = required
    ((alias, codes),) = COUNTED_SOURCES.items()
    found = connection.execute(
        "SELECT CASE WHEN count(*) <= %s THEN coalesce(array_agg(h.task_id), '{}') END"
        f" FROM (SELECT {alias}.task_id FROM (SELECT a.task_id, c.* FROM hub.task_attention a"
        f" CROSS JOIN LATERAL ({codes}) c WHERE a.org_id = %s AND a.wg_id = ANY(%s) OFFSET 0) {alias}"
        f" WHERE {condition} LIMIT %s) h"
        " HAVING NOT EXISTS (SELECT 1 FROM (SELECT NULL::text AS category, NULL::text AS reason) a"
        f" CROSS JOIN LATERAL ({codes}) {alias} WHERE {condition})",
        [HELD_MAX, org, wgs, *values, HELD_MAX + 1, *values],
        prepare=False,
    ).fetchone()
    return None if found is None else found[0]


def _narrowed(connection: Connection, org: UUID, wgs: list[UUID], required: query.Required) -> Condition:
    """A condition over `hub.task t` that every task of the query meets and that reads no attention record, from the
    few records the query can match (`_held`); none when too many tasks would meet it to be worth it: the walk of
    `list_org_tasks` then ends early.

    With few records in all ways of the query a task is one of theirs, or matches in a way that asks nothing of the
    record. Else it is one of the records that match by themselves, or meets what the other ways ask of the task.

    When those other ways only name tasks (`Required.named`), at most `HELD_MAX`, the condition is one list of tasks:
    the database looks them up by their IDs, while with an `or` it walked every task (26 ms at 100,000 tasks). For a
    long list the walk is the faster one."""
    held, others = _held(connection, org, wgs, required.records), required.beside
    if held is not None and required.named is not None and required.named.count <= HELD_MAX:
        return ["t.id = ANY(%s::uuid[])"], [query.union([query.Members.of(held), required.named])]
    if held is None:
        others = required.rest
        if required.alone is not None:
            held = None if required.alone == required.records else _held(connection, org, wgs, required.alone)
            if held is None:
                return NO_CONDITION
    parts = [*([] if held is None else [("t.id = ANY(%s)", [held])]), *([] if others is None else [others])]
    if not parts:
        return NO_CONDITION
    return [f"({' OR '.join(sql for sql, _values in parts)})"], [value for _sql, values in parts for value in values]


def list_org_tasks(
    connection: Connection,
    org: UUID,
    wgs: list[UUID],
    *,
    state: str | None,
    before: str | None,
    limit: int,
    ticket: TicketFilter,
    joined: JoinedCondition = NO_JOINED_CONDITION,
    required: query.Required | None = None,
) -> dict[str, Any]:
    """The tasks of the workgroups `wgs` of the organization in one list, by the latest activity, then the ID (both
    descending), and `total`, the tasks the filters leave in all of them, not only behind the cursor, counted up to
    `ORG_TOTAL_MAX` + 1. The caller checked that the user reads each of `wgs`. `joined` is the condition of a query's
    hub part with the derived sources the statement joins (`agent_hub.tasks.query.joined_condition`), as the counters
    read it, and `required` what that query requires of the attention record and of the task
    (`agent_hub.tasks.query.required_of`).

    Each page is a read of its own: a task with new activity since the page before stands at the start of the list, so
    the later pages do not hold it, also when no page showed it yet, and `total` is counted again.

    A walk through the tasks that finds few of them ends nowhere and reads the attention record of every task (75 ms
    and more at 100,000 tasks). So the records `required` asks for are read first, and when they are few, the statement
    reads the records of their tasks alone and of those the query can match without one (`_narrowed`). It still checks
    the whole filter. The caller of a query runs both in one snapshot (`REPEATABLE READ`): else a task whose record came
    to meet it between them would be missing beside one whose record ceased to, an answer of no moment.

    The page and the total are one statement: `matched` walks the tasks in the list's order (the index
    `task_org_activity`), as IDs with their activity, and ends at the total's bound (ADR-1191). The first page is its
    start. A later page is taken from it as well while it holds every matching task. Else, with more tasks than the
    total counts, a second statement walks from the cursor and ends with the page: both walks in one statement had the
    database plan the condition twice for every later page. So the caller of a later page runs both in one snapshot too:
    else a task that ceased to match between them would be counted in the total and missing on the page. Only the tasks
    of the page get their columns. Each is planned for its own values (`prepare=False`): the generic plan of a prepared
    statement knows neither how many workgroups the caller reads nor what a filter leaves."""
    clauses_of, params_of, joins = joined
    if joins:
        # one condition, not one per clause: the planner takes each for a filter that halves the tasks, and for many of
        # them it reads and sorts every task instead of ending the walk; `_narrowed` holds what the task alone decides
        clauses_of = [f"COALESCE({' AND '.join(clauses_of)}, FALSE)"]
    clauses = ["t.org_id = %s", "t.wg_id = ANY(%s)", *clauses_of]
    params: list[Any] = [org, wgs, *params_of]
    if state is not None:
        clauses.append("t.state = %s")
        params.append(state)
    more, values = replace(ticket, closed_since=None).clauses(org=org)
    clauses += more
    params += values
    if ticket.closed_since is not None:
        clauses.append(DONE_SINCE_ORG_SQL)
        params += [org, DONE, CLOSED, ticket.closed_since]
    attention = ""
    if joins:  # the records of this organization alone, as `TicketFilter.clauses` reads them
        attention = " LEFT JOIN hub.task_attention a ON a.org_id = %s AND a.task_id = t.id"
        params.insert(0, org)
    more, values = NO_CONDITION if required is None else _narrowed(connection, org, wgs, required)
    clauses += more
    params += values
    source = f"hub.task t{attention}{''.join(f' {join}' for join in joins)}"
    matching = f"SELECT t.id, t.last_activity_at AS at FROM {source} WHERE {' AND '.join(clauses)}"
    walk = " ORDER BY t.last_activity_at DESC, t.id DESC LIMIT %s"
    most = max(limit, ORG_TOTAL_MAX) + 1
    cursor = None if before is None else decode_cursor(before)

    def walked(condition: str, values: list[Any], ends: int, behind: str, start: list[Any]) -> list[Any]:
        """The first `ends` tasks of the walk counted, and of those `behind` the page with its columns."""
        return connection.execute(
            f"WITH matched AS MATERIALIZED ({matching}{condition}{walk}),"
            " counted AS MATERIALIZED (SELECT count(*) AS total FROM matched),"
            f" page AS MATERIALIZED (SELECT m.id, m.at FROM matched m{behind} ORDER BY m.at DESC, m.id DESC LIMIT %s)"
            f" SELECT counted.total, page.at, {rows.task_columns('pl')} FROM counted"
            f" LEFT JOIN page ON true LEFT JOIN hub.task t ON t.id = page.id {rows.pr_links_join('page', 'pl')}"
            " ORDER BY page.at DESC, page.id DESC",
            [*params, *values, ends, *start, limit + 1],
            prepare=False,
        ).fetchall()

    if cursor is None:
        found = walked("", [], most, "", [])
    else:
        behind = " WHERE (m.at, m.id) < (%s, %s) AND (SELECT total FROM counted) < %s"
        found = walked("", [], most, behind, [*cursor, most])
    total = found[0][0]
    if cursor is not None and total == most:
        found = walked(" AND (t.last_activity_at, t.id) < (%s, %s)", [*cursor], limit + 1, "", [])
    listed = [row[1:] for row in found if row[1] is not None]  # a page without a task is one row with the total alone
    page = listed[:limit]
    return {
        "tasks": with_attention(connection, [rows.task_row_json(row[1:]) for row in page]),
        "next_before": encode_cursor(page[-1][0], page[-1][1]) if len(listed) > limit else None,
        "total": min(total, ORG_TOTAL_MAX + 1),
    }


def _by_urgency(
    connection: Connection, clauses: list[str], params: list[Any], *, before: str | None, limit: int
) -> dict[str, Any]:
    """`order=urgency`: the most urgent first, then the latest activity, then the ID (all descending)."""
    if before is not None:
        rank, at, task = decode_rank_cursor(before)
        clauses.append(f"({RANK_SQL}, t.last_activity_at, t.id) < (%s, %s, %s)")
        params.extend([rank, at, task])
    params.append(limit + 1)
    order = ((RANK_SQL, True), ("t.last_activity_at", True))
    found = rows.task_rows(connection, " AND ".join(clauses), params, order)
    page = found[:limit]
    last = page[-1] if len(found) > limit else None
    return {
        "tasks": with_attention(connection, [rows.task_row_json(row[:-2]) for row in page]),
        "next_before": None if last is None else encode_rank_cursor(last[-2], last[-1], last[0]),
    }


def _by_figure(
    connection: Connection,
    wg: UUID,
    clauses: list[str],
    params: list[Any],
    order: str,
    *,
    before: str | None,
    limit: int,
) -> dict[str, Any]:
    """An order by a consumption figure (ADR-477 section 4): the largest first, then the ID (both descending); every row
    carries the task's `consumption` figures, so a merge of several lists keeps the order. A CPU or memory never
    measured is null in the row and orders as -1: after every measured one.

    The figures are the kept ones (`agent_hub.consumption.figures`), and only the page's tasks get their columns. All
    tasks of the workgroup are read in the index of the order, which ends with the page. The tasks of a filter
    (`clauses` beside the workgroup's) are read first and then ordered: a walk along the index finds none of them until
    its end when they are few or have the smallest figures, as the tasks nobody started. One statement: one snapshot,
    so the cursor's figure is the order's."""
    key = figures.order_key(order)
    matched, source = "", "hub.task_figure f"
    values: list[Any] = [wg]
    if len(clauses) > 1:
        matched = f"matched AS MATERIALIZED (SELECT t.id FROM hub.task t WHERE {' AND '.join(clauses)}), "
        source, values = "matched m JOIN hub.task_figure f ON f.task_id = m.id", [*params, wg]
    behind = ""
    if before is not None:
        behind = f" AND ({key}, f.task_id) < (%s, %s)"
        values.extend(decode_figure_cursor(before))
    found = connection.execute(
        f"WITH {matched}page AS MATERIALIZED (SELECT f.task_id AS id, {key} AS place, {figures.picked()} FROM {source}"
        f" WHERE f.wg_id = %s{behind} ORDER BY {key} DESC, f.task_id DESC LIMIT %s)"
        f" SELECT {rows.task_columns('pl')}, {figures.picked('page')} FROM page"
        f" JOIN hub.task t ON t.id = page.id {rows.pr_links_join('page', 'pl')}"
        " ORDER BY page.place DESC, page.id DESC",
        [*values, limit + 1],
    ).fetchall()
    width = len(figures.ORDERS)
    page = [(row[:-width], dict(zip(figures.ORDERS, row[-width:], strict=True))) for row in found[:limit]]
    last = page[-1] if len(found) > limit else None
    return {
        "tasks": with_attention(
            connection, [{**rows.task_row_json(row), "consumption": values} for row, values in page]
        ),
        "next_before": None if last is None else encode_figure_cursor(_order_value(last[1][order]), last[0][0]),
    }


def _order_value(value: int | None) -> int:
    """The figure a cursor names: -1 for one never measured (module docstring)."""
    return -1 if value is None else value


STATUS_KEYS = ("todo", "inProgress", "completed")
URGENCY_KEYS = tuple(URGENCY_RANKS)


def _counted(
    connection: Connection,
    clauses: list[str],
    params: list[Any],
    ticket: TicketFilter,
    group: str | None,
    *,
    today: datetime,
    joins: Sequence[str] = (),
) -> tuple[list[tuple[Any, ...]], list[tuple[str | None, int]]]:
    """The rows of the counters - `(status, urgency, category, reason, fresh, count)` of the tasks of the conditions,
    `fresh` whether the reason the record names began at or after `today` (the start of the reader's day) - and, with
    `group`, the tasks that match every filter of `ticket` per value of that field: both from one statement, so the
    groups add up to the `total` of the same snapshot. The groups come in their order (the largest count first, then
    the value, null last) and are one more than `GROUPS_MAX` at most (the hub answers no more). `joins` are the
    derived sources the clauses read (`agent_hub.tasks.query.joined_condition`), joined after the attention record;
    they take no parameters."""
    selected = "SELECT t.status, t.urgency, a.category, a.reason, COALESCE(a.since >= %s, FALSE) AS fresh"
    joined = "".join(f" {join}" for join in joins)
    source = f"FROM hub.task t LEFT JOIN hub.task_attention a ON a.task_id = t.id{joined} WHERE {' AND '.join(clauses)}"
    grouping = "GROUP BY 1, 2, 3, 4, 5"
    if group is None:
        return connection.execute(f"{selected}, count(*) {source} {grouping}", [today, *params]).fetchall(), []
    every, values = ticket.clauses()
    hit = " AND ".join(every) or "TRUE"
    found = connection.execute(
        f"WITH m AS MATERIALIZED ({selected}, {query.group_sql(group)} AS g, ({hit}) AS hit {source})"
        " SELECT 0, m.status, m.urgency, m.category, m.reason, m.fresh, NULL::text, count(*) FROM m"
        " GROUP BY m.status, m.urgency, m.category, m.reason, m.fresh"
        " UNION ALL SELECT s.part, s.status, s.urgency, s.category, s.reason, s.fresh, s.g, s.n FROM (SELECT 1 AS"
        " part, NULL AS status, NULL AS urgency, NULL AS category, NULL AS reason, NULL::boolean AS fresh, m.g,"
        " count(*) AS n FROM m WHERE m.hit GROUP BY m.g ORDER BY n DESC, m.g ASC NULLS LAST LIMIT %s) s",
        [today, *values, *params, query.GROUPS_MAX + 1],
    ).fetchall()
    return [row[1:6] + row[7:] for row in found if row[0] == 0], [(row[6], row[7]) for row in found if row[0] == 1]


def kept_selection(ticket: TicketFilter) -> kept.By | None:
    """The one selection of the counts per dimension a request with exactly one of a person, a topic and "My tasks"
    reads (`agent_hub.tasks.kept.By`; ADR-108 section 1b, part 2); None with none or with two of them."""
    given = [
        ("assignee", ticket.assignee),
        ("topic", ticket.topic),
        ("mine", ticket.mine),
    ]
    chosen = [(kind, value) for kind, value in given if value is not None]
    if len(chosen) != 1:
        return None
    kind, value = chosen[0]
    if kind == "mine":
        return kept.By("mine", user=cast(UUID, value))
    return kept.By(kind, "" if value == NONE else str(value))


def count_tasks(
    connection: Connection,
    wgs: list[UUID],
    *,
    state: str | None,
    ticket: TicketFilter,
    where: Condition = NO_CONDITION,
    joined: JoinedCondition | None = None,
    group: str | None = None,
    today: datetime,
) -> dict[str, Any]:
    """The counters of the task dashboard (ADR-108 section 1) over the workgroups `wgs` (the caller checked that
    it reads each): per status the tasks that match every filter but the status, per urgency those that match every
    filter but the urgency, per overview and per situation of the open tasks (`overview_of` and `situation_of` of the
    attention record) those that match every filter but the overview, the situation and the task state, per task state
    of the design DFX Work (`work_state_of`; the closed tasks under `done`, filter `work_state`) the same tasks,
    `done_today` the part of `done` closed at or after `today` (the start of the reader's day,
    `agent_hub.tasks.days.start_of`; a closed task's `since` is its close), and `total`
    the tasks that match all of them - so a click on a counter gives that many. A request the kept counts serve but
    cannot answer exactly yet - a workgroup's counts being built, more tasks marked than a request corrects - over
    workgroups of more than `kept.PRESENT_MAX` tasks answers `{"counting": {"reason": ...}}` instead of every figure
    (`kept.counting`). `where` is the condition of a query's
    hub part (`agent_hub.tasks.query`): one more filter of every counter. With `group`, a hub field of the query
    language, the answer also holds `groups`: the tasks `total` counts, per value of that field (`_counted`).
    `joined` is the same condition with its derived sources as joins of the statement
    (`agent_hub.tasks.query.joined_condition`), taken instead of `where` when given: the attention record is then read
    with the statement's join of the tasks, not by a sub-select per task, so a tree over `situation` or `overview`
    stays within its maximum on a large workgroup (ADR-1191)."""
    clauses_of, params_of, joins = (*where, []) if joined is None else joined
    clauses = ["t.wg_id = ANY(%s)", *clauses_of]
    params: list[Any] = [wgs, *params_of]
    if state is not None:
        clauses.append("t.state = %s")
        params.append(state)
    more, values = TicketFilter(assignee=ticket.assignee, topic=ticket.topic, mine=ticket.mine).clauses()
    # ADR-108 section 1b: without a tree and a grouping, and with at most one of a person, a topic and "My tasks", the
    # counts the hub keeps answer (`agent_hub.tasks.kept`); else, or while they cannot answer exactly, the present read
    by = kept_selection(ticket)
    plain = not clauses_of and not joins and group is None and (not more or by is not None)
    found = kept.counted_rows(connection, wgs, state=state, today=today, by=by) if plain else None
    grouped: list[tuple[str | None, int]] = []
    if found is None and plain and kept.on_slot(today) and not kept.present_fits(connection, wgs):
        # the kept counts cannot answer exactly yet, and the present read of so many tasks would take longer than a
        # request may (Review 2 of #2239 at b4948d6, finding 1): no figure, the state instead (`kept.counting`)
        return {"counting": kept.counting(connection, wgs, by=by is not None)}
    if found is None:
        found, grouped = _counted(connection, clauses + more, params + values, ticket, group, today=today, joins=joins)
    by_status = dict.fromkeys(STATUS_KEYS, 0)
    by_urgency = dict.fromkeys(URGENCY_KEYS, 0)
    by_overview = dict.fromkeys(OVERVIEW, 0)
    by_situation = dict.fromkeys(SITUATIONS, 0)
    by_work_state = dict.fromkeys(WORK_STATES, 0)
    done_today = 0
    total = 0
    for status, urgency, category, reason, fresh, count in found:
        # a task without a record yet (the backfill derives it) is in no overview, no situation and no task state
        overview = None if category is None else overview_of(category, reason)
        situation = None if category is None else situation_of(category, reason)
        work = None if category is None else work_state_of(category, reason)
        status_ok = ticket.status is None or status == ticket.status
        urgency_ok = ticket.urgency is None or urgency == ticket.urgency
        # the overview, the situation and the task state are one choice of the tasks' records: their counters ignore
        # all three
        open_ok = (
            (ticket.overview is None or overview == ticket.overview)
            and (ticket.situation is None or situation == ticket.situation)
            and (ticket.work_state is None or work == ticket.work_state)
        )
        by_status[status] += count if urgency_ok and open_ok else 0
        by_urgency[urgency] += count if status_ok and open_ok else 0
        if overview is not None and status_ok and urgency_ok:
            by_overview[overview] += count
        if situation is not None and status_ok and urgency_ok:
            by_situation[situation] += count
        # the task states join the overviews, the situation `merge` and the closed tasks: they ignore both as well
        if work is not None and status_ok and urgency_ok:
            by_work_state[work] += count
            done_today += count if work == WORK_DONE and fresh else 0
        total += count if status_ok and urgency_ok and open_ok else 0
    return {
        "by_status": by_status,
        "by_urgency": by_urgency,
        "by_overview": by_overview,
        "by_situation": by_situation,
        "by_work_state": by_work_state,
        "done_today": done_today,
        "total": total,
        **({} if group is None else {"groups": query.groups(group, grouped)}),
    }


MODEL_SWITCHED = "session.model_switched"
"""The audit action of a model switch of a session (ADR-081 section 5)."""
SWITCH_FIELDS = ("from_access", "to_access", "from_model", "to_model", "cause", "until")
"""The detail of a model switch (`agent_hub.audit.detail_schemas`) that `model_switch` serves."""
MODEL_SWITCH_SQL = (
    "SELECT at, session_id, detail FROM hub.audit"
    f" WHERE task_id = %s AND action = '{MODEL_SWITCHED}' ORDER BY seq DESC LIMIT 1"
)
"""The task's newest model switch through the partial index `audit_task_rare` (migration
`20261219184500_audit_task_rare`): the action is a literal, so a generic plan of the prepared statement matches the
index's predicate as well; with a parameter it walked `audit_task` and filtered every audit row of the task."""


def model_switch(connection: Connection, task: UUID) -> dict[str, Any] | None:
    """The task's newest model switch (`session.model_switched`, ADR-081 section 5) with its time and session, null
    without one; its detail is the one the audit row's schema checked when it was written."""
    found = connection.execute(MODEL_SWITCH_SQL, (task,)).fetchone()
    if found is None:
        return None
    at, session, detail = found
    return {"at": rows.as_json(at), "session_id": rows.as_json(session), **{key: detail[key] for key in SWITCH_FIELDS}}


def urgency_hold(connection: Connection, task: UUID, now: datetime) -> dict[str, Any] | None:
    """`urgency_hold` of `GET /v1/tasks/{task}` (ADR-1148 section 7 point 2): the open hold of a live session of the
    task with the stored figure of its organization (`agent_hub.urgency.store.task_hold`, read from the database at
    the request, the figure at most about a minute old), null without one. The route asks only while the switch
    `urgency_quota_pause` is on."""
    from agent_hub.urgency import store as urgency  # noqa: PLC0415 - the urgency area derives tasks through this area

    return urgency.task_hold(connection, task, now)


STOP_SQL = f"SELECT {retry_until_sql('%(now)s')}, {main_stop_sql('%(task)s')} FROM hub.session WHERE task_id = %(task)s"
"""The statement of `retry_at` and `main_stop`: one aggregate over the sessions of the task (`session_task`), however
many it has, and beside it one lookup of the task's main session (the same index, from the newest) with the newest
deciding entry of that one session's transitions (`session_transition_pkey`, from the newest). Always one row."""


def stop_facts(connection: Connection, task: UUID, now: datetime) -> dict[str, str | None]:
    """`retry_at` and `main_stop` of `GET /v1/tasks/{task}` (ADR-4581 section 2, contracts/changes/TASK-WORKS.md), in
    one statement for the task, never one per session.

    `retry_at`: the time the platform continues by itself the turn of a live session of the task that a model error
    ended, the earliest that has not passed at `now`; null without one. It is the time the attention record
    `blocked/model_retry` names (`agent_hub.sessions.derive.retry_until_sql`), served whatever record wins: under a
    quota wait or a blocking operation, which come first in the rules of the record, the continuation is still due,
    and a client reads here that the task goes on by itself.

    `main_stop`: the class of the refusal when the last turn of the task's main session was refused by the model
    provider, null otherwise (`agent_hub.sessions.derive.main_stop_sql`). It is read over the session's whole history
    and whatever reason the session row names, so a client does not depend on the row - which names the reason of a
    pause or a wake while that lasts - nor on the newest transitions the answer serves. It says how a turn ended, a
    rest after an ended turn; it names no work and no wait, and nothing of the task's state is derived from it."""
    found = connection.execute(STOP_SQL, {"now": now, "task": task}).fetchone()
    retry, stop = (None, None) if found is None else found
    return {"retry_at": rows.as_json(retry), "main_stop": stop}


def get_task(connection: Connection, task: UUID, now: datetime) -> dict[str, Any]:
    """A task with its sessions and transitions (module docstring); the caller checked `task:read`. The usage and the
    transitions of all its sessions are one statement each, so their number does not grow with the sessions (ADR-1191:
    a task with 100 sessions took 200 statements for them). `now`: the hub's time, at which a continuation of the
    runner is still due (`stop_facts`)."""
    sessions = rows.task_sessions(connection, task, SESSIONS_MAX)
    ids = [UUID(session["session_id"]) for session in sessions]
    usage = rows.usage_jsons(connection, ids) if ids else {}
    transitions = rows.session_transitions_of(connection, ids, TASK_TRANSITIONS) if ids else {}
    row = rows.task_json(connection, task) or {}
    return {
        "task": row,
        "sessions": [
            {"session": session, "usage": usage.get(session_id), "transitions": transitions[session_id]}
            for session_id, session in zip(ids, sessions, strict=True)
        ],
        "transitions": rows.task_transitions(connection, task, TASK_TRANSITIONS),
        "attention": attention_row_json(connection, task),
        "model_switch": model_switch(connection, task),
        **stop_facts(connection, task, now),
        "usage": usage_totals(connection, task),
        "contents_expired_before": rows.as_json(expired.expired_before(connection, row["created_at"])),
    }


def get_session(
    connection: Connection,
    session_id: UUID,
    now: datetime,
    window: int,
    *,
    reader: UUID,
    platform: PlatformState | None,
    admin_on: bool = False,
) -> dict[str, Any]:
    """A session with transitions, usage, VM, children and a control that did not arrive (module docstring); the
    caller checked `task:read` for `reader`, who sees the subscriptions of the decision by name only where the pages
    show them (`agent_hub.models.explain`); `platform`: the verified platform state; `admin_on`: the switch
    `admin_private_accesses` of the request's configuration (ADR-1907, `explain.shown`)."""
    session = rows.session_json(connection, session_id) or {}
    children = connection.execute(
        "SELECT id FROM hub.session WHERE parent_session_id = %s ORDER BY created_at, id LIMIT %s",
        (session_id, CHILDREN_MAX),
    ).fetchall()
    device = session.get("device_id")
    usage = rows.usage_json(connection, session_id)
    tokens = 0 if usage is None else sum(usage[name] for name in served.TOKENS)
    return {
        "session": session,
        "transitions": rows.session_transitions(connection, session_id, SESSION_TRANSITIONS),
        "usage": usage,
        "vm": rows.vm_json(connection, session["vm_id"]),
        "children": [str(row[0]) for row in children],
        "contents_expired_before": rows.as_json(expired.expired_before(connection, session["created_at"])),
        "undelivered_control": controls.undelivered(connection, session, now, window),
        "device_online": None if device is None else presence.is_online(connection, device, now, window),
        "subscriptions": {
            **served.served_one(
                connection, session_id, (session.get("model_access"), tokens, session.get("ended_at") is not None)
            ),
            # why it runs on its access: the hub's newest decision (ADR-818 section 8)
            "decision": explain.decision(
                connection, session_id, UUID(session["org_id"]), reader, platform, admin_on=admin_on
            ),
        },
    }
