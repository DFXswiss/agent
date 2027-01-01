"""How many open pull requests the core repositories have, counted before a page asks (KONZEPT E-101): the job
`pulls.counts` and the table `hub.core_pull_count` (migration `20270101183200_core_pull_count`).

One row per listed core repository and one per organization over all of them (`repo_id` null), each for everybody
(`user_id` null) and for a person who ignores a pull request there (`agent_hub.pulls.ignores`), without the ignored ones.
A read takes the person's row, else the one of everybody (`CHOSEN`), by the unique key. Its columns:

- `SUMMARY`: the counts of `GET /v1/orgs/{org}/pulls/summary` over the pull requests that count (`counted`) by class,
  the open release pull requests and how many open ones were left out for the person (`ignored`);
- `LISTS`: the rows of `GET /v1/orgs/{org}/pulls` without a release pull request, in all and by the class a row answers,
  for its `total`;
- `STATES`: the counts of the page of a GitHub owner (`agent_hub.pulls.owner.PULL_STATE`), for every member alike, so the
  row of a person holds them as the one of everybody does.

A pass counts each organization in one transaction of `REPEATABLE READ`, one repository per statement, and writes only
the rows that changed; then the browsers of the organization read again (the frame `pulls`). Where another hub stored
newer counts since its snapshot, PostgreSQL refuses the write and the pass follows `RETRY_SECONDS` later, so older
figures never replace newer ones.

It begins at once after what changes its answer (`wake`): what an event of GitHub or a review record changed of a pull
request or of the list of repositories (`agent_hub.pulls.told.outdated`), what holds the merges
(`agent_hub.evaluation.hold`), and a pull request a person ignores or no longer ignores (`agent_hub.pulls.routes`). The
interval is only the safety net: what a pass finds that the timer alone began is logged as a defect of the event path
(KONZEPT E-105)."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub import features
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job, wake, wakes
from agent_hub.pulls import frames, overview, owner, review_source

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
    + ")"
)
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
    " LEFT JOIN x ON x.repo_id = w.repo_id AND x.user_id = w.user_id"
    + _SET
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


def store(connection: Connection, org: UUID | str, now: Any, *, records: bool) -> int:
    """Count the open pull requests of one organization; how many rows changed. `records` is the switch
    `records_decide` (`review_source.params`). The caller gives one snapshot."""
    params = {"org": org, "now": now, **review_source.params(records)}
    changed = 0
    for (repo,) in connection.execute(REPOS, params).fetchall():
        changed += connection.execute(OF_REPO, {**params, "repo": repo}).rowcount
    changed += connection.execute(OF_PERSONS, params).rowcount
    return changed + connection.execute(OF_ORG, params).rowcount


@dataclass
class _Watch:
    """What the job knows of how its passes began, in the process alone (`agent_hub.jobs.wakes` counts every wake)."""

    started: bool = False
    seen: int = 0
    """The wakes before the newest pass began."""
    late: list[UUID] = field(default_factory=list)
    """The organizations the newest pass changed when the timer alone began it, judged when the next one begins."""


WATCH = _Watch()
LOST = (
    "pulls.counts org=%s and %d more changed by the timed pass: no event that changed a pull request woke the job (a"
    " defect of the event path)"
)


def _timed() -> bool:
    """Whether the timer alone begins this pass. What the timed pass before changed is logged here, unless an event came
    since: that one was on its way while the pass read, and nothing was lost."""
    told = wakes(frames.COUNTS)
    event = told != WATCH.seen
    late, WATCH.late = WATCH.late, []
    if late and not event:
        LOG.warning(LOST, late[0], len(late) - 1)
    timed = WATCH.started and not event
    WATCH.started, WATCH.seen = True, told
    return timed


def run_job(context: Any) -> int:
    """One pass of the job (module docstring); the number of rows it changed."""
    timed = _timed()
    records = context.config.features.enabled(features.RECORDS_DECIDE)
    with transaction(context.pool) as connection:
        orgs: Sequence[UUID] = [row[0] for row in connection.execute(ORGS).fetchall()]
    changed, moved = 0, []
    for org in orgs:
        try:
            with transaction(context.pool) as connection:
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                connection.execute(overview.NO_JIT)
                found = store(connection, org, context.clock(), records=records)
        except psycopg.errors.SerializationFailure:
            wake(frames.COUNTS, after=RETRY_SECONDS)  # another hub stored this organization since the snapshot
            continue
        if found:
            changed += found
            moved.append(org)
            frames.send([org])
    WATCH.late = moved if timed else []
    return changed


JOB = Job(frames.COUNTS, INTERVAL_SECONDS, run_job, wakeable=True, spacing_seconds=SPACING_SECONDS)
