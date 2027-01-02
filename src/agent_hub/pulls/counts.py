"""How many open pull requests the core repositories have, counted before a page asks (KONZEPT E-101): the job
`pulls.counts` and the table `hub.core_pull_count` (migration `20270101183200_core_pull_count`).

One row per listed core repository and one per organization over all of them (`repo_id` null), each for everybody
(`user_id` null) and for a person who ignores a pull request there (`agent_hub.pulls.ignores`), without the ignored
ones. A read takes the person's row, else the one of everybody (`CHOSEN`), by the unique key. Its columns:

- `SUMMARY`: the counts of `GET /v1/orgs/{org}/pulls/summary` over the pull requests that count (`counted`) by class,
  the open release pull requests and how many open ones were left out for the person (`ignored`);
- `LISTS`: the rows of `GET /v1/orgs/{org}/pulls` without a release pull request, in all and by the class a row answers,
  for its `total`;
- `STATES`: the counts of the page of a GitHub owner (`agent_hub.pulls.owner.PULL_STATE`), for every member alike, so
  the row of a person holds them as the one of everybody does.

A pass counts each organization in one transaction of `REPEATABLE READ`, one repository per statement, and writes only
the rows that changed; then the browsers that read them read again (the frame `pulls`): those of the organization, or
of the persons alone whose own counts are all that changed, while they are members (`_tell`). Two hubs count an
organization one after the other (`held`): the snapshot of a pass is taken while it holds the organization, so it is
younger than every count stored before, and older figures never replace newer ones. Where another hub holds it, the pass
waits for nothing and one of the organizations it left alone follows `RETRY_SECONDS` later (`_due`).

It begins at once after what changes its answer (`wake`): what an event of GitHub or a review record changed of a pull
request or of the list of repositories (`agent_hub.pulls.told.outdated`), what holds the merges
(`agent_hub.evaluation.hold`), and a pull request a person ignores or no longer ignores (`agent_hub.pulls.routes`). The
interval is only the safety net: what a pass finds that the timer alone began is logged as a defect of the event path
right after its commit (KONZEPT E-105), whatever wakes the job in between: an organization such a pass did not get to
count is remembered until the pass that counts it (`_Watch.timed`)."""

from __future__ import annotations

import logging
from collections.abc import Collection, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub import features
from agent_hub.db import advisory
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job, wake, wakes
from agent_hub.pulls import frames, overview, owner, review_source
from agent_hub.release.totals import MEMBER

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.pulls")
INTERVAL_SECONDS = 5.0
SPACING_SECONDS = 0.25
"""The least time between the beginnings of two passes: a burst of events is one pass, and the first one after a quiet
time still begins at once."""
RETRY_SECONDS = 0.1

SUMMARY = ("open", "draft", "conflict", "red", "merge_ready", "superseded", "release", "ignored")
LISTS = (
    "listed",
    "listed_draft",
    "listed_conflict",
    "listed_red",
    "listed_ready",
    "listed_waiting",
    "listed_superseded",
)
STATES = ("state_open", "state_conflict", "state_red", "state_ready", "state_review", "state_progress")
COLUMNS = (*SUMMARY, *LISTS, *STATES)

CHOSEN: LiteralString = " AND (n.user_id = %(user)s OR n.user_id IS NULL) ORDER BY n.user_id IS NULL LIMIT 1"
"""The row `n` of the caller, else the one of everybody."""

