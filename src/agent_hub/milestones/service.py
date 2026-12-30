"""Milestones at the hub: reads, writes, evaluation and transitions (ADR-1049 sections 1 and 3 to 7).

Rights (section 5), checked here on top of the route's `org:member` on the organization:

- read: `org:member` for a milestone of the organization, `wg:read` of its workgroup for one of a workgroup (an
  admin reads every workgroup); a milestone the caller cannot read is `404 not_found`, like an unknown one;
- manager (create; edit target, responsible person, title and goal; cancel): `org:admin` (and, except for create, the
  responsible person) for a milestone of the organization, `wg:write` for one of a workgroup;
- contributor (link and unlink pull requests and tasks; add, tick and remove items): `org:member`, or `wg:write`.

The responsible person is an active user member of the organization, of a workgroup milestone one with `wg:write`
there (`400 request_invalid` at `/responsible_id`). A reached or cancelled milestone takes no change of its target,
responsible person, scope or items (`409 conflict`, `detail.reason` `milestone_ended`); its sealed title and goal may
still be corrected. The bounds (`413 quota_exceeded`, `detail.quota {scope, limit, used}`): `PRS_MAX` live pull
requests, `TASKS_MAX` live tasks, `ITEMS_MAX` live items per milestone, `OPEN_MAX` milestones neither reached nor
cancelled per organization.

Lock order of every write (the order of an operation's registration, `agent_hub.operations.register`): the sealed
event of the request (`agent_hub.events.store.append_events`: org rows, the global audit lock, then scope heads), the
audit lock for a write without an event, then the row of the milestone (`FOR UPDATE`), under which the rights and the
state are checked again. The job takes the audit lock and the row the same way. So two evaluations of one milestone
record at most one transition.
A row of `hub.milestone_pr` is locked before the audit lock (`unlink_pr`) or without waiting (the triggers of
`hub.pr_link` and `hub.pr_link_watch`, whose writers take the audit lock afterwards, and the job's repair): never waited
for under the audit lock.

Every write evaluates the milestone in its transaction (`record`, cause `write`); a transition is recorded when the
computed state differs from the newest `hub.milestone_transition` row (a change of reasons alone is none), sets
`reached_at` with a transition to `reached` and writes one notification for `at_risk`, `overdue` and `reached` to the
responsible person while they are an active member of the organization (and read the workgroup of a workgroup
milestone): kind `milestone.<state>`, `ref` `<milestone>:<seq>`, its ID in the transition's `notified`.

What a reader cannot read is counted, never shown (section 5): the state and the figures count every live row; the
pull requests and tasks of a workgroup the reader cannot read are answered as `hidden {prs, tasks}` only.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from time import sleep as pause
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AUDIT_LOCK, AuditRow, DetailValue, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.contexts.store import tag_link, tag_links
from agent_hub.crypto.encoding import MAX_SAFE_INTEGER, b64u_decode, b64u_encode, canonical, format_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.events.read import stored_json
from agent_hub.events.store import append_events
from agent_hub.milestones import state as rule
from agent_hub.notifications.rules import Notification, milestone_rule, new_id, publish_rows
from agent_hub.orgs import rights
from agent_hub.tasks.days import zone_of

Connection = psycopg.Connection[Any]
PRS_MAX = 100
TASKS_MAX = 100
ITEMS_MAX = 50
OPEN_MAX = 500
PAGE_DEFAULT = 20
PAGE_MAX = 50
OPEN, ENDED = "open", "ended"
STATUSES = (rule.OPEN, rule.AT_RISK, rule.OVERDUE)
"""The states now of a milestone that is neither reached nor cancelled: the filter `status` of the open list."""
PROFILE_KIND = "milestone.profile"
ITEM_KIND = "milestone.item"
WRITE, JOB = "write", "job"
NOTIFIED = frozenset({rule.AT_RISK, rule.OVERDUE, rule.REACHED})
"""The states whose transition notifies the responsible person (section 4)."""
ENDED_REASON = {"reason": "milestone_ended"}
_COLUMNS = (
    "id, org_id, wg_id, responsible_id, target_day, target_time, target_zone, due_at, reached_at, cancelled_at,"
    " cancelled_by, created_at, created_by, updated_at, updated_by"
)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
DAY_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
"""The form of a target day (`contracts/common.json#/$defs/milestone_day` checks the ranges of month and day too)."""
TIME_RE = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")
"""The form of a target time, `HH:MM` (`contracts/common.json#/$defs/milestone_time`)."""


@dataclass(frozen=True)
class Row:
    """A `hub.milestone` row (`_COLUMNS`)."""

    id: UUID
    org_id: UUID
    wg_id: UUID | None
    responsible_id: UUID
    target_day: date
    target_time: time | None
    target_zone: str
    due_at: datetime
    reached_at: datetime | None
    cancelled_at: datetime | None
    cancelled_by: UUID | None
    created_at: datetime
    created_by: UUID
    updated_at: datetime
    updated_by: UUID

    @property
    def ended(self) -> bool:
        return self.reached_at is not None or self.cancelled_at is not None

    @property
    def scope(self) -> tuple[str, UUID]:
        """The scope of its sealed events: the workgroup, else the organization."""
        return ("org", self.org_id) if self.wg_id is None else ("wg", self.wg_id)


@dataclass(frozen=True)
class Target:
    """A target as a request names it, checked: the day, the optional time and the zone, and the due time."""

    day: date
    time: time | None
    zone: str
    due_at: datetime


@dataclass(frozen=True)
class Actor:
    """Who writes: a person (`user`), or a session acting for the task owner (`session`, its kind and the person it
    acted for)."""

    user: UUID
    session: UUID | None = None
    kind: str = "user"
    on_behalf_of: UUID | None = None

    def audit_actor(self) -> tuple[str, UUID]:
        return (self.kind, self.user if self.session is None else self.session)


@dataclass
class Outcome:
    """The answer of a write and the notification rows to publish after its commit."""

    body: dict[str, Any]
    notices: list[Notification] = field(default_factory=list)


PrRow = tuple[rule.Pr, tuple[Any, ...]]
"""A live pull request with its state and its columns (`_PRS`)."""
ItemRow = tuple[rule.Item, tuple[Any, ...]]
"""A live checklist item with its columns (`_ITEMS`)."""


@dataclass(frozen=True)
class Inputs:
    """What the state of one milestone is computed from, read in one transaction."""

    prs: list[PrRow]
    items: list[ItemRow]
    tasks: list[tuple[Any, ...]]


# --- small helpers -----------------------------------------------------------------------------------------------


def _ended() -> HubError:
    return HubError("conflict", detail=ENDED_REASON)


def _invalid(pointer: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [pointer]})


def _text(value: UUID | None) -> str | None:
    return None if value is None else str(value)


def _time(value: datetime | None) -> str | None:
    return None if value is None else format_time(value)


def check_target(day: str, at: str | None, zone: str) -> Target:
    """A target of a request (`/target/day`, `/target/time`, `/target/zone`): a day of the form `YYYY-MM-DD` between
    1900 and 2999, an optional local time `HH:MM`, and a zone (`UTC` or a region's, ADR-906 section 6). Only these
    forms of the contract: the other forms ISO 8601 and `fromisoformat` know (`2026-W50-1`, `20261212`, `T1200`,
    `12:00:00`) are refused before parsing."""
    if DAY_RE.fullmatch(day) is None:
        raise _invalid("/target/day")
    try:
        found_day = date.fromisoformat(day)
    except ValueError:  # a day that does not exist, e.g. 2026-02-30
        raise _invalid("/target/day") from None
    if not date(1900, 1, 1) <= found_day <= date(2999, 12, 31):
        raise _invalid("/target/day")
    found_time = None
    if at is not None:
        if TIME_RE.fullmatch(at) is None:
            raise _invalid("/target/time")
        found_time = time.fromisoformat(at)
    tz = zone_of(zone, "/target/zone")
    return Target(found_day, found_time, zone, rule.due_at(found_day, found_time, tz))


def _row(connection: Connection, milestone_id: UUID, *, lock: bool = False) -> Row | None:
    found = connection.execute(
        f"SELECT {_COLUMNS} FROM hub.milestone WHERE id = %s" + (" FOR UPDATE" if lock else ""), (milestone_id,)
    ).fetchone()
    return None if found is None else Row(*found)


# --- rights --------------------------------------------------------------------------------------------------------


def can_read(connection: Connection, user: UUID, row: Row) -> bool:
    """Read right (module docstring)."""
    if row.wg_id is None:
        return rights.can(connection, user, rights.ORG_MEMBER, org_id=row.org_id)
    return rights.can(connection, user, rights.WG_READ, wg_id=row.wg_id)


def is_manager(connection: Connection, user: UUID, row: Row) -> bool:
    """Manager right (module docstring): edit and cancel."""
    if row.wg_id is None:
        member = rights.can(connection, user, rights.ORG_MEMBER, org_id=row.org_id)
        return rights.can(connection, user, rights.ORG_ADMIN, org_id=row.org_id) or (
            member and user == row.responsible_id
        )
    return rights.can(connection, user, rights.WG_WRITE, wg_id=row.wg_id)


def is_contributor(connection: Connection, user: UUID, row: Row) -> bool:
    """Contributor right (module docstring): links and items."""
    if row.wg_id is None:
        return rights.can(connection, user, rights.ORG_MEMBER, org_id=row.org_id)
    return rights.can(connection, user, rights.WG_WRITE, wg_id=row.wg_id)


def may_create(connection: Connection, user: UUID, org_id: UUID, wg_id: UUID | None) -> bool:
    """Create right (module docstring)."""
    if wg_id is None:
        return rights.can(connection, user, rights.ORG_ADMIN, org_id=org_id)
    return rights.can(connection, user, rights.WG_WRITE, wg_id=wg_id)


def readable(connection: Connection, user: UUID, org_id: UUID, milestone_id: UUID) -> Row:
    """The milestone of the organization if the user reads it (`404 not_found` otherwise, also for an unknown one)."""
    row = _row(connection, milestone_id)
    if row is None or row.org_id != org_id or not can_read(connection, user, row):
        raise HubError("not_found")
    return row


def _check_responsible(connection: Connection, org_id: UUID, wg_id: UUID | None, person: UUID) -> None:
    """The responsible person is an active user member of the organization, of a workgroup milestone one with
    `wg:write` there (`400 request_invalid` at `/responsible_id` otherwise). `org:member` holds for users only: the
    membership of a device has the role `device` (`hub.org_member`, `agent_hub.orgs.rights.org_role`)."""
    member = rights.can(connection, person, rights.ORG_MEMBER, org_id=org_id)
    if not member or (wg_id is not None and not rights.can(connection, person, rights.WG_WRITE, wg_id=wg_id)):
        raise _invalid("/responsible_id")


_CANDIDATES = (
    "SELECT w.id FROM hub.wg w WHERE w.org_id = %(org)s AND (EXISTS (SELECT 1 FROM hub.wg_access a"
    " WHERE a.wg_id = w.id AND a.user_id = %(user)s AND a.revoked_seq IS NULL)"
    " OR EXISTS (SELECT 1 FROM hub.support_release r JOIN hub.support_person p ON p.user_id = %(user)s AND p.active"
    " WHERE r.wg_id = w.id))"
)
"""The workgroups of an organization the user may read: by an access of the user or, for an active support person, by a
release; the right itself is asked of `agent_hub.orgs.rights`."""


def _readable_wgs(connection: Connection, user: UUID, org_id: UUID) -> set[UUID]:
    """The workgroups of the organization the user reads, in two statements for those the user's own access opens."""
    rows = connection.execute(_CANDIDATES, {"org": org_id, "user": user}).fetchall()
    return set(rights.readable_wgs(connection, user, [wg for (wg,) in rows]))


# --- evaluation ----------------------------------------------------------------------------------------------------

_PRS = (
    "SELECT m.id, m.milestone_id, m.wg_id, m.epoch, m.tag, m.task_id, m.added_at, m.added_by, m.session_id,"
    " l.wg_id IS NOT NULL, l.outcome, w.state"
    " FROM hub.milestone_pr m"
    " LEFT JOIN hub.pr_link l ON l.wg_id = m.wg_id AND l.epoch = m.epoch AND l.tag = m.tag"
    " LEFT JOIN hub.pr_link_watch w ON w.wg_id = m.wg_id AND w.epoch = m.epoch AND w.tag = m.tag"
    " WHERE m.milestone_id = ANY(%s) AND m.ended_at IS NULL"
)
_ITEMS = (
    "SELECT id, milestone_id, position, done_at, done_by, created_at, created_by FROM hub.milestone_item"
    " WHERE milestone_id = ANY(%s) AND ended_at IS NULL"
)
_TASKS = (
    "SELECT m.id, m.milestone_id, m.task_id, m.added_at, m.added_by, m.session_id, t.wg_id"
    " FROM hub.milestone_task m JOIN hub.task t ON t.id = m.task_id"
    " WHERE m.milestone_id = ANY(%s) AND m.ended_at IS NULL"
)


def _live_prs(connection: Connection, ids: list[UUID]) -> list[PrRow]:
    """The live pull requests of the milestones with their state."""
    rows = connection.execute(_PRS, (ids,)).fetchall()
    return [(rule.Pr(str(pr[0]), rule.pr_state(exists=pr[9], outcome=pr[10], watch=pr[11]), pr[6]), pr) for pr in rows]


def _live_items(connection: Connection, ids: list[UUID]) -> list[ItemRow]:
    """The live checklist items of the milestones."""
    rows = connection.execute(_ITEMS, (ids,)).fetchall()
    return [(rule.Item(str(item[0]), item[2], item[3] is not None), item) for item in rows]


def inputs(connection: Connection, ids: Sequence[UUID]) -> dict[UUID, Inputs]:
    """The live pull requests, items and tasks of the milestones `ids`, three queries for all of them."""
    found = {milestone: Inputs([], [], []) for milestone in ids}
    listed = list(ids)
    for pr in _live_prs(connection, listed):
        found[pr[1][1]].prs.append(pr)
    for item in _live_items(connection, listed):
        found[item[1][1]].items.append(item)
    for task in connection.execute(_TASKS, (listed,)).fetchall():
        found[task[1]].tasks.append(task)
    return found


def evaluate(row: Row, given: Inputs, now: datetime) -> rule.State:
    """The state of a milestone from its inputs (`agent_hub.milestones.state.evaluate`)."""
    milestone = rule.Milestone(row.due_at, row.reached_at, row.cancelled_at)
    prs = [pr for pr, _ in given.prs]
    items = [item for item, _ in given.items]
    return rule.evaluate(milestone, prs, items, now, tasks=len(given.tasks))


_PR_COUNTS = (
    "SELECT milestone_id, state, count(*) FROM hub.milestone_pr WHERE milestone_id = ANY(%s) AND ended_at IS NULL"
    " GROUP BY milestone_id, state"
)
_LINK_COUNTS = (
    "SELECT milestone_id, state, count(*), array_agg(id) FILTER (WHERE kept <> state) FROM ("
    "SELECT m.id, m.milestone_id, m.state AS kept, CASE WHEN l.found IS NULL THEN 'missing'"
    " WHEN 'merged' IN (l.outcome, w.state) THEN 'merged' WHEN 'closed' IN (l.outcome, w.state) THEN 'closed'"
    " ELSE 'open' END AS state FROM hub.milestone_pr m"
    " LEFT JOIN LATERAL (SELECT true AS found, l.outcome FROM hub.pr_link l"
    " WHERE l.wg_id = m.wg_id AND l.epoch = m.epoch AND l.tag = m.tag LIMIT 1) l ON true"
    " LEFT JOIN LATERAL (SELECT w.state FROM hub.pr_link_watch w"
    " WHERE w.wg_id = m.wg_id AND w.epoch = m.epoch AND w.tag = m.tag LIMIT 1) w ON true"
    " WHERE m.milestone_id = ANY(%s) AND m.ended_at IS NULL) AS linked GROUP BY milestone_id, state"
)
"""`_PR_COUNTS` from the link rows, by the rule of `hub.milestone_pr_state`, and the rows whose kept state differs: one
lookup of each primary key per pull request (`LIMIT 1`), whatever the planner expects."""
WHOLE_LINK = UUID(int=0)
"""The `milestone_id` of a mark for every row of a link (migration `20261227075200_milestone_link_bound`): a write of
the link corrects at most 100 of them."""
_ENDED_COUNTS = (
    "SELECT milestone_id, state, count(*) FROM ("
    "SELECT m.milestone_id, CASE WHEN c.link_id IS NULL AND a.tag IS NULL THEN m.state ELSE COALESCE(("
    "SELECT CASE WHEN l.outcome = 'merged' THEN 'merged' ELSE COALESCE((SELECT w.state FROM hub.pr_link_watch w"
    " WHERE w.wg_id = m.wg_id AND w.epoch = m.epoch AND w.tag = m.tag AND w.state IN ('merged', 'closed')),"
    " l.outcome, 'open') END FROM hub.pr_link l"
    " WHERE l.wg_id = m.wg_id AND l.epoch = m.epoch AND l.tag = m.tag), 'missing') END AS state"
    " FROM hub.milestone_pr m LEFT JOIN (SELECT DISTINCT link_id FROM hub.milestone_pr_check"
    " WHERE milestone_id = ANY(%(ids)s)) AS c ON c.link_id = m.id"
    " LEFT JOIN (SELECT DISTINCT p.wg_id, p.epoch, p.tag FROM hub.milestone_pr_check k"
    " JOIN hub.milestone_pr p ON p.id = k.link_id WHERE k.milestone_id = %(whole)s) AS a"
    " ON a.wg_id = m.wg_id AND a.epoch = m.epoch AND a.tag = m.tag"
    " WHERE m.milestone_id = ANY(%(ids)s) AND m.ended_at IS NULL) AS linked GROUP BY milestone_id, state"
)
"""`_PR_COUNTS` with the state of a marked row, or of one whose link is marked as a whole (`WHOLE_LINK`), read from its
link rows, by the rule of `hub.milestone_pr_state`: at most one lookup of each primary key per marked row. One
statement, so one snapshot: a mark it does not see was removed in the transaction that corrected the kept state, or
later."""
_PLAIN = "SET LOCAL jit = off; SET LOCAL max_parallel_workers_per_gather = 0"
"""Run before `_ENDED_COUNTS`, in the read's transaction (`SET LOCAL` ends with it): with a page of marked rows the
planner's estimate passes `jit_above_cost` and asks for a parallel worker. On one core the first six ended lists of a
connection, planned anew each time, took 75 ms in the median with both and 39 ms without, as every later one (ADR-1191;
as `agent_hub.pulls.read.NO_JIT` found for its reads)."""
_ITEM_COUNTS = (
    "SELECT milestone_id, count(*), count(done_at) FROM hub.milestone_item WHERE milestone_id = ANY(%s)"
    " AND ended_at IS NULL GROUP BY milestone_id"
)
_TASK_COUNTS = (
    "SELECT milestone_id, count(*) FROM hub.milestone_task WHERE milestone_id = ANY(%s) AND ended_at IS NULL"
    " GROUP BY milestone_id"
)


PrCounts = dict[UUID, dict[str, int]]
"""Per milestone the number of its live pull requests by state (`rule.PR_STATES`; a state without one is absent)."""


def kept_counts(connection: Connection, ids: list[UUID]) -> PrCounts:
    """The pull requests of the milestones counted by the state the database keeps in `hub.milestone_pr.state`
    (migration `20261226105659_milestone_pr_state`), never read row by row with their links, so 500 milestones of 100
    pull requests stay within the maximum (ADR-1191)."""
    prs: PrCounts = {milestone: {} for milestone in ids}
    for milestone, state, count in connection.execute(_PR_COUNTS, (ids,)).fetchall():
        prs[milestone][state] = count
    return prs


def link_counts(connection: Connection, ids: list[UUID]) -> tuple[PrCounts, list[UUID]]:
    """The pull requests of the milestones counted from their link rows, and the rows whose kept state differs."""
    prs: PrCounts = {milestone: {} for milestone in ids}
    differing: list[UUID] = []
    for milestone, state, count, wrong in connection.execute(_LINK_COUNTS, (ids,)).fetchall():
        prs[milestone][state] = count
        differing += wrong or []
    return prs, differing


def ended_counts(connection: Connection, ids: list[UUID]) -> PrCounts:
    """The pull requests of ended milestones: by the kept state, and from its link rows for one with a mark in
    `hub.milestone_pr_check`, whose kept state can be wrong (the migration's head)."""
    prs: PrCounts = {milestone: {} for milestone in ids}
    connection.execute(_PLAIN)
    given = {"ids": ids, "whole": WHOLE_LINK}
    for milestone, state, count in connection.execute(_ENDED_COUNTS, given).fetchall():
        prs[milestone][state] = count
    return prs


def counted(connection: Connection, rows: Sequence[Row], now: datetime, prs: PrCounts) -> dict[UUID, rule.State]:
    """The state now, the reasons and the figures of each milestone of `rows` without their `missing` lists and without
    the number of tasks (`with_tasks`), by the same rule as `evaluate`, from counted pull requests and items."""
    items = {row[0]: (row[1], row[2]) for row in connection.execute(_ITEM_COUNTS, ([row.id for row in rows],))}
    found: dict[UUID, rule.State] = {}
    for row in rows:
        figures = rule.figures(prs[row.id], *items.get(row.id, (0, 0)), 0)
        state, reasons = rule.decide(rule.Milestone(row.due_at, row.reached_at, row.cancelled_at), figures, now)
        found[row.id] = rule.State(state, reasons, figures, {})
    return found


def with_tasks(connection: Connection, states: dict[UUID, rule.State]) -> dict[UUID, rule.State]:
    """The states of `counted` with the number of live tasks of each milestone in its figures."""
    tasks = dict(connection.execute(_TASK_COUNTS, (list(states),)).fetchall())
    return {
        milestone: replace(found, figures={**found.figures, "tasks": {"total": tasks.get(milestone, 0)}})
        for milestone, found in states.items()
    }


def last_state(connection: Connection, milestone_id: UUID) -> tuple[int, str] | None:
    """`(seq, state)` of the newest recorded transition, None before the first."""
    found = connection.execute(
        "SELECT seq, state FROM hub.milestone_transition WHERE milestone_id = %s ORDER BY seq DESC LIMIT 1",
        (milestone_id,),
    ).fetchone()
    return None if found is None else (found[0], found[1])


def _recipient(connection: Connection, row: Row) -> UUID | None:
    """The responsible person while they are an active member of the organization and, for a workgroup milestone,
    read its workgroup (section 4); None otherwise."""
    person = row.responsible_id
    if not rights.can(connection, person, rights.ORG_MEMBER, org_id=row.org_id):
        return None
    if row.wg_id is not None and not rights.can(connection, person, rights.WG_READ, wg_id=row.wg_id):
        return None
    return person


def record(connection: Connection, row: Row, now: datetime, cause: str) -> tuple[rule.State, list[Notification] | None]:
    """Evaluate the milestone (its row locked by the caller) and record a transition when its state changed (module
    docstring); the state and the notification rows written (None: no transition)."""
    found = evaluate(row, inputs(connection, [row.id])[row.id], now)
    last = last_state(connection, row.id)
    if last is not None and last[1] == found.state:
        return found, None
    seq = 1 if last is None else last[0] + 1
    if found.state == rule.REACHED and row.reached_at is None:
        connection.execute(
            "UPDATE hub.milestone SET reached_at = %s, updated_at = %s WHERE id = %s", (now, now, row.id)
        )
    notices: list[Notification] = []
    recipient = _recipient(connection, row) if found.state in NOTIFIED else None
    if recipient is not None:
        notices = milestone_rule(
            connection,
            recipient,
            f"milestone.{found.state}",
            now,
            org_id=row.org_id,
            wg_id=row.wg_id,
            ref=f"{row.id}:{seq}",
        )
    notified = notices[0].id if notices else None
    connection.execute(
        "INSERT INTO hub.milestone_transition (milestone_id, seq, state, reasons, at, cause, notified)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (row.id, seq, found.state, list(found.reasons), now, cause, notified),
    )
    detail: dict[str, DetailValue] = {
        "seq": seq,
        "from": None if last is None else last[1],
        "to": found.state,
        "reasons": ",".join(found.reasons),
        "cause": cause,
        "notified": _text(notified),
    }
    _audit(connection, row, "milestone.state", now, actor=None, detail=detail)
    return found, notices


def _audit(
    connection: Connection,
    row: Row,
    action: str,
    now: datetime,
    *,
    actor: Actor | None,
    detail: dict[str, DetailValue],
    task_id: UUID | None = None,
) -> None:
    """One audit row of a milestone (section 6): target the milestone, its organization and workgroup; `actor` None is
    the hub."""
    kind, actor_id = ("hub", None) if actor is None else actor.audit_actor()
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind=kind,
            actor_id=actor_id,
            action=action,
            result="ok",
            org_id=row.org_id,
            wg_id=row.wg_id,
            task_id=task_id,
            session_id=None if actor is None else actor.session,
            target_kind="milestone",
            target_id=str(row.id),
            detail=detail,
            on_behalf_of=None if actor is None else actor.on_behalf_of,
        ),
    )


