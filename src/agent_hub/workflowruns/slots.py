"""At most one heavy run at a time per branch (`agent_hub.workflowruns`; CONTRIBUTING.md, "Tests and measurements of a
pull request"): a branch without a pull request has one slot and a pull request has the slot of its head branch, whoever
started the run.

`take` decides it under a transaction lock of the repository's branch (`LOCK`), so of two concurrent requests the second
sees the first. The slot is held by

- a request of the hub that waits or is being sent (`REQUESTS`: `queued`, `claimed`), and one that was sent, or may have
  been, whose run the hub does not see yet, for `UNSEEN` after its claim. The run of a start is the one GitHub's answer
  named (`MADE`); without such an answer it is the only dispatched run of the workflow on the branch in that time
  (`STARTED`), and with more than one the request stays without a run and holds its slot;
- a kept run of a heavy workflow of the list, or of one that only a person starts (`catalog.BY_HAND`), on that branch
  that has not ended at its newest attempt (`RUNS`), whoever started it. A fork's run holds none (`head_repository_id`).
  A kept run whose branch or its repository the hub does not know (NULL, as in a row written before it kept them) holds
  every slot it may take. One whose workflow file the hub does not know leaves the slot unknown (`runs_unknown`) until
  the hub knows the file or the run ended. A run GitHub last named more than `ENDED_AFTER` ago holds none: its end was
  lost, and nobody would be able to start.

A light check has no slot, but the same light workflow twice on one branch only cancels itself, so its own unfinished
run or request is in the way in the same way.

The kept runs count only while the mirror is whole and current (`known`) and no delivery of a run that may be the
branch's is unsettled (`UNSETTLED`): otherwise the request is refused
(`runs_unknown`), never decided on runs the hub may not have seen (KONZEPT E-93). The mirror is up to
`agent_hub.ghmirror.ci.LAG_SECONDS` behind GitHub, so a run a person started on GitHub within these seconds is not seen;
the workflows' own concurrency group `heavy-runner-<branch>` then still lets one job run at a time.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.ghmirror import checks, ci

from . import catalog
from .target import Mirrored, Refused, Repository

Connection = psycopg.Connection[Any]
UNSEEN = timedelta(minutes=10)
"""How long a sent request holds its slot while the hub sees no run of it: GitHub names a run within seconds."""
ENDED_AFTER = timedelta(hours=72)
"""How long after GitHub last named it an unfinished run holds its slot: the time GitHub keeps a delivery the hub can
have sent again (`agent_hub.deliveryledger`)."""
SKEW = timedelta(seconds=5)
"""How far GitHub's creation time of a run (whole seconds, its own clock) may lie before the hub's claim."""
PATH = ".github/workflows/"
LOCK = "SELECT pg_catalog.pg_advisory_xact_lock(hashtextextended(%s::text, 1259))"
MADE = (
    "SELECT w.id, w.attempt, w.status, w.conclusion FROM hub.gh_workflow_run w WHERE w.id = %(made)s"
    " AND w.owner = %(owner)s AND w.repository_id = %(github)s ORDER BY w.attempt DESC LIMIT 1"
)
"""The run GitHub named for a start, at its newest attempt."""
STARTED = (
    "SELECT w.id, w.attempt, w.status, w.conclusion FROM hub.gh_workflow_run w WHERE w.repository_id = %(github)s"
    " AND w.owner = %(owner)s AND w.head_repository_id = %(github)s AND w.head_branch = %(branch)s"
    " AND w.created_at >= %(since)s AND w.created_at < %(until)s AND w.workflow_file = %(file)s"
    " AND (w.event = 'workflow_dispatch' OR w.event IS NULL) AND NOT EXISTS (SELECT 1 FROM hub.gh_workflow_run n"
    " WHERE n.id = w.id AND n.owner = w.owner AND n.attempt > w.attempt) ORDER BY w.created_at, w.id LIMIT 2"
)
"""The runs a start GitHub named no run for may have made: the dispatched ones of its workflow on its branch created
within `UNSEEN` after it was sent, each at its newest attempt. Only a single one is taken for its run."""
RERUN = (
    "SELECT w.id, w.attempt, w.status, w.conclusion FROM hub.gh_workflow_run w WHERE w.id = %(run)s"
    " AND w.owner = %(owner)s AND w.repository_id = %(github)s AND w.attempt > %(attempt)s ORDER BY w.attempt LIMIT 1"
)
"""The attempt a re-run made: the first one after the attempt it was asked for."""
REQUESTS = (
    "SELECT id, state, action, workflow, run_id, run_attempt, claimed_at, made_run_id FROM hub.workflow_run_request"
    " WHERE org_id = %(org)s AND repo = %(repo)s AND branch = %(branch)s AND state <> 'refused'"
    " AND created_at > %(since)s AND id <> %(without)s AND heavy = %(heavy)s AND (heavy OR workflow = %(file)s)"
    " ORDER BY created_at DESC LIMIT %(limit)s"
)
"""The newest requests of the branch that may hold the slot. One is asked at a time, so the open ones are among them."""
REQUESTS_MAX = 20
REQUESTS_SINCE = timedelta(hours=2)
"""How far back `REQUESTS` reads: a request waits at most `store.OPEN_FOR` and holds the slot `UNSEEN` after its
claim."""
RUNS = (
    "SELECT w.id, w.workflow_file IS NULL FROM hub.gh_workflow_run w WHERE w.repository_id = %(github)s"
    " AND w.owner = %(owner)s AND w.status <> 'completed' AND w.as_of > %(since)s"
    " AND (w.workflow_file = ANY(%(files)s) OR w.workflow_file IS NULL)"
    " AND (w.head_branch = %(branch)s OR w.head_branch IS NULL)"
    " AND (w.head_repository_id = %(github)s OR w.head_repository_id IS NULL)"
    " AND NOT EXISTS (SELECT 1 FROM hub.gh_workflow_run n WHERE n.id = w.id AND n.owner = w.owner"
    " AND n.attempt > w.attempt) ORDER BY w.workflow_file IS NULL, w.as_of, w.id LIMIT 1"
)
"""An unfinished run that holds the slot, the one GitHub named longest ago, or without one a run whose workflow file the
hub does not know, which may hold it. Never ordered by the ID alone: `LIMIT 1` then made the planner walk the whole
primary key instead of the partial index of the unfinished runs (`gh_workflow_run_open`)."""
UNSETTLED = (
    "SELECT EXISTS (SELECT 1 FROM hub.gh_sync_reason s WHERE s.kind = 'repository' AND s.object_id = %(github)s"
    " AND (s.owner = %(owner)s OR s.owner IS NULL) AND s.closed_at IS NULL)"
    " OR EXISTS (SELECT 1 FROM hub.gh_sync_reason s WHERE s.repository_id = %(github)s AND s.head_sha IS NOT NULL"
    " AND (s.closed_at IS NULL OR s.kind = 'delivery') AND (s.owner = %(owner)s OR s.owner IS NULL)"
    " AND s.opened_at > %(since)s AND CASE s.kind WHEN 'workflow_run' THEN s.cause <> 'tie' AND COALESCE((SELECT"
    f" w.head_branch FROM hub.gh_workflow_run w WHERE w.id = s.object_id / {checks.ATTEMPTS} AND w.owner = %(owner)s"
    " ORDER BY w.attempt DESC LIMIT 1) = %(branch)s::text, true)"
    " WHEN 'delivery' THEN (SELECT d.event FROM hub.github_delivery_raw d WHERE d.seq = s.seq) = 'workflow_run'"
    " ELSE false END)"
)
"""Whether a delivery the projector could not apply may hide a run of the branch: an open reason of the repository, or
within `ENDED_AFTER` one of a workflow run not known to be of another branch, or the record of a run's delivery whose
ID could not be read (`ci.UNHELD` reads the same rows for one commit). A tie hides nothing: the run is held, and an
ended attempt never goes on. A reason of a run names its run and attempt as one number (`checks.reason_object`), of
which the run is looked up, so any kept attempt of it tells the branch. The run and the delivery are looked up by their
keys as values: as an `EXISTS` the planner hashes the whole table instead. A failed delivery that names no commit or
repository is not seen (`agent_hub.ghmirror.ci`, "What is not covered")."""
NOBODY = UUID(int=0)


def lock(connection: Connection, org: UUID, repo: str, branch: str) -> None:
    """Serialize what takes the slots of one branch until the transaction ends."""
    connection.execute(LOCK, (f"{org}:{repo}:{branch}",))


def known(
    connection: Connection, found: Mirrored, now: datetime, *, enabled: bool, branch: str | None = None
) -> bool:
    """Whether the kept runs of the repository are whole and current now, by the projector's position as
    `agent_hub.ghmirror.ci.head_checks` reads it: every delivery projected since the first, no rebuild, and no stored
    delivery waiting longer than `ci.LAG_SECONDS`; and no unsettled delivery of a run of `branch`, or of any without
    one (`UNSETTLED`). Read after the runs, so a rebuild that cleared them shows."""
    if not enabled or found.github_id is None:
        return False
    row = connection.execute(ci.POSITION).fetchone()
    assert row is not None  # the projector's row is seeded by the migration
    rebuilding, since, waiting = row[0], row[1], row[2]
    behind = waiting is not None and now - waiting > timedelta(seconds=ci.LAG_SECONDS)
    if since != 0 or rebuilding or behind:
        return False
    values = {"github": found.github_id, "owner": found.owner, "since": now - ENDED_AFTER, "branch": branch}
    unsettled = connection.execute(UNSETTLED, values).fetchone()
    return unsettled is not None and not unsettled[0]


def run_of(
    connection: Connection,
    found: Repository,
    *,
    action: str,
    workflow: str,
    branch: str,
    run_id: int | None,
    run_attempt: int | None,
    claimed_at: datetime,
    made: int | None,
) -> tuple[Any, ...] | None:
    """The kept run a sent request made (`id`, `attempt`, `status`, `conclusion`), None while the hub sees none or
    cannot tell which it is."""
    values = {
        "github": found.github_id,
        "owner": found.owner,
        "branch": branch,
        "since": claimed_at - SKEW,
        "until": claimed_at + UNSEEN,
        "made": made,
        "file": PATH + workflow,
        "run": run_id,
        "attempt": run_attempt,
    }
    if action != catalog.START:
        return connection.execute(RERUN, values).fetchone()
    if made is not None:
        return connection.execute(MADE, values).fetchone()
    rows = connection.execute(STARTED, values).fetchall()
    return rows[0] if len(rows) == 1 else None


def _request(connection: Connection, found: Repository, branch: str, rows: Sequence[Any], now: datetime) -> UUID | None:
    """The first of `rows` (`REQUESTS`) that holds the slot by itself: it waits, is being sent, or was sent and the hub
    sees no run of it yet; a run it sees holds the slot itself (`RUNS`) while it goes on."""
    for ident, state, action, workflow, run_id, attempt, claimed, made in rows:
        if state in ("queued", "claimed"):
            return UUID(str(ident))
        if claimed > now - UNSEEN and (
            run_of(
                connection,
                found,
                action=action,
                workflow=workflow,
                branch=branch,
                run_id=run_id,
                run_attempt=attempt,
                claimed_at=claimed,
                made=made,
            )
            is None
        ):
            return UUID(str(ident))
    return None


def take(
    connection: Connection,
    org: UUID,
    found: Repository,
    branch: str,
    workflow: catalog.Workflow,
    *,
    now: datetime,
    enabled: bool,
    without: UUID = NOBODY,
) -> None:
    """`Refused` when the slot of `branch` is held (`run_active` with the run or the request that holds it) or cannot be
    judged (`runs_unknown`). The caller stores its request, or claims the request `without`, in the same transaction."""
    lock(connection, org, found.name, branch)
    values = {
        "org": org,
        "repo": found.name,
        "branch": branch,
        "since": now - REQUESTS_SINCE,
        "without": without,
        "heavy": workflow.heavy,
        "file": workflow.file,
        "limit": REQUESTS_MAX,
    }
    rows = connection.execute(REQUESTS, values).fetchall()
    request = _request(connection, found, branch, rows, now)
    if request is not None:
        raise Refused("run_active", request=str(request))
    files = [workflow.file]
    if workflow.heavy:
        files = [entry.file for entry in catalog.of_repo(found.name) if entry.heavy]
        files += catalog.BY_HAND.get(found.name, ())
    running = connection.execute(
        RUNS,
        {
            "github": found.github_id,
            "owner": found.owner,
            "branch": branch,
            "since": now - ENDED_AFTER,
            "files": [PATH + file for file in files],
        },
    ).fetchone()
    if running is not None and running[1]:
        raise Refused("runs_unknown")
    if running is not None:
        raise Refused("run_active", run_id=int(running[0]))
    if not known(connection, found, now, enabled=enabled, branch=branch):
        raise Refused("runs_unknown")