LISTED: LiteralString = "r.org_id = %(org)s AND r.unlisted_at IS NULL AND r.coordinated"
ORGS: LiteralString = (
    "SELECT r.org_id FROM hub.core_repo r WHERE r.unlisted_at IS NULL AND r.coordinated"
    " UNION SELECT n.org_id FROM hub.core_pull_count n WHERE n.repo_id IS NULL AND n.user_id IS NULL ORDER BY org_id"
)
"""The organizations with a listed core repository, and those that had one: their total falls to nothing."""
REPOS: LiteralString = "SELECT r.id FROM hub.core_repo r WHERE " + LISTED + " ORDER BY r.id"
_FIGURES: LiteralString = (
    "count(*) FILTER (WHERE p.counted) AS open,"
    " count(*) FILTER (WHERE p.counted AND p.own = 'draft') AS draft,"
    " count(*) FILTER (WHERE p.counted AND p.own = 'conflict') AS conflict,"
    " count(*) FILTER (WHERE p.counted AND p.own = 'red') AS red,"
    " count(*) FILTER (WHERE p.counted AND p.ready) AS merge_ready,"
    " count(*) FILTER (WHERE p.counted AND p.own = 'superseded') AS superseded,"
    " count(*) FILTER (WHERE p.release) AS release,"
    " count(*) AS every,"
    " count(*) FILTER (WHERE NOT p.release) AS listed,"
    " count(*) FILTER (WHERE NOT p.release AND p.class = 'draft') AS listed_draft,"
    " count(*) FILTER (WHERE NOT p.release AND p.class = 'conflict') AS listed_conflict,"
    " count(*) FILTER (WHERE NOT p.release AND p.class = 'red') AS listed_red,"
    " count(*) FILTER (WHERE NOT p.release AND p.class = 'merge_ready') AS listed_ready,"
    " count(*) FILTER (WHERE NOT p.release AND p.class = 'waiting') AS listed_waiting,"
    " count(*) FILTER (WHERE NOT p.release AND p.class = 'superseded') AS listed_superseded"
)
"""The counts of `SUMMARY` and `LISTS` over some open pull requests `p`: `own` is the class of the row's own facts,
`class` and `ready` are what a row answers, with what holds the merge."""
_ROW: LiteralString = (
    "p.counted, p.release, p.class AS own, "
    + review_source.SHOWN["class"]
    + " AS class, "
    + review_source.SHOWN["merge_ready"]
    + " AS ready"
)
_SET: LiteralString = (
    " ON CONFLICT ON CONSTRAINT core_pull_count_once DO UPDATE SET ("
    + ", ".join(COLUMNS)
    + ", stored_at) = ("
    + ", ".join("excluded." + name for name in COLUMNS)
    + ", excluded.stored_at) WHERE ("
    + ", ".join("n." + name for name in COLUMNS)
    + ") IS DISTINCT FROM ("
    + ", ".join("excluded." + name for name in COLUMNS)
    + ") RETURNING n.user_id"
)
"""Writes only a row that changed, and answers whose it is: null for everybody."""
_INSERT: LiteralString = (
    "INSERT INTO hub.core_pull_count AS n (org_id, repo_id, user_id, " + ", ".join(COLUMNS) + ", stored_at)"
)
OF_REPO: LiteralString = (
    _INSERT
    + " SELECT %(org)s::uuid, %(repo)s::uuid, NULL::uuid, "
    + ", ".join("0" if name == "ignored" else "c." + name for name in COLUMNS)
    + ", %(now)s::timestamptz FROM (SELECT "
    + _FIGURES
    + ", count(*) FILTER (WHERE NOT p.release) AS state_open, "
    + ", ".join(
        "count(*) FILTER (WHERE NOT p.release AND p.state = '" + name + "') AS state_" + name
        for name in owner.PULL_STATES
    )
    + " FROM (SELECT "
    + _ROW
    + ", "
    + owner.PULL_STATE
    + " AS state FROM hub.core_pull p"
    + review_source.join(None)
    + " WHERE p.repo_id = %(repo)s AND p.state = 'open') p) c"
    + _SET
)
"""The row of everybody of one repository."""
OF_PERSONS: LiteralString = (
    "WITH x AS MATERIALIZED (SELECT p.repo_id, p.user_id, "
    + _FIGURES
    + " FROM (SELECT p.repo_id, i.user_id, "
    + _ROW
    + " FROM hub.core_pull_ignore i JOIN hub.core_pull p ON p.id = i.core_pull_id"
    " WHERE i.org_id = %(org)s AND i.removed_at IS NULL AND p.state = 'open') p GROUP BY p.repo_id, p.user_id),"
    " w AS (SELECT x.repo_id, x.user_id FROM x UNION SELECT k.repo_id, k.user_id FROM hub.core_pull_count k"
    " WHERE k.org_id = %(org)s AND k.repo_id IS NOT NULL AND k.user_id IS NOT NULL) "
    + _INSERT
    + " SELECT %(org)s::uuid, w.repo_id, w.user_id, "
    + ", ".join(
        "coalesce(x.every, 0)"
        if name == "ignored"
        else "e." + name
        if name in STATES
        else "e." + name + " - coalesce(x." + name + ", 0)"
        for name in COLUMNS
    )
    + ", %(now)s::timestamptz FROM w JOIN hub.core_repo r ON r.id = w.repo_id AND "
    + LISTED
    + " JOIN hub.core_pull_count e ON e.org_id = %(org)s AND e.repo_id = w.repo_id AND e.user_id IS NULL"
    " LEFT JOIN x ON x.repo_id = w.repo_id AND x.user_id = w.user_id" + _SET
)
"""The rows of the persons who ignore something in a repository, or did, by the ones of everybody of the same
transaction; the quota of a person bounds what it reads (`agent_hub.pulls.ignores.IGNORE_MAX`)."""
OF_ORG: LiteralString = (
    _INSERT
    + " SELECT %(org)s::uuid, NULL::uuid, u.user_id, "
    + ", ".join("coalesce(sum(c." + name + "), 0)" for name in COLUMNS)
    + ", %(now)s::timestamptz FROM (SELECT NULL::uuid AS user_id UNION SELECT k.user_id FROM hub.core_pull_count k"
    " WHERE k.org_id = %(org)s AND k.user_id IS NOT NULL) u LEFT JOIN hub.core_repo r ON "
    + LISTED
    + " LEFT JOIN LATERAL (SELECT k.* FROM hub.core_pull_count k WHERE k.org_id = %(org)s AND k.repo_id = r.id"
    " AND (k.user_id = u.user_id OR k.user_id IS NULL) ORDER BY k.user_id IS NULL LIMIT 1) c ON true"
    " GROUP BY u.user_id" + _SET
)
"""The sums over the listed repositories: for everybody and for each person with a row of their own."""