# --- the API form --------------------------------------------------------------------------------------------------


def milestone_json(row: Row, found: rule.State) -> dict[str, Any]:
    """The `milestone` object of the API (`contracts/api/objects.json#/$defs/milestone`)."""
    return {
        "id": str(row.id),
        "org_id": str(row.org_id),
        "wg_id": _text(row.wg_id),
        "responsible_id": str(row.responsible_id),
        "target": {
            "day": row.target_day.isoformat(),
            "time": None if row.target_time is None else row.target_time.strftime("%H:%M"),
            "zone": row.target_zone,
        },
        "due_at": format_time(row.due_at),
        "state": found.state,
        "reasons": list(found.reasons),
        "figures": found.figures,
        "reached_at": _time(row.reached_at),
        "cancelled_at": _time(row.cancelled_at),
        "cancelled_by": _text(row.cancelled_by),
        "created_at": format_time(row.created_at),
        "created_by": str(row.created_by),
        "updated_at": format_time(row.updated_at),
    }


def pr_json(pr: rule.Pr, values: tuple[Any, ...], link: dict[str, Any] | None) -> dict[str, Any]:
    """The `milestone_pr` object: the milestone's row and the link row as `GET .../pr-links/{epoch}/{tag}` answers it
    (null when `missing`)."""
    return {
        "id": str(values[0]),
        "wg_id": str(values[2]),
        "epoch": values[3],
        "tag": values[4],
        "task_id": str(values[5]),
        "state": pr.state,
        "added_at": format_time(values[6]),
        "added_by": str(values[7]),
        "session_id": _text(values[8]),
        "link": link,
    }


def prs_json(connection: Connection, prs: Sequence[PrRow]) -> list[dict[str, Any]]:
    """The `milestone_pr` object of every row, their link rows read in one statement."""
    links = tag_links(connection, [values[2:5] for pr, values in prs if pr.state != rule.MISSING])
    return [pr_json(pr, values, links.get(values[2:5])) for pr, values in prs]


def task_json(values: tuple[Any, ...]) -> dict[str, Any]:
    """The `milestone_task` object."""
    return {
        "id": str(values[0]),
        "task_id": str(values[2]),
        "added_at": format_time(values[3]),
        "added_by": str(values[4]),
        "session_id": _text(values[5]),
    }


def item_json(values: tuple[Any, ...]) -> dict[str, Any]:
    """The `milestone_item` object (`_ITEMS` columns)."""
    return {
        "id": str(values[0]),
        "position": values[2],
        "done": values[3] is not None,
        "done_at": _time(values[3]),
        "done_by": _text(values[4]),
        "created_at": format_time(values[5]),
        "created_by": str(values[6]),
    }


_NEWEST = (
    "SELECT DISTINCT ON (ref) ref, scope_seq, received_at, header_text, ct, sig FROM hub.event"
    " WHERE kind = %s AND ref = ANY(%s) AND scope_id = %s ORDER BY ref, scope_seq DESC"
)