def store(connection: Connection, org: UUID | str, now: Any, *, records: bool) -> list[UUID | None]:
    """Count the open pull requests of one organization; whose each changed row is, None for everybody. `records` is the
    switch `records_decide` (`review_source.params`). The caller gives one snapshot, taken while it holds the
    organization (`held`)."""
    params = {"org": org, "now": now, **review_source.params(records)}
    rows: list[Any] = []
    for (repo,) in connection.execute(REPOS, params).fetchall():
        rows += connection.execute(OF_REPO, {**params, "repo": repo}).fetchall()
    rows += connection.execute(OF_PERSONS, params).fetchall()
    rows += connection.execute(OF_ORG, params).fetchall()
    return [row[0] for row in rows]


LOCK: LiteralString = (
    "SELECT pg_catalog.pg_try_advisory_lock(pg_catalog.hashtextextended('core_pull_count:' || %s::uuid, 0))"
)
UNLOCK: LiteralString = (
    "SELECT pg_catalog.pg_advisory_unlock(pg_catalog.hashtextextended('core_pull_count:' || %s::uuid, 0))"
)


class Contended(Exception):
    """Another hub counts the organization."""


@contextmanager
def held(connection: Connection, org: UUID) -> Iterator[None]:
    """Hold the counts of the organization for the block, whose transaction the caller opens in it on this `connection`,
    idle until then; `Contended` while another hub holds them, so nobody waits.

    The lock is one of the session, as `agent_hub.pulls.shown.held` takes its own: taken in a transaction that ended
    before the caller's begins and given back after that one ended. A lock within the transaction of `REPEATABLE READ`
    would come too late, since the statement that asks for it already takes the snapshot, and PostgreSQL refuses an
    older figure only where the newer count wrote the same row: one that found it unchanged leaves no trace.

    It is given back also where its own transaction fails after the lock was granted: neither the rollback nor the
    pool's reset ends a lock of the session, and the connection would keep it from every other hub."""
    taken = False
    try:
        with connection.transaction():
            row = connection.execute(LOCK, (org,)).fetchone()
            taken = row is not None and bool(row[0])
        if not taken:
            raise Contended(str(org))
        yield
    finally:
        if taken:
            advisory.unlock(connection, UNLOCK, (org,), key=org, owner=frames.COUNTS)


@dataclass
class _Watch:
    """What the job knows of how its passes began, in the process alone: the runner counts every wake
    (`agent_hub.jobs.wakes`), those of the events and those the job orders itself."""

    started: bool = False
    own: int = 0
    """The wakes the job ordered itself (an organization another hub held)."""
    seen: int = 0
    """The wakes of the events before the newest pass began."""
    owed: bool = False
    """The pass that comes next has the cause of an event already: the one before left an organization, or it failed."""
    timed: set[UUID] = field(default_factory=set)
    """The organizations a timed pass was to count and no pass has counted since: what the pass that counts one finds
    changed is logged, also when an event of something else began that pass. An event of the organization itself within
    that time is logged with it, since a wake does not say what it was for."""
    left: frozenset[UUID] = frozenset()
    """The organizations the newest pass left to another hub."""
    every: datetime | None = None
    """When the newest pass over every organization began."""