def newest_events(connection: Connection, kind: str, scope_id: UUID, refs: Iterable[str]) -> dict[str, Any]:
    """Per `ref` the newest stored event of `kind` in the scope, exactly as stored (`stored_json`); a ref without one
    is absent. The hub never opens them."""
    listed = sorted(set(refs))
    if not listed:
        return {}
    rows = connection.execute(_NEWEST, (kind, listed, scope_id)).fetchall()
    return {row[0]: stored_json(row[1:6]) for row in rows}


def profiles(connection: Connection, rows: Sequence[Row]) -> dict[str, Any]:
    """`profiles`: per milestone its newest `milestone.profile` event (null without one)."""
    found: dict[str, Any] = {str(row.id): None for row in rows}
    by_scope: dict[UUID, list[str]] = {}
    for row in rows:
        by_scope.setdefault(row.scope[1], []).append(str(row.id))
    for scope_id, refs in by_scope.items():
        found.update(newest_events(connection, PROFILE_KIND, scope_id, refs))
    return found


# --- reads ---------------------------------------------------------------------------------------------------------


CURSOR_MAX = 256
"""The longest cursor text that is decoded, more than twice the longest one the hub makes (a time in microseconds or a
position, a group and an ID): a deeply nested or huge text never reaches the JSON parser."""


def _cursor_data(text: str) -> Any:
    """The JSON value of a cursor's text, its length bounded first (`CURSOR_MAX`)."""
    if len(text) > CURSOR_MAX:
        raise _invalid("/cursor")
    return json.loads(b64u_decode(text))


def _cursor(at: datetime, milestone_id: UUID) -> str:
    """The cursor of a time and an ID. A target after the year 2255 is more microseconds than canonical JSON has
    integers for: its cursor holds them as text."""
    micros = (at - _EPOCH) // timedelta(microseconds=1)
    held = micros if micros <= MAX_SAFE_INTEGER else str(micros)
    return b64u_encode(canonical({"at": held, "id": str(milestone_id)}))


def decode_cursor(text: str) -> tuple[datetime, UUID]:
    """`(time, id)` of a cursor `_cursor` made; anything else is `400 request_invalid` at `/cursor`."""
    try:
        data = _cursor_data(text)
        at, milestone = _EPOCH + timedelta(microseconds=int(data["at"])), UUID(data["id"])
        if _cursor(at, milestone) == text:
            return at, milestone
    except (CryptoError, ValueError, TypeError, KeyError, OverflowError, AttributeError):
        pass
    raise _invalid("/cursor")


@dataclass(frozen=True)
class Query:
    """The filters of `GET /v1/orgs/{org}/milestones`; `status` (`STATUSES`) only with the state `open`."""

    state: str = OPEN
    status: str | None = None
    wg_id: UUID | None = None
    task_id: UUID | None = None
    limit: int = PAGE_DEFAULT
    cursor: str | None = None


def _scope_filter(
    connection: Connection, org_id: UUID, user: UUID, wgs: set[UUID], query: Query
) -> tuple[str, list[object]]:
    """The SQL condition of the milestones the user, who reads the workgroups `wgs`, reads within the filters (a filter
    the user cannot read is `404 not_found`)."""
    where, params = "m.org_id = %s AND (m.wg_id IS NULL OR m.wg_id = ANY(%s))", [org_id, list(wgs)]
    if query.wg_id is not None:
        if query.wg_id not in wgs:
            raise HubError("not_found")
        where, params = where + " AND m.wg_id = %s", [*params, query.wg_id]
    if query.task_id is not None:
        task = connection.execute("SELECT org_id, wg_id FROM hub.task WHERE id = %s", (query.task_id,)).fetchone()
        if task is None or task[0] != org_id or not rights.can(connection, user, rights.TASK_READ, wg_id=task[1]):
            raise HubError("not_found")
        where += (
            " AND m.id IN (SELECT t.milestone_id FROM hub.milestone_task t WHERE t.task_id = %s AND t.ended_at IS NULL"
            " UNION SELECT p.milestone_id FROM hub.milestone_pr p WHERE p.task_id = %s AND p.ended_at IS NULL)"
        )
        params += [query.task_id, query.task_id]
    return where, params


_OPEN = "m.reached_at IS NULL AND m.cancelled_at IS NULL"
_ENDED = "(m.reached_at IS NOT NULL OR m.cancelled_at IS NOT NULL)"
_M_COLUMNS = ", ".join(f"m.{name}" for name in _COLUMNS.split(", "))


def _ended_page(after: bool) -> str:
    """The page of the ended milestones (with `after`, behind a cursor): the newest ones of each workgroup of `wgs` and
    of the organization itself, each read in the order of its own index (`milestone_ended_wg`, `milestone_ended_org`),
    and of these the newest. So a reader of few workgroups never walks over the milestones of the others."""
    where = _ENDED
    if after:
        where += " AND (m.updated_at, m.id) < (%(at)s, %(id)s)"
    newest = "ORDER BY m.updated_at DESC, m.id DESC LIMIT %(limit)s"
    return (
        f"SELECT {_M_COLUMNS} FROM (SELECT m.id FROM ("
        "(SELECT m.id, m.updated_at FROM hub.milestone m WHERE m.org_id = %(org)s AND m.wg_id IS NULL"
        f" AND {where} {newest})"
        " UNION ALL SELECT f.id, f.updated_at FROM unnest(%(wgs)s::uuid[]) AS w (id) CROSS JOIN LATERAL ("
        f"SELECT m.id, m.updated_at FROM hub.milestone m WHERE m.wg_id = w.id AND {where} {newest}) AS f"
        f") AS m {newest}) AS p JOIN hub.milestone m ON m.id = p.id ORDER BY m.updated_at DESC, m.id DESC"
    )


_ENDED_FIRST, _ENDED_AFTER = _ended_page(after=False), _ended_page(after=True)


def states_of(connection: Connection, rows: Sequence[Row], now: datetime) -> dict[UUID, rule.State]:
    """The state of each milestone of `rows` at `now`."""
    found = inputs(connection, [row.id for row in rows])
    return {row.id: evaluate(row, found[row.id], now) for row in rows}


def list_milestones(connection: Connection, user: UUID, org_id: UUID, query: Query, now: datetime) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/milestones` (ADR-1049 section 7): one page of the milestones the user reads, the counts and
    the newest profile of each listed one. `counts`, all within the filters (`wg`, `task`, the workgroups the user
    reads) and independent of `state`, `status`, `limit` and `cursor`: `open`, `at_risk`, `overdue` - the milestones
    neither reached nor cancelled by their state now, each the length of the list with that `status` -, `live` (all of
    those), `ended` (reached or cancelled, every one) and `all`; the numbers a page shows in "Show all {n}", so no
    client counts. The open ones are read once, at most `OPEN_MAX`: their states make the counts, the
    filter `status` and the page (`counted`: from counted rows, not from the pull requests themselves). The ended ones
    of a page, at most `PAGE_MAX`, are counted the same way, a marked pull request from its link rows
    (`ended_counts`). Without a filter they are read per workgroup (`_ended_page`); a workgroup or a task selects
    by an index of its own."""
    wgs = _readable_wgs(connection, user, org_id)
    where, params = _scope_filter(connection, org_id, user, wgs, query)
    after = None if query.cursor is None else decode_cursor(query.cursor)
    open_rows = [
        Row(*found)
        for found in connection.execute(
            f"SELECT {_M_COLUMNS} FROM hub.milestone m WHERE {where} AND {_OPEN} ORDER BY m.due_at, m.id", params
        )
    ]
    states = counted(connection, open_rows, now, kept_counts(connection, [row.id for row in open_rows]))
    counts = {name: sum(1 for found in states.values() if found.state == name) for name in STATUSES}
    counts["live"] = len(open_rows)
    counts["ended"] = _count(connection, f"SELECT count(*) FROM hub.milestone m WHERE {where} AND {_ENDED}", (*params,))
    counts["all"] = counts["live"] + counts["ended"]
    if query.state == OPEN:
        found_rows = [
            row
            for row in open_rows
            if (query.status is None or states[row.id].state == query.status)
            and (after is None or (row.due_at, row.id) > after)
        ]
    elif query.wg_id is None and query.task_id is None:
        at, last_id = (None, None) if after is None else after
        given = {"org": org_id, "wgs": list(wgs), "limit": query.limit + 1, "at": at, "id": last_id}
        page_query = _ENDED_FIRST if after is None else _ENDED_AFTER
        found_rows = [Row(*found) for found in connection.execute(page_query, given)]
    else:
        page_where = f"{where} AND {_ENDED}"
        if after is not None:
            page_where, params = page_where + " AND (m.updated_at, m.id) < (%s, %s)", [*params, *after]
        found_rows = [
            Row(*found)
            for found in connection.execute(
                f"SELECT {_M_COLUMNS} FROM hub.milestone m WHERE {page_where} ORDER BY m.updated_at DESC, m.id DESC"
                " LIMIT %s",
                (*params, query.limit + 1),
            )
        ]
    page = found_rows[: query.limit]
    if query.state == ENDED:
        states = counted(connection, page, now, ended_counts(connection, [row.id for row in page]))
    shown = with_tasks(connection, {row.id: states[row.id] for row in page})
    next_cursor = None
    if len(found_rows) > query.limit:
        last = page[-1]
        next_cursor = _cursor(last.due_at if query.state == OPEN else last.updated_at, last.id)
    return {
        "items": [milestone_json(row, shown[row.id]) for row in page],
        "counts": counts,
        "next_cursor": next_cursor,
        "profiles": profiles(connection, page),
    }


Place = tuple[int, int, str]
"""The place of a row in the list of its part: its group, its place in the group and its ID (no two rows share one)."""


def _pr_place(pr: PrRow) -> Place:
    """The pull requests not merged first (closed, missing, open), then the merged ones, each by the time added."""
    return rule.PR_RANK[pr[0].state], (pr[0].added_at - _EPOCH) // timedelta(microseconds=1), pr[0].id


def _task_place(task: tuple[Any, ...]) -> Place:
    """The tasks by the time added."""
    return 0, (task[3] - _EPOCH) // timedelta(microseconds=1), str(task[0])


def _item_place(item: ItemRow) -> Place:
    """The items by their position."""
    return 0, item[0].position, item[0].id


def _place_cursor(place: Place) -> str:
    return b64u_encode(canonical({"group": place[0], "at": place[1], "id": place[2]}))


def decode_place(text: str) -> Place:
    """The place of a cursor `_place_cursor` made; anything else is `400 request_invalid` at `/cursor`."""
    try:
        data = _cursor_data(text)
        place = data["group"], data["at"], data["id"]
        if [type(value) for value in place] == [int, int, str] and _place_cursor(place) == text:
            return place
    except (CryptoError, ValueError, TypeError, KeyError):
        pass
    raise _invalid("/cursor")


@dataclass(frozen=True)
class Detail:
    """A milestone with everything the reader may see of its scope."""

    row: Row
    state: rule.State
    prs: list[PrRow]
    tasks: list[tuple[Any, ...]]
    items: list[ItemRow]
    hidden: dict[str, int]


def _visible_prs(prs: Sequence[PrRow], wgs: set[UUID]) -> list[PrRow]:
    """The pull requests of the workgroups `wgs`, in list order (section 7)."""
    return sorted((pr for pr in prs if pr[1][2] in wgs), key=_pr_place)


def _visible_tasks(tasks: Sequence[tuple[Any, ...]], wgs: set[UUID]) -> list[tuple[Any, ...]]:
    """The tasks of the workgroups `wgs`, in list order."""
    return sorted((task for task in tasks if task[6] in wgs), key=_task_place)


def detail(connection: Connection, user: UUID, row: Row, now: datetime) -> Detail:
    """The milestone with its visible pull requests and tasks in list order (section 7), its items by position, and the
    numbers of what the reader cannot read."""
    given = inputs(connection, [row.id])[row.id]
    found = evaluate(row, given, now)
    wgs = _readable_wgs(connection, user, row.org_id)
    prs, tasks = _visible_prs(given.prs, wgs), _visible_tasks(given.tasks, wgs)
    hidden = {"prs": len(given.prs) - len(prs), "tasks": len(given.tasks) - len(tasks)}
    return Detail(row, found, prs, tasks, sorted(given.items, key=_item_place), hidden)


def show(
    connection: Connection, user: UUID, org_id: UUID, milestone_id: UUID, now: datetime, *, limit: int | None = None
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/milestones/{milestone}` (ADR-1049 section 7). With a `limit` each part and each list of what
    is missing holds its first `limit` rows, `totals` the number of rows of each, and `missing_items` the rows of the
    missing items it names, which the first items need not hold; the missing pull requests are the first of `prs`."""
    row = readable(connection, user, org_id, milestone_id)
    found = detail(connection, user, row, now)
    visible = {pr.id for pr, _ in found.prs}
    missing = {
        "prs": [pr for pr in found.state.missing["prs"] if pr in visible],
        "items": found.state.missing["items"],
    }
    items = found.items[:limit]
    listed = [item.id for item, _ in items]
    more: dict[str, Any] = {}
    if limit is not None:
        open_items = [item for item in found.items if not item[0].done][:limit]
        listed += [item.id for item, _ in open_items]
        more["missing_items"] = [item_json(values) for _, values in open_items]
        more["totals"] = {
            "prs": len(found.prs),
            "tasks": len(found.tasks),
            "items": len(found.items),
            "missing_prs": len(missing["prs"]),
            "missing_items": len(missing["items"]),
        }
    return {
        "milestone": milestone_json(row, found.state),
        "prs": prs_json(connection, found.prs[:limit]),
        "tasks": [task_json(values) for values in found.tasks[:limit]],
        "items": [item_json(values) for _, values in items],
        "hidden": found.hidden,
        "missing": {name: ids[:limit] for name, ids in missing.items()},
        "profiles": profiles(connection, [row]),
        "item_texts": newest_events(connection, ITEM_KIND, row.scope[1], listed),
        **more,
    }


@dataclass(frozen=True)
class PartQuery:
    """The page of one part of a milestone a request names."""

    limit: int = PAGE_DEFAULT
    cursor: str | None = None


def _part_page(
    rows: Sequence[Any], place: Callable[[Any], Place], query: PartQuery
) -> tuple[list[Any], dict[str, Any]]:
    """The rows after the cursor, at most `limit`, of a part in its list order, and the fields every part answers: the
    `total` of its rows and `next_cursor` (null at the end). A part holds at most `PRS_MAX`, `TASKS_MAX` or `ITEMS_MAX`
    live rows, so all of them are read. A pull request whose state changes while a client reads on moves in the
    order; the client keeps one entry per ID."""
    after = None if query.cursor is None else decode_place(query.cursor)
    rest = [row for row in rows if after is None or place(row) > after]
    page = rest[: query.limit]
    following = _place_cursor(place(page[-1])) if len(rest) > query.limit else None
    return page, {"total": len(rows), "next_cursor": following}


def list_prs(connection: Connection, user: UUID, org_id: UUID, milestone_id: UUID, query: PartQuery) -> dict[str, Any]:
    """`GET .../{milestone}/prs`: one page of the pull requests `show` lists, in its order."""
    row = readable(connection, user, org_id, milestone_id)
    prs = _visible_prs(_live_prs(connection, [row.id]), _readable_wgs(connection, user, org_id))
    page, fields = _part_page(prs, _pr_place, query)
    return {"prs": prs_json(connection, page), **fields}


def list_tasks(
    connection: Connection, user: UUID, org_id: UUID, milestone_id: UUID, query: PartQuery
) -> dict[str, Any]:
    """`GET .../{milestone}/tasks`: one page of the tasks `show` lists, in its order."""
    row = readable(connection, user, org_id, milestone_id)
    tasks = connection.execute(_TASKS, ([row.id],)).fetchall()
    page, fields = _part_page(_visible_tasks(tasks, _readable_wgs(connection, user, org_id)), _task_place, query)
    return {"tasks": [task_json(values) for values in page], **fields}


def list_items(
    connection: Connection, user: UUID, org_id: UUID, milestone_id: UUID, query: PartQuery
) -> dict[str, Any]:
    """`GET .../{milestone}/items`: one page of the checklist items by position, with the newest text of each."""
    row = readable(connection, user, org_id, milestone_id)
    items = sorted(_live_items(connection, [row.id]), key=_item_place)
    page, fields = _part_page(items, _item_place, query)
    texts = newest_events(connection, ITEM_KIND, row.scope[1], [item.id for item, _ in page])
    return {"items": [item_json(values) for _, values in page], "item_texts": texts, **fields}


# --- writes --------------------------------------------------------------------------------------------------------


def _check_event(event: dict[str, Any], row_scope: tuple[str, UUID], kind: str, ref: UUID, pointer: str) -> None:
    """The sealed event of a request names the kind, the scope of the milestone and the object (`400 request_invalid`
    at `pointer` otherwise); the crypto layer checks the rest when it is stored."""
    header = event.get("header")
    if not isinstance(header, dict):
        raise _invalid(pointer)
    expected = {"kind": kind, "scope": row_scope[0], "scope_id": str(row_scope[1]), "ref": str(ref)}
    if any(header.get(name) != value for name, value in expected.items()):
        raise _invalid(pointer)


def _store_event(connection: Connection, event: dict[str, Any], author: str, now: datetime, root_key: bytes) -> None:
    append_events(connection, [event], author, now=now, root_key=root_key, routed=True)  # the one route of the kinds


def _lock(connection: Connection, milestone_id: UUID) -> Row:
    """The audit lock, then the milestone's row (module docstring, lock order)."""
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    return cast(Row, _row(connection, milestone_id, lock=True))


def _touch(connection: Connection, row: Row, actor: Actor, now: datetime) -> None:
    connection.execute(
        "UPDATE hub.milestone SET updated_at = %s, updated_by = %s WHERE id = %s", (now, actor.user, row.id)
    )


def _finish(connection: Connection, milestone_id: UUID, now: datetime, body: dict[str, Any]) -> Outcome:
    """Evaluate after a write (cause `write`) and answer the milestone with the body."""
    row = cast(Row, _row(connection, milestone_id))
    found, notices = record(connection, row, now, WRITE)
    current = cast(Row, _row(connection, milestone_id))
    return Outcome({**body, "milestone": milestone_json(current, found)}, notices or [])


def _count(connection: Connection, query: str, params: tuple[object, ...]) -> int:
    return cast(tuple[int], connection.execute(query, params).fetchone())[0]


def _room(used: int, limit: int, scope: str) -> None:
    if used >= limit:
        raise HubError("quota_exceeded", detail={"quota": {"scope": scope, "limit": limit, "used": used}})


@dataclass(frozen=True)
class Creation:
    """`POST /v1/orgs/{org}/milestones`, checked by the route."""

    id: UUID
    wg_id: UUID | None
    responsible_id: UUID
    target: Target
    event: dict[str, Any]