WATCH = _Watch()
LOST = (
    "pulls.counts org=%s changed by the timed pass: no event that changed a pull request had woken the job (a defect of"
    " the event path)"
)
"""The log line of what only the timed pass found, written with the repair: a later wake says nothing of what it was
for, so it can excuse none."""


def _timed() -> bool:
    """Whether the timer alone begins this pass: no event woke the job since the pass before began, and that one left
    nothing an event had announced."""
    told = wakes(frames.COUNTS) - WATCH.own
    timed = WATCH.started and told == WATCH.seen and not WATCH.owed
    WATCH.started, WATCH.seen = True, told
    return timed


def _due(orgs: Sequence[UUID], left: Collection[UUID], now: datetime, *, event: bool) -> list[UUID]:
    """The organizations this pass counts: only those the pass before `left`, where that one alone ordered it; each of
    them after an event, and at the latest `INTERVAL_SECONDS` after the last pass over each, so an organization another
    hub holds again and again keeps the safety net from no other one."""
    fresh = WATCH.every is not None and now - WATCH.every < timedelta(seconds=INTERVAL_SECONDS)
    if left and fresh and not event:
        return [org for org in orgs if org in left]
    WATCH.every = now
    return list(orgs)


MEMBERS: LiteralString = (
    "SELECT m.principal_id FROM hub.org_member m WHERE m.org_id = %(org)s AND m.principal_id = ANY(%(persons)s::uuid[])"
    + MEMBER
)
"""Which of `persons` are members of the organization in the snapshot of the count."""


@dataclass(frozen=True)
class _Counted:
    """What a count changed: how many rows, and who reads them (`_tell`)."""

    rows: int = 0
    everybody: bool = False
    members: tuple[UUID, ...] = ()
    """The persons of the changed rows who are members; only where no row of everybody changed."""


def _tell(org: UUID, counted: _Counted) -> None:
    """After the commit: the frame `pulls` to the organization where a count of everybody changed, else only to the
    persons whose own counts did. Nobody else reads those (`CHOSEN`), so what one person ignores makes no page of
    another one read again. A person who left the organization keeps the ignored pull requests and the counts of them,
    which hold again after a return, but reads neither until then: the frame goes to members alone."""
    if counted.everybody:
        frames.send([org])
    else:
        frames.send_persons(org, counted.members)


def _count(context: Any, org: UUID, *, records: bool) -> _Counted:
    """Count one organization while this hub holds it (`held`), by a snapshot taken then. The members to tell are read
    in the same transaction: where that fails nothing is stored, so the next pass finds the change again and tells."""
    with context.pool.connection() as connection, held(connection, org), connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        connection.execute(overview.NO_JIT)
        changed = store(connection, org, context.clock(), records=records)
        if not changed or None in changed:
            return _Counted(len(changed), everybody=bool(changed))
        members = connection.execute(MEMBERS, {"org": org, "persons": changed}).fetchall()
        return _Counted(len(changed), members=tuple(row[0] for row in members))


def run_job(context: Any) -> int:
    """One pass of the job (module docstring); the number of rows it changed."""
    told, before = WATCH.seen, WATCH.left
    WATCH.left = frozenset()  # a pass that fails is followed by one over every organization
    timed = _timed()
    event = told != WATCH.seen
    WATCH.owed = not timed  # until this pass ended: one that fails leaves its cause to the next
    records = context.config.features.enabled(features.RECORDS_DECIDE)
    with transaction(context.pool) as connection:
        orgs: Sequence[UUID] = [row[0] for row in connection.execute(ORGS).fetchall()]
    due = _due(orgs, before, context.clock(), event=event)
    if timed:
        WATCH.timed.update(due)
    elif before and not event:  # an event is the cause of the organizations left alone
        WATCH.timed.update(org for org in due if org not in before)
    changed, left = 0, set[UUID]()
    for org in due:
        try:
            found = _count(context, org, records=records)
        except Contended:
            left.add(org)
            continue
        if found.rows:
            if org in WATCH.timed:
                LOG.warning(LOST, org)
            changed += found.rows
            _tell(org, found)
        WATCH.timed.discard(org)
    WATCH.timed &= left
    WATCH.left = frozenset(left)
    WATCH.owed = bool(left) and not timed
    if left:
        WATCH.own += 1
        wake(frames.COUNTS, after=RETRY_SECONDS)  # what changed since the other hub's snapshot
    return changed


JOB = Job(frames.COUNTS, INTERVAL_SECONDS, run_job, wakeable=True, spacing_seconds=SPACING_SECONDS)