def create(
    connection: Connection, user: UUID, author: str, org_id: UUID, given: Creation, *, now: datetime, root_key: bytes
) -> Outcome:
    """Create a milestone with its sealed profile (module docstring); a repetition with the same ID and content
    answers the stored milestone, other content under the ID is `409 id_conflict`."""
    if given.wg_id is not None and rights.wg_org(connection, given.wg_id) != org_id:
        raise _invalid("/wg_id")
    if not may_create(connection, user, org_id, given.wg_id):
        raise HubError("forbidden")
    _check_responsible(connection, org_id, given.wg_id, given.responsible_id)
    stored = _row(connection, given.id)
    if stored is not None:
        same = (stored.org_id, stored.wg_id, stored.responsible_id, stored.target_day, stored.target_time) == (
            org_id,
            given.wg_id,
            given.responsible_id,
            given.target.day,
            given.target.time,
        )
        if not same or stored.target_zone != given.target.zone:
            raise HubError("id_conflict")
        unchanged()
        found = states_of(connection, [stored], now)[stored.id]
        return Outcome({"milestone": milestone_json(stored, found)})
    scope = ("org", org_id) if given.wg_id is None else ("wg", given.wg_id)
    _check_event(given.event, scope, PROFILE_KIND, given.id, "/event")
    _store_event(connection, given.event, author, now, root_key)
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    used = _count(
        connection,
        "SELECT count(*) FROM hub.milestone WHERE org_id = %s AND reached_at IS NULL AND cancelled_at IS NULL",
        (org_id,),
    )
    _room(used, OPEN_MAX, "org")
    inserted = connection.execute(
        f"INSERT INTO hub.milestone ({_COLUMNS}) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NULL, NULL, NULL, %s, %s, %s,"
        " %s) ON CONFLICT (id) DO NOTHING RETURNING id",
        (
            given.id,
            org_id,
            given.wg_id,
            given.responsible_id,
            given.target.day,
            given.target.time,
            given.target.zone,
            given.target.due_at,
            now,
            user,
            now,
            user,
        ),
    ).fetchone()
    if inserted is None:  # a concurrent create of the same ID committed after the read above
        raise HubError("id_conflict")
    row = cast(Row, _row(connection, given.id))
    _audit(
        connection,
        row,
        "milestone.create",
        now,
        actor=Actor(user),
        detail={
            "wg_id": _text(row.wg_id),
            "responsible_id": str(row.responsible_id),
            "target_day": row.target_day.isoformat(),
            "target_time": None if row.target_time is None else row.target_time.strftime("%H:%M"),
            "target_zone": row.target_zone,
            "due_at": format_time(row.due_at),
        },
    )
    return _finish(connection, row.id, now, {})


@dataclass(frozen=True)
class Edit:
    """`PUT /v1/orgs/{org}/milestones/{milestone}`, checked by the route: at least one of the three."""

    target: Target | None = None
    responsible_id: UUID | None = None
    event: dict[str, Any] | None = None


def _changes(row: Row, given: Edit) -> dict[str, DetailValue]:
    """The flat `milestone.edit` detail: `<field>_from` and `<field>_to` of every changed field (section 6)."""
    before: dict[str, str | None] = {
        "target_day": row.target_day.isoformat(),
        "target_time": None if row.target_time is None else row.target_time.strftime("%H:%M"),
        "target_zone": row.target_zone,
        "due_at": format_time(row.due_at),
        "responsible_id": str(row.responsible_id),
    }
    after = dict(before)
    if given.target is not None:
        after["target_day"] = given.target.day.isoformat()
        after["target_time"] = None if given.target.time is None else given.target.time.strftime("%H:%M")
        after["target_zone"] = given.target.zone
        after["due_at"] = format_time(given.target.due_at)
    if given.responsible_id is not None:
        after["responsible_id"] = str(given.responsible_id)
    changed: dict[str, DetailValue] = {}
    for name, value in before.items():
        if after[name] != value:
            changed[f"{name}_from"] = value
            changed[f"{name}_to"] = after[name]
    return changed


def edit(
    connection: Connection,
    user: UUID,
    org_id: UUID,
    milestone_id: UUID,
    *,
    author: str,
    given: Edit,
    now: datetime,
    root_key: bytes,
) -> Outcome:
    """Change the target, the responsible person or the sealed profile (module docstring)."""
    row = readable(connection, user, org_id, milestone_id)
    if not is_manager(connection, user, row):
        raise HubError("forbidden")
    if row.ended and (given.target is not None or given.responsible_id is not None):
        raise _ended()
    if given.responsible_id is not None:
        _check_responsible(connection, row.org_id, row.wg_id, given.responsible_id)
    if given.event is not None:
        _check_event(given.event, row.scope, PROFILE_KIND, row.id, "/event")
        _store_event(connection, given.event, author, now, root_key)
    row = _lock(connection, milestone_id)
    if not is_manager(connection, user, row):  # checked again under the lock
        raise HubError("forbidden")
    if row.ended and (given.target is not None or given.responsible_id is not None):
        raise _ended()
    changed = _changes(row, given)
    if not changed:
        if given.event is None:
            unchanged()
        found = states_of(connection, [row], now)[row.id]
        return Outcome({"milestone": milestone_json(row, found)})
    target = given.target
    connection.execute(
        "UPDATE hub.milestone SET target_day = %s, target_time = %s, target_zone = %s, due_at = %s,"
        " responsible_id = %s, updated_at = %s, updated_by = %s WHERE id = %s",
        (
            row.target_day if target is None else target.day,
            row.target_time if target is None else target.time,
            row.target_zone if target is None else target.zone,
            row.due_at if target is None else target.due_at,
            row.responsible_id if given.responsible_id is None else given.responsible_id,
            now,
            user,
            row.id,
        ),
    )
    _audit(connection, row, "milestone.edit", now, actor=Actor(user), detail=changed)
    return _finish(connection, row.id, now, {})


def cancel(connection: Connection, user: UUID, org_id: UUID, milestone_id: UUID, *, now: datetime) -> Outcome:
    """Cancel a milestone that is neither reached nor cancelled (module docstring)."""
    row = readable(connection, user, org_id, milestone_id)
    if not is_manager(connection, user, row):
        raise HubError("forbidden")
    row = _lock(connection, milestone_id)
    if row.ended:
        raise _ended()
    before = evaluate(row, inputs(connection, [row.id])[row.id], now).state
    connection.execute(
        "UPDATE hub.milestone SET cancelled_at = %s, cancelled_by = %s, updated_at = %s, updated_by = %s WHERE id = %s",
        (now, user, now, user, row.id),
    )
    _audit(connection, row, "milestone.cancel", now, actor=Actor(user), detail={"state_before": before})
    return _finish(connection, row.id, now, {})


def _writable(connection: Connection, actor: Actor, org_id: UUID, milestone_id: UUID, pr: UUID | None = None) -> Row:
    """The milestone, locked, for a contributor's change of its scope or items (module docstring); its pull request
    `pr`, which the change ends, is locked first, before the audit lock."""
    row = readable(connection, actor.user, org_id, milestone_id)
    if not is_contributor(connection, actor.user, row):
        raise HubError("forbidden")
    if pr is not None:
        connection.execute(
            "SELECT 1 FROM hub.milestone_pr WHERE id = %s AND milestone_id = %s AND ended_at IS NULL FOR NO KEY UPDATE",
            (pr, milestone_id),
        )
    row = _lock(connection, milestone_id)
    if row.ended:
        raise _ended()
    return row


_LIVE_PR = (
    "SELECT id, milestone_id, wg_id, epoch, tag, task_id, added_at, added_by, session_id FROM hub.milestone_pr"
    " WHERE milestone_id = %s AND wg_id = %s AND epoch = %s AND tag = %s AND ended_at IS NULL"
)


def _pr_answer(connection: Connection, values: tuple[Any, ...]) -> dict[str, Any]:
    """A `milestone_pr` object of one row of `_LIVE_PR` (or an ended one: its state as of now)."""
    link = tag_link(connection, values[2], values[3], values[4])
    watch = connection.execute(
        "SELECT state FROM hub.pr_link_watch WHERE wg_id = %s AND epoch = %s AND tag = %s",
        (values[2], values[3], values[4]),
    ).fetchone()
    state = rule.pr_state(
        exists=link is not None,
        outcome=None if link is None else link["outcome"],
        watch=None if watch is None else watch[0],
    )
    found = rule.Pr(str(values[0]), state, values[6])
    return pr_json(found, values, link)


@dataclass(frozen=True)
class PrLink:
    """A link row of `hub.pr_link` (`{wg_id, epoch, tag}`)."""

    wg_id: UUID
    epoch: int
    tag: str


def link_pr(
    connection: Connection,
    actor: Actor,
    org_id: UUID,
    milestone_id: UUID,
    link: PrLink,
    *,
    now: datetime,
    own_task: UUID | None = None,
) -> Outcome:
    """Add a pull request to the milestone (module docstring): its link row exists, the actor reads its workgroup, a
    workgroup milestone takes only link rows of its workgroup; `own_task` (a session): only link rows of that task. The
    same live link again answers it with `created: false`."""
    row = _writable(connection, actor, org_id, milestone_id)
    found = connection.execute(
        "SELECT task_id FROM hub.pr_link WHERE wg_id = %s AND epoch = %s AND tag = %s",
        (link.wg_id, link.epoch, link.tag),
    ).fetchone()
    if found is None or rights.wg_org(connection, link.wg_id) != row.org_id:
        raise HubError("not_found")
    if not rights.can(connection, actor.user, rights.WG_READ, wg_id=link.wg_id):
        raise HubError("not_found")
    if row.wg_id is not None and link.wg_id != row.wg_id:
        raise _invalid("/wg_id")
    if own_task is not None and found[0] != own_task:
        raise HubError("forbidden")
    live = connection.execute(_LIVE_PR, (row.id, link.wg_id, link.epoch, link.tag)).fetchone()
    if live is not None:
        unchanged()
        current = states_of(connection, [row], now)[row.id]
        return Outcome(
            {"pr": _pr_answer(connection, live), "created": False, "milestone": milestone_json(row, current)}
        )
    used = _count(
        connection, "SELECT count(*) FROM hub.milestone_pr WHERE milestone_id = %s AND ended_at IS NULL", (row.id,)
    )
    _room(used, PRS_MAX, "object")
    link_id = new_id(now)
    connection.execute(
        "INSERT INTO hub.milestone_pr (id, milestone_id, wg_id, epoch, tag, task_id, added_at, added_by, session_id)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (link_id, row.id, link.wg_id, link.epoch, link.tag, found[0], now, actor.user, actor.session),
    )
    _touch(connection, row, actor, now)
    detail: dict[str, DetailValue] = {
        "link": str(link_id),
        "wg_id": str(link.wg_id),
        "epoch": link.epoch,
        "tag": link.tag,
        "task_id": str(found[0]),
        "session_id": _text(actor.session),
    }
    _audit(connection, row, "milestone.pr_link", now, actor=actor, detail=detail, task_id=found[0])
    stored = cast(tuple[Any, ...], connection.execute(_LIVE_PR, (row.id, link.wg_id, link.epoch, link.tag)).fetchone())
    return _finish(connection, row.id, now, {"pr": _pr_answer(connection, stored), "created": True})


def unlink_pr(
    connection: Connection, actor: Actor, org_id: UUID, milestone_id: UUID, link_id: UUID, *, now: datetime
) -> Outcome:
    """End a live pull request of the milestone (`404 not_found` for one that is not live in it)."""
    row = _writable(connection, actor, org_id, milestone_id, link_id)
    values = connection.execute(
        "SELECT id, milestone_id, wg_id, epoch, tag, task_id, added_at, added_by, session_id FROM hub.milestone_pr"
        " WHERE id = %s AND milestone_id = %s AND ended_at IS NULL",
        (link_id, row.id),
    ).fetchone()
    if values is None or not rights.can(connection, actor.user, rights.WG_READ, wg_id=values[2]):
        raise HubError("not_found")
    connection.execute(
        "UPDATE hub.milestone_pr SET ended_at = %s, ended_by = %s WHERE id = %s", (now, actor.user, link_id)
    )
    _touch(connection, row, actor, now)
    detail: dict[str, DetailValue] = {
        "link": str(link_id),
        "wg_id": str(values[2]),
        "epoch": values[3],
        "tag": values[4],
        "task_id": str(values[5]),
        "session_id": _text(values[8]),
    }
    _audit(connection, row, "milestone.pr_unlink", now, actor=actor, detail=detail, task_id=values[5])
    return _finish(connection, row.id, now, {"pr": _pr_answer(connection, values)})


_LIVE_TASK = (
    "SELECT id, milestone_id, task_id, added_at, added_by, session_id FROM hub.milestone_task"
    " WHERE milestone_id = %s AND task_id = %s AND ended_at IS NULL"
)


def link_task(
    connection: Connection,
    actor: Actor,
    org_id: UUID,
    milestone_id: UUID,
    task_id: UUID,
    *,
    now: datetime,
    own_task: UUID | None = None,
) -> Outcome:
    """Add a task to the milestone (module docstring): the actor reads it (`task:read`), a workgroup milestone takes
    only tasks of its workgroup; `own_task` (a session): only that task. The same live link answers `created: false`."""
    row = _writable(connection, actor, org_id, milestone_id)
    task = connection.execute("SELECT org_id, wg_id FROM hub.task WHERE id = %s", (task_id,)).fetchone()
    if task is None or task[0] != row.org_id or not rights.can(connection, actor.user, rights.TASK_READ, wg_id=task[1]):
        raise HubError("not_found")
    if row.wg_id is not None and task[1] != row.wg_id:
        raise _invalid("/task_id")
    if own_task is not None and task_id != own_task:
        raise HubError("forbidden")
    live = connection.execute(_LIVE_TASK, (row.id, task_id)).fetchone()
    if live is not None:
        unchanged()
        current = states_of(connection, [row], now)[row.id]
        return Outcome({"task": task_json(live), "created": False, "milestone": milestone_json(row, current)})
    used = _count(
        connection, "SELECT count(*) FROM hub.milestone_task WHERE milestone_id = %s AND ended_at IS NULL", (row.id,)
    )
    _room(used, TASKS_MAX, "object")
    link_id = new_id(now)
    connection.execute(
        "INSERT INTO hub.milestone_task (id, milestone_id, task_id, added_at, added_by, session_id)"
        " VALUES (%s, %s, %s, %s, %s, %s)",
        (link_id, row.id, task_id, now, actor.user, actor.session),
    )
    _touch(connection, row, actor, now)
    detail: dict[str, DetailValue] = {"link": str(link_id), "task_id": str(task_id), "session_id": _text(actor.session)}
    _audit(connection, row, "milestone.task_link", now, actor=actor, detail=detail, task_id=task_id)
    stored = cast(tuple[Any, ...], connection.execute(_LIVE_TASK, (row.id, task_id)).fetchone())
    return _finish(connection, row.id, now, {"task": task_json(stored), "created": True})


def unlink_task(
    connection: Connection, actor: Actor, org_id: UUID, milestone_id: UUID, link_id: UUID, *, now: datetime
) -> Outcome:
    """End a live task of the milestone (`404 not_found` for one that is not live in it or not readable)."""
    row = _writable(connection, actor, org_id, milestone_id)
    values = connection.execute(
        "SELECT m.id, m.milestone_id, m.task_id, m.added_at, m.added_by, m.session_id, t.wg_id"
        " FROM hub.milestone_task m JOIN hub.task t ON t.id = m.task_id"
        " WHERE m.id = %s AND m.milestone_id = %s AND m.ended_at IS NULL",
        (link_id, row.id),
    ).fetchone()
    if values is None or not rights.can(connection, actor.user, rights.TASK_READ, wg_id=values[6]):
        raise HubError("not_found")
    connection.execute(
        "UPDATE hub.milestone_task SET ended_at = %s, ended_by = %s WHERE id = %s", (now, actor.user, link_id)
    )
    _touch(connection, row, actor, now)
    detail: dict[str, DetailValue] = {"link": str(link_id), "task_id": str(values[2]), "session_id": _text(values[5])}
    _audit(connection, row, "milestone.task_unlink", now, actor=actor, detail=detail, task_id=values[2])
    return _finish(connection, row.id, now, {"task": task_json(values)})


_ITEM = (
    "SELECT id, milestone_id, position, done_at, done_by, created_at, created_by, ended_at FROM hub.milestone_item"
    " WHERE id = %s"
)


def add_item(
    connection: Connection,
    actor: Actor,
    org_id: UUID,
    milestone_id: UUID,
    *,
    author: str,
    item_id: UUID,
    event: dict[str, Any],
    now: datetime,
    root_key: bytes,
) -> Outcome:
    """Add a checklist item with its sealed text (module docstring); a repetition of the ID in the same milestone
    answers the item, in another one is `409 id_conflict`."""
    row = readable(connection, actor.user, org_id, milestone_id)
    if not is_contributor(connection, actor.user, row):
        raise HubError("forbidden")
    stored = stored_item(connection, item_id)
    if stored is not None:
        if stored[1] != row.id:
            raise HubError("id_conflict")
        unchanged()
        current = states_of(connection, [row], now)[row.id]
        return Outcome({"item": item_json(stored), "milestone": milestone_json(row, current)})
    if row.ended:
        raise _ended()
    _check_event(event, row.scope, ITEM_KIND, item_id, "/event")
    _store_event(connection, event, author, now, root_key)
    row = _writable(connection, actor, org_id, milestone_id)
    used = _count(
        connection, "SELECT count(*) FROM hub.milestone_item WHERE milestone_id = %s AND ended_at IS NULL", (row.id,)
    )
    _room(used, ITEMS_MAX, "object")
    position = (
        _count(
            connection, "SELECT COALESCE(max(position), 0) FROM hub.milestone_item WHERE milestone_id = %s", (row.id,)
        )
        + 1
    )
    inserted = connection.execute(
        "INSERT INTO hub.milestone_item (id, milestone_id, org_id, position, created_at, created_by)"
        " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING RETURNING id",
        (item_id, row.id, row.org_id, position, now, actor.user),
    ).fetchone()
    if inserted is None:  # a concurrent add of the same ID committed after the read above
        raise HubError("id_conflict")
    _touch(connection, row, actor, now)
    _audit(connection, row, "milestone.item_add", now, actor=actor, detail={"item": str(item_id), "position": position})
    return _finish(
        connection, row.id, now, {"item": item_json(cast(tuple[Any, ...], stored_item(connection, item_id)))}
    )


def stored_item(connection: Connection, item_id: UUID) -> tuple[Any, ...] | None:
    """The row of an item (`_ITEM` columns), None for an unknown ID."""
    return cast(tuple[Any, ...] | None, connection.execute(_ITEM, (item_id,)).fetchone())


def _live_item(connection: Connection, row: Row, item_id: UUID) -> tuple[Any, ...]:
    found = stored_item(connection, item_id)
    if found is None or found[1] != row.id or found[7] is not None:
        raise HubError("not_found")
    return found


def tick_item(
    connection: Connection, actor: Actor, org_id: UUID, milestone_id: UUID, item_id: UUID, *, done: bool, now: datetime
) -> Outcome:
    """Tick an item or take the tick back; the same state again changes nothing."""
    row = _writable(connection, actor, org_id, milestone_id)
    found = _live_item(connection, row, item_id)
    if (found[3] is not None) == done:
        unchanged()
        current = states_of(connection, [row], now)[row.id]
        return Outcome({"item": item_json(found), "milestone": milestone_json(row, current)})
    connection.execute(
        "UPDATE hub.milestone_item SET done_at = %s, done_by = %s WHERE id = %s",
        (now if done else None, actor.user if done else None, item_id),
    )
    _touch(connection, row, actor, now)
    action = "milestone.item_done" if done else "milestone.item_undone"
    _audit(connection, row, action, now, actor=actor, detail={"item": str(item_id)})
    return _finish(
        connection, row.id, now, {"item": item_json(cast(tuple[Any, ...], stored_item(connection, item_id)))}
    )


def remove_item(
    connection: Connection, actor: Actor, org_id: UUID, milestone_id: UUID, item_id: UUID, *, now: datetime
) -> Outcome:
    """Remove an item: its row is ended, never deleted."""
    row = _writable(connection, actor, org_id, milestone_id)
    found = _live_item(connection, row, item_id)
    connection.execute(
        "UPDATE hub.milestone_item SET ended_at = %s, ended_by = %s WHERE id = %s", (now, actor.user, item_id)
    )
    _touch(connection, row, actor, now)
    detail: dict[str, DetailValue] = {"item": str(item_id), "position": found[2]}
    _audit(connection, row, "milestone.item_remove", now, actor=actor, detail=detail)
    return _finish(connection, row.id, now, {"item": item_json(found)})


# --- the job -------------------------------------------------------------------------------------------------------

JOB_PAGE = 5
"""How many milestones one step of the job reads: 500 pull requests at `PRS_MAX`, counted by the database, so a step
takes a few milliseconds of the process and of a connection (ADR-1191 section 3)."""
REPAIR_PAGE = 100
"""How many kept states one transaction of the job corrects or marks it reads, so it holds the rows for a few
milliseconds."""
PAUSE_SECONDS = 0.03
"""The pause of the job after each step and each transaction, in which its connection is back in the pool and its thread
computes nothing, so a request never waits for a long piece of work: 100 steps, about 4 seconds, for 500 milestones."""
MARK_AGE = timedelta(minutes=10)
"""How long a mark of `hub.milestone_pr_check` stays: longer than any transaction of the hub, so a writer that did not
see the marked row has committed before the last check."""
_FREE = "SELECT id FROM hub.milestone_pr WHERE id = ANY(%s::uuid[]) AND ended_at IS NULL FOR NO KEY UPDATE SKIP LOCKED"
"""The rows to repair that nobody holds: a writer of their link rows may ask for a lock the job holds next. The next
pass reads the others again."""
_REPAIR = (
    "UPDATE hub.milestone_pr m SET state = l.state FROM (SELECT p.id,"
    " hub.milestone_pr_state(p.wg_id, p.epoch, p.tag) AS state FROM hub.milestone_pr p WHERE p.id = ANY(%s::uuid[])"
    " OFFSET 0) AS l WHERE m.id = l.id AND m.state <> l.state"
)
"""After `_FREE`, a statement of its own: it sees what the holders before it committed."""
_MARKS = "SELECT id, link_id FROM hub.milestone_pr_check WHERE id > %s AND milestone_id <> %s ORDER BY id LIMIT %s"
_CHECKED = (
    "DELETE FROM hub.milestone_pr_check c WHERE c.id = ANY(%s::bigint[]) AND c.marked_at < clock_timestamp() - %s"
    " AND (c.link_id = ANY(%s::uuid[]) OR NOT EXISTS (SELECT 1 FROM hub.milestone_pr m WHERE m.id = c.link_id"
    " AND m.ended_at IS NULL))"
)
"""The old marks of the rows checked in this transaction, and of rows that ended since."""
_WHOLE_MARKS = (
    "SELECT p.wg_id, p.epoch, p.tag, array_agg(c.id) FROM hub.milestone_pr_check c"
    " JOIN hub.milestone_pr p ON p.id = c.link_id WHERE c.milestone_id = %s GROUP BY p.wg_id, p.epoch, p.tag"
)
"""The links marked as a whole, each with its marks."""
_LINKED = (
    "SELECT id FROM hub.milestone_pr WHERE wg_id = %s AND epoch = %s AND tag = %s AND ended_at IS NULL AND id > %s"
    " ORDER BY id LIMIT %s"
)
_LAST_STATES = (
    "SELECT m.id, (SELECT t.state FROM hub.milestone_transition t WHERE t.milestone_id = m.id ORDER BY t.seq DESC"
    " LIMIT 1) FROM unnest(%s::uuid[]) AS m (id)"
)


def _repair(connection: Connection, ids: list[UUID]) -> list[UUID]:
    """Give the rows `ids` nobody holds the state of their link rows; the IDs of these rows."""
    free = [found[0] for found in connection.execute(_FREE, (ids,)).fetchall()]
    connection.execute(_REPAIR, (free,))
    return free


def recheck(pool: Any, sleep: Callable[[float], None] = pause) -> None:
    """Correct every marked row (`hub.milestone_pr_check`, the migration's head), of ended milestones too, and remove
    the marks older than `MARK_AGE`; a row held at that moment keeps its mark. `REPAIR_PAGE` marks per transaction.
    Then the links marked as a whole (`_recheck_links`)."""
    after = 0
    while True:
        with transaction(pool) as connection:
            marks = connection.execute(_MARKS, (after, WHOLE_LINK, REPAIR_PAGE)).fetchall()
            if marks:
                free = _repair(connection, [link for _, link in marks])
                connection.execute(_CHECKED, ([mark for mark, _ in marks], MARK_AGE, free))
        if len(marks) < REPAIR_PAGE:
            break
        after = marks[-1][0]
        sleep(PAUSE_SECONDS)
    _recheck_links(pool, sleep)


def _recheck_links(pool: Any, sleep: Callable[[float], None]) -> None:
    """Correct every row of a link marked as a whole (`WHOLE_LINK`), `REPAIR_PAGE` per transaction. The last one removes
    the marks read before the first: their writers have committed, so every page saw their link rows, and a later
    write set a mark of its own. A row held in between keeps them for the next pass."""
    with pool.connection() as connection:
        marked = connection.execute(_WHOLE_MARKS, (WHOLE_LINK,)).fetchall()
    for wg_id, epoch, tag, marks in marked:
        after, held, more = UUID(int=0), False, True
        while more:
            sleep(PAUSE_SECONDS)
            with transaction(pool) as connection:
                found = connection.execute(_LINKED, (wg_id, epoch, tag, after, REPAIR_PAGE)).fetchall()
                ids = [row[0] for row in found]
                held = len(_repair(connection, ids)) < len(ids) or held
                more = len(ids) == REPAIR_PAGE
                if more:
                    after = ids[-1]
                elif not held:
                    connection.execute("DELETE FROM hub.milestone_pr_check WHERE id = ANY(%s::bigint[])", (marks,))


def evaluate_open(pool: Any, now: Callable[[], datetime], sleep: Callable[[float], None] = pause) -> int:
    """One pass of `milestones.evaluate` (section 4): the marked rows (`recheck`), then every milestone that is neither
    reached nor cancelled as the pass begins, by due time, `JOB_PAGE` per step, one transaction per milestone that
    changed its state; the number of transitions. Every step and every transaction is short and followed by a pause of
    `PAUSE_SECONDS`. A pull request whose kept state differs from its link rows gets it again: 60 seconds, the interval
    of the job, and the length of a pass after the commit at the latest, unless it is held again at that moment."""
    recheck(pool, sleep)
    recorded = 0
    with pool.connection() as connection:
        found = connection.execute(f"SELECT m.id FROM hub.milestone m WHERE {_OPEN} ORDER BY m.due_at, m.id").fetchall()
    for start in range(0, len(found), JOB_PAGE):
        sleep(PAUSE_SECONDS)
        with pool.connection() as connection:
            changed, differing = _changed(connection, [row[0] for row in found[start : start + JOB_PAGE]], now())
        for first in range(0, len(differing), REPAIR_PAGE):
            sleep(PAUSE_SECONDS)
            with transaction(pool) as connection:
                _repair(connection, differing[first : first + REPAIR_PAGE])
        for milestone_id in changed:
            sleep(PAUSE_SECONDS)
            with transaction(pool) as connection:
                row = _lock(connection, milestone_id)
                if row.ended:  # ended between the step and the lock: its write recorded it
                    continue
                _, notices = record(connection, row, now(), JOB)
            if notices is not None:
                recorded += 1
                publish_rows(notices, pool)
    return recorded


def _changed(connection: Connection, step: list[UUID], now: datetime) -> tuple[list[UUID], list[UUID]]:
    """Of the milestones of a step still open: those whose state now is not the last recorded one, and their pull
    requests whose kept state differs from the link rows."""
    query = f"SELECT {_M_COLUMNS} FROM hub.milestone m WHERE m.id = ANY(%s) AND {_OPEN}"
    rows = [Row(*values) for values in connection.execute(query, (step,))]
    ids = [row.id for row in rows]
    prs, differing = link_counts(connection, ids)
    states = counted(connection, rows, now, prs)
    last = dict(connection.execute(_LAST_STATES, (ids,)).fetchall())
    return [milestone for milestone in ids if last[milestone] != states[milestone].state], differing
