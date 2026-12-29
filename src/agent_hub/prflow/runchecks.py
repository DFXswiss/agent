"""Every dispatched workflow run shows on the page of its pull request as a run that is running (ADR-3794).

GitHub lists no check run of a run started by `workflow_dispatch` in a pull request's checks (ADR-2111). The job
`prflow.run_checks` makes one check run of the App `dfx-agent` for such a run instead: `in_progress` while it goes,
which GitHub draws with the turning symbol, and the run's own conclusion at its end, linked to the run.

**Which runs.** Every run of the event `workflow_dispatch` whose commit is the head of an open pull request of a listed,
coordinated core repository the App may write (`Coordination.permits`): of the hub, a gate, a session or a person, of
every workflow the repository has, by no list in the code. The runs are those of the hub's mirror of GitHub's
`workflow_run` deliveries (`hub.gh_workflow_run`, ADR-2032): this job reads the database alone and never asks GitHub
(E-93). A run that GitHub skipped, and one whose newest delivery is older than `RECENT`, gets none. Nor does a run whose
title names another commit than the head, unless it succeeded: a dispatch names a branch, so a start sent for one head
may land on the next one, where its workflow refuses it, and its red says nothing about that commit (`cistatus.own`). A
run whose title names no commit is shown, since nothing proves that it belongs elsewhere. A run of another branch that
stands on the same commit is not shown: it is no run of the pull request, and its workflow may have refused the branch.

**What it costs.** Two writes a run: one when it starts and one when it ends. A queued run has none, since that would be
a third; one that ended before the hub saw it start gets the one write with its result. A run repeated while its check
run still says that it runs keeps that check run; one repeated after its end gets a new one, since a check run that
ended never changes back. Every write takes its room from the one budget the hub's writes share (`live`, "Pace"), which
stays below GitHub's secondary limits of 80 content-creating requests a minute and 500 an hour. A pass without room
leaves the rest to the next one: first go the ends of what says that it runs, then the starts, then the results of runs
that were never shown.

**Nothing runs for ever.** A check run that says that its run goes is followed until it ends (`_OPEN`), also after the
pull request was pushed over, merged or closed. The end comes from the mirror alone. The central synchronization asks
GitHub to send a lost delivery again, which GitHub does for three days (`deliveryledger`). So when a run brought no news
for `NO_END`, its check run is closed as `cancelled` with the words "no end arrived", never as passed. An end that still
arrives later gets a check run of its own with the real result (`_LATE`), however old the end is and also on a commit
that is no head any more, since GitHub shows the run there as cancelled. Every pass looks for such ends in the next
`LATE_SCAN` check runs.

**A creation is stored before it is sent** (`SENDING`), so a hub that stops between the request and its answer leaves a
row that says so. Its check run, like that of any creation without a usable answer, is found by its name in the mirror
(`checkrun.ORPHAN`), with the run and the attempt in its `external_id`, and followed. Only when nothing was found, and
the commit is still the head, is it sent again. When GitHub took nothing for certain, the row goes back to what it said
before. When the delivery of the first one comes only after the second was sent, no row names the first: it is closed
with the result of its run once that ended (`_STRAY`), and so is a late entry of the light checks.

**A display, never a verdict** (`agent_hub.dfx_app.display`). The name is the workflow's own, as GitHub shows it; one
that a gate or the repository's trusted lifecycle reads as a verdict gets `run of` before it (`display.name_of`), and
every reader of the checks of a head leaves these check runs out. The run itself is judged by its own check runs.

A failed write is tried again after `RETRY_FIRST`, doubled up to `RETRY_MAX`; GitHub's rate limit holds the budget and
ends the pass. All of it runs in the job, outside every transaction and every request of the Agent API (ADR-1191). While
the mirror is rebuilt the pass does nothing; a development or staging hub has no provider and does nothing either.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.coordinator.writes import RATE_LIMITED
from agent_hub.db.pool import transaction
from agent_hub.dfx_app import display
from agent_hub.ghmirror import ci
from agent_hub.jobs import Job
from agent_hub.mergepolicy import inputs

from . import checkrun, cistatus, live, store
from .checkrun import DONE, GONE, SENDING, UNCLEAR, CheckWriter, stamp

LOG = logging.getLogger("agent_hub.prflow")
INTERVAL_SECONDS = 15.0
PAGE = 100
"""The open pull requests, and the check runs followed, one statement reads at most."""
PAGES = 50
"""The pages one pass reads at most."""
RECENT = timedelta(hours=24)
"""How old the newest delivery of a run may be that gets its first check run."""
NO_END = timedelta(days=4)
"""How long after its last news a run counts as one whose end never arrives: a day more than the three days for which
GitHub sends a delivery again (`deliveryledger.ledger.WINDOW_SECONDS`)."""
ENDLESS = "no_end"
"""The failure stored with a check run closed for that reason."""
LATE_SCAN = 1_000
"""The check runs one pass looks through for a late end (`_LATE`). An end that comes after four days may show some
minutes later, so no index of its own is kept for it."""
_LATE_AFTER: list[tuple[UUID, int]] = [store.FIRST]
"""The last check run the pass before looked through, the first position again after the last one. A position of this
process only, never a fact: after a restart the scan begins anew."""
RETRY_FIRST = timedelta(seconds=30)
RETRY_MAX = timedelta(minutes=15)
SETTLED = timedelta(minutes=2)
"""How long a row must say how its run ended before another check run of it is closed: the deliveries of what the job
just wrote arrive in the meantime."""
TRIED_FOR = timedelta(hours=1)
"""How long a closed stray is left alone: the delivery of its end takes it out of `_STRAY`."""
_TRIED: dict[int, datetime] = {}
"""The strays this process closed, until when they are left alone. No fact: after a restart one is closed once more."""
SCAN = 1_000
"""The check runs one pass looks through for strays (`_STRAY`); the next pass goes on after them."""
_START = (datetime.min.replace(tzinfo=UTC), 0)
_SCANNED: list[tuple[datetime, int]] = [_START]
"""After which check run the next pass looks for strays, by the time of its delivery and its ID. No fact: after a
restart the look begins anew."""
RUNNING, COMPLETED = "in_progress", "completed"
CANCELLED = "cancelled"
WORDS: Mapping[str, str] = {
    "success": "passed",
    "failure": "failed",
    "timed_out": "ended by its time limit",
    "cancelled": "cancelled",
    "skipped": "skipped",
    "neutral": "ended without a verdict",
    "action_required": "waits for an approval",
}
"""What the check run says of each conclusion."""
OTHER: Mapping[str, str] = {"startup_failure": "failure"}
"""The conclusions of a run an App may not set, by the one that says the same; any other one is `CANCELLED`."""

_MIRRORED = (
    " JOIN LATERAL (SELECT m.id, m.owner FROM hub.gh_repo m WHERE m.full_name = r.full_name"
    " AND m.owner = split_part(r.full_name, '/', 1) ORDER BY m.as_of DESC LIMIT 1) m ON true"
)
_KEPT = "d.attempt, d.name, d.check_run_id, d.state, d.conclusion, d.posted_at, COALESCE(d.tries, 0), d.failure"
_PAGE = (
    "SELECT p.repo_id, p.number FROM hub.core_pull p WHERE p.state = 'open'"
    " AND (p.repo_id, p.number) > (%(repo)s, %(number)s) ORDER BY p.repo_id, p.number LIMIT %(limit)s"
)
"""The open pull requests after a position, by the partial index `core_pull_open_number`."""
_NEW = (
    "SELECT p.org_id, p.repo_id, p.number, r.full_name, p.head_sha, m.id, m.owner, w.id, w.attempt, w.status,"
    " w.conclusion, w.workflow_name, w.workflow_file, w.created_at, w.as_of,"
    " f.facts -> %(policy)s -> 'config' -> 'lifecycle' -> 'required_checks', " + _KEPT + ", w.seq"
    " FROM unnest(%(repos)s::uuid[], %(numbers)s::integer[]) AS h(repo_id, number)"
    " JOIN hub.core_pull p ON p.repo_id = h.repo_id AND p.number = h.number JOIN hub.core_repo r ON r.id = p.repo_id"
    + _MIRRORED
    + " JOIN LATERAL (SELECT DISTINCT ON (x.id) x.* FROM hub.gh_workflow_run x WHERE x.repository_id = m.id"
    "   AND x.head_sha = p.head_sha AND x.owner = m.owner ORDER BY x.id, x.attempt DESC) w"
    "   ON w.event = 'workflow_dispatch' AND w.status IN ('in_progress', 'completed') AND w.as_of > %(since)s"
    "   AND w.conclusion IS DISTINCT FROM 'skipped' AND COALESCE(w.head_branch = p.head, true)"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " LEFT JOIN hub.core_run_check d ON d.repo_id = p.repo_id AND d.run_id = w.id"
    " WHERE p.state = 'open' AND r.unlisted_at IS NULL AND r.coordinated AND r.full_name IS NOT NULL"
    " AND d.state IS DISTINCT FROM 'in_progress' AND (d.state IS NULL OR d.attempt < w.attempt)"
    " AND (d.next_at IS NULL OR d.next_at <= %(now)s) ORDER BY w.as_of, w.id"
)
"""The dispatched runs on the heads of a page of pull requests that have no check run yet, or one of an earlier attempt
that ended: each run at its newest attempt (`gh_workflow_run_head`), with the delivery that wrote it. A run of another
branch that stands on the same commit is not one of the pull request."""
_REPOS = "SELECT r.id, r.org_id, r.full_name FROM hub.core_repo r WHERE r.full_name IS NOT NULL"
"""The core repositories, of which `_OPEN` reads those the App may write: else the oldest check runs of one it lost
would take the page of all others for good."""
_NEWEST = (
    " LEFT JOIN LATERAL (SELECT x.* FROM hub.gh_workflow_run x WHERE x.id = d.run_id AND x.owner = m.owner"
    "   ORDER BY x.attempt DESC LIMIT 1) w ON true"
)
_OPEN = (
    "SELECT d.org_id, d.repo_id, NULL, r.full_name, d.head_sha, m.id, m.owner, d.run_id,"
    " COALESCE(w.attempt, d.attempt), COALESCE(w.status, 'in_progress'), w.conclusion, NULL, NULL,"
    " w.created_at, w.as_of, NULL, " + _KEPT + ","
    " EXISTS (SELECT 1 FROM hub.core_pull p WHERE p.repo_id = d.repo_id AND p.head_sha = d.head_sha"
    "   AND p.state = 'open')"
    " FROM hub.core_run_check d JOIN hub.core_repo r ON r.id = d.repo_id"
    + _MIRRORED
    + _NEWEST
    + " WHERE d.state = 'in_progress' AND d.repo_id = ANY(%(repos)s::uuid[])"
    " AND (w.status = 'completed' OR d.check_run_id IS NULL OR GREATEST(d.posted_at, w.as_of) <= %(silent)s)"
    " AND (d.next_at IS NULL OR d.next_at <= %(now)s) ORDER BY d.posted_at LIMIT %(limit)s"
)
"""The check runs that say their run goes (the partial index `core_run_check_open`) and have something to do: the run
ended, it brought no news since `silent`, or the check run's ID is not known. The last column: whether the commit is
still the head of an open pull request."""
_WINDOW = (
    "SELECT d.repo_id, d.run_id FROM hub.core_run_check d WHERE (d.repo_id, d.run_id) > (%(repo)s, %(run)s)"
    " ORDER BY d.repo_id, d.run_id OFFSET %(limit)s - 1 LIMIT 1"
)
"""The last row of the window of `limit` check runs after a position, by the primary key; none at the end."""
_LATE = (
    "WITH d AS MATERIALIZED (SELECT x.* FROM hub.core_run_check x WHERE (x.repo_id, x.run_id) > (%(repo)s, %(run)s)"
    " ORDER BY x.repo_id, x.run_id LIMIT %(limit)s)"
    " SELECT d.org_id, d.repo_id, NULL, r.full_name, d.head_sha, m.id, m.owner, d.run_id, w.attempt, w.status,"
    " w.conclusion, NULL, NULL, w.created_at, w.as_of, NULL, "
    + _KEPT
    + " FROM d JOIN hub.core_repo r ON r.id = d.repo_id"
    + _MIRRORED
    + _NEWEST
    + " WHERE d.state = 'completed' AND d.failure IS NOT NULL AND w.status = 'completed'"
    " AND (d.failure = 'no_end' OR d.attempt >= w.attempt) AND (d.next_at IS NULL OR d.next_at <= %(now)s)"
)
"""The check runs of that window closed without an end (`ENDLESS`) whose run ended after all, whatever the time of that
end and also when the commit is no head any more; with another failure and the same attempt, those whose result could
not be sent yet."""
_KEEP = (
    "INSERT INTO hub.core_run_check AS d (repo_id, run_id, org_id, head_sha, attempt, name, check_run_id, state,"
    " conclusion, posted_at, tries, next_at, failure)"
    " VALUES (%(repo)s, %(run)s, %(org)s, %(sha)s, %(attempt)s, %(name)s, %(ident)s, %(state)s, %(conclusion)s,"
    " %(posted)s, %(tries)s, %(next)s, %(failure)s) ON CONFLICT (repo_id, run_id) DO UPDATE SET"
    " attempt = EXCLUDED.attempt, name = EXCLUDED.name, check_run_id = EXCLUDED.check_run_id, state = EXCLUDED.state,"
    " conclusion = EXCLUDED.conclusion, posted_at = EXCLUDED.posted_at, tries = EXCLUDED.tries,"
    " next_at = EXCLUDED.next_at, failure = EXCLUDED.failure"
)
"""What GitHub shows of a run, or may show, and when a failed write is tried again."""
_STRAY = (
    "WITH page AS MATERIALIZED (SELECT c.id, c.repository_id, c.owner, c.head_sha, c.name, c.seq, c.as_of"
    "   FROM hub.gh_check_run c WHERE c.app_id = %(app)s AND c.status <> 'completed'"
    "   AND (c.as_of, c.id) > (%(at)s, %(after)s) ORDER BY c.as_of, c.id LIMIT %(scan)s)"
    " SELECT z.as_of, z.id, (SELECT count(*) FROM page), s.since, s.ident, s.org_id, s.repo, s.sha, s.name,"
    " s.run_id, s.ended, s.said, s.url"
    " FROM (SELECT p.as_of, p.id FROM page p ORDER BY p.as_of DESC, p.id DESC LIMIT 1) z LEFT JOIN ("
    "SELECT c.as_of AS since, c.id AS ident, COALESCE(d.org_id, l.org_id) AS org_id, r.full_name AS repo,"
    " c.head_sha AS sha, c.name, d.run_id, COALESCE(d.conclusion, l.state) AS ended, l.description AS said,"
    " l.target_url AS url"
    " FROM page c JOIN hub.gh_repo m ON m.id = c.repository_id AND m.owner = c.owner"
    " JOIN hub.core_repo r ON r.full_name = m.full_name AND split_part(r.full_name, '/', 1) = m.owner"
    + checkrun.EXTERNAL_OF_RUNS
    + " LEFT JOIN hub.core_run_check d ON c.name <> %(light)s AND d.repo_id = r.id AND d.run_id = e.part[1]::bigint"
    " AND d.state = 'completed' AND d.posted_at <= %(settled)s AND NOT starts_with(COALESCE(d.failure, ''), 'unclear:')"
    " LEFT JOIN hub.core_head_light l ON c.name = %(light)s AND l.repo_id = r.id AND l.head_sha = c.head_sha"
    " AND l.state <> 'pending' AND l.posted_at <= %(settled)s AND l.failure IS NULL"
    " AND l.check_run_id IS DISTINCT FROM c.id"
    " WHERE (c.name = %(light)s OR NOT starts_with(c.name, %(own)s))"
    " AND (d.run_id IS NOT NULL OR l.head_sha IS NOT NULL) AND c.id <> ALL(%(tried)s) AND NOT EXISTS (SELECT 1"
    "   FROM hub.core_run_check o WHERE o.repo_id = r.id AND o.head_sha = c.head_sha AND o.check_run_id = c.id)"
    ") s ON true ORDER BY s.since, s.ident"
)
"""The displays that say something goes although no row names them, while the row of their run or of the light checks of
their commit says how it ended: the check run of a creation without an answer whose delivery came only after another one
had been made. They are looked for among the next `SCAN` check runs of the App that have not ended, after a position
(`gh_check_run_app_open`): the `queued` entries of heads pushed over stay until GitHub ends them after 14 days, so tens
of thousands can stand at once and one statement never reads them all (ADR-1191). Every row begins with the last
position of the page and the number of its check runs; a page without a stray is one row with no more than that."""
STATEMENTS = (_PAGE, _NEW, _REPOS, _OPEN, _WINDOW, _LATE, _KEEP, _STRAY, checkrun.ORPHAN)
"""`tests/platform/hub/prflow/test_runchecks_timing.py` times each; `cistatus` times that of the titles."""


@dataclass(frozen=True)
class Kept:
    """What the hub stored of a check run last: `state` None while GitHub shows nothing of the run."""

    attempt: int
    name: str
    ident: int | None = None
    state: str | None = None
    conclusion: str | None = None
    posted_at: datetime | None = None
    """Since when it says so."""


@dataclass(frozen=True)
class Shown:
    """A run with what its check run says now (`before`, `tries` and `failure`, of `hub.core_run_check`)."""

    org_id: UUID
    repo_id: UUID
    repo: str
    sha: str
    mirror: tuple[int, str]
    """The repository's ID and owner in the mirror."""
    run_id: int
    attempt: int
    status: str
    conclusion: str | None
    name: str
    created_at: datetime | None
    as_of: datetime | None
    before: Kept
    ident: int | None = None
    """GitHub's ID of the check run to change, None where a new one is needed."""
    tries: int = 0
    failure: str | None = None
    silent: bool = False
    """The run brought no news for `NO_END`: it counts as ended without a result."""
    seq: int | None = None
    """The delivery that wrote the run, only of one without a check run."""
    on_head: bool = True
    """The commit is the head of an open pull request."""
    late: bool = False
    """Its check run was closed without an end (`ENDLESS`), and the end arrived after all."""

    @property
    def runs(self) -> bool:
        """Its check run says that the run goes."""
        return self.before.state == RUNNING

    @property
    def ended(self) -> bool:
        return self.silent or self.status == COMPLETED

    @property
    def result(self) -> str | None:
        """The conclusion the check run gets, None while the run goes."""
        if not self.ended:
            return None
        found = "" if self.silent else self.conclusion or ""
        return found if found in display.CONCLUSIONS else OTHER.get(found, CANCELLED)

    @property
    def lost(self) -> bool:
        """A creation may have reached GitHub, and its check run is not known."""
        return self.ident is None and (self.failure or "").startswith(UNCLEAR)

    def body(self) -> dict[str, Any]:
        """The check run as GitHub gets it (`display.refusal` holds the form)."""
        url = f"https://github.com/{self.repo}/actions/runs/{self.run_id}"
        found: dict[str, Any] = {
            "name": self.name,
            "head_sha": self.sha,
            "status": COMPLETED if self.ended else RUNNING,
            "details_url": url,
            "external_id": f"{self.run_id}:{self.attempt}",
        }
        said = "running"
        if self.result is not None:
            said = "no end arrived" if self.silent else WORDS[self.result]
            found["conclusion"] = self.result
            if self.as_of is not None and not self.silent:
                found["completed_at"] = stamp(self.as_of)
        started = self.created_at if self.ended else self.as_of
        if self.ident is None and started is not None:
            found["started_at"] = stamp(started)
        found["output"] = {"title": said, "summary": f"The run on GitHub Actions: {url}"}
        return found


def _shown(row: Sequence[Any]) -> Shown:
    """A row of `_NEW`, `_OPEN` or `_LATE` up to `failure`. A run whose check run says that it goes keeps its name."""
    required = [name for names in row[15].values() for name in names] if isinstance(row[15], Mapping) else []
    attempt, runs = int(row[8]), row[19] == RUNNING
    workflow = row[11] or str(row[12] or "workflow").rsplit("/", 1)[-1].rsplit(".", 1)[0]
    name = str(row[17] if runs else display.name_of(str(workflow), map(str, required)))
    return Shown(
        org_id=row[0],
        repo_id=row[1],
        repo=str(row[3]),
        sha=str(row[4]),
        mirror=(int(row[5]), str(row[6])),
        run_id=int(row[7]),
        attempt=attempt,
        status=str(row[9]),
        conclusion=row[10],
        name=name,
        created_at=row[13],
        as_of=row[14],
        before=Kept(attempt, name) if row[16] is None else Kept(*row[16:22]),
        ident=row[18] if runs else None,  # one that ended never changes: a new attempt gets a new one
        tries=int(row[22]),
        failure=row[23],
    )


def _followed(row: Sequence[Any], since: datetime) -> Shown:
    """A row of `_OPEN`: a run without news after `since` counts as ended (`Shown.silent`)."""
    one = _shown(row)
    news = max(at for at in (one.before.posted_at, one.as_of) if at is not None)
    return replace(one, on_head=bool(row[24]), silent=not one.ended and news <= since)


def _belongs(connection: Any, found: Sequence[Shown]) -> list[Shown]:
    """The runs without those a start of another head sent to the commit (module docstring, "Which runs")."""
    told: dict[int, str] = {}
    open_ones = [one for one in found if one.conclusion != "success"]
    for at in range(0, len(open_ones), cistatus.TRACED):
        told |= cistatus.named(connection, [(one.run_id, one.seq) for one in open_ones[at : at + cistatus.TRACED]])
    return [one for one in found if told.get(one.run_id, one.sha) == one.sha]


def _late(pool: Any, now: datetime) -> list[Shown]:
    """The late ends of the next `LATE_SCAN` check runs, each under the name of its check run, whose place it takes."""
    params: dict[str, Any] = {"repo": _LATE_AFTER[0][0], "run": _LATE_AFTER[0][1], "limit": LATE_SCAN, "now": now}
    with transaction(pool) as connection:
        last = connection.execute(_WINDOW, params).fetchone()
        rows = connection.execute(_LATE, params).fetchall()
    _LATE_AFTER[0] = store.FIRST if last is None else (last[0], int(last[1]))
    return [replace(one, name=one.before.name, late=True) for one in map(_shown, rows)]


def _read(pool: Any, now: datetime, permitted: Callable[[str, str], bool]) -> tuple[list[Shown], list[Shown]]:
    """The check runs to follow, and the runs without one or with a late end, each once; every page in a transaction of
    its own."""
    since = now - NO_END
    with transaction(pool) as connection:
        repos = [row[0] for row in connection.execute(_REPOS) if permitted(str(row[1]).lower(), str(row[2]))]
        params: dict[str, Any] = {"repos": repos, "now": now, "silent": since, "limit": PAGE}
        rows = connection.execute(_OPEN, params).fetchall()
    followed = [_followed(row, since) for row in rows]
    found = {(one.repo_id, one.run_id): one for one in _late(pool, now)}
    after: tuple[UUID, int] = store.FIRST
    for _ in range(PAGES):
        with transaction(pool) as connection:
            page = connection.execute(_PAGE, {"repo": after[0], "number": after[1], "limit": PAGE}).fetchall()
            params = {
                "repos": [row[0] for row in page],
                "numbers": [row[1] for row in page],
                "policy": inputs.KEY,
                "since": now - RECENT,
                "now": now,
            }
            new = [replace(_shown(row), seq=row[24]) for row in connection.execute(_NEW, params).fetchall()]
            for one in _belongs(connection, new):
                found.setdefault((one.repo_id, one.run_id), one)
        if len(page) < PAGE:
            break
        after = (page[-1][0], int(page[-1][1]))
    return followed, list(found.values())


def _orphan(pool: Any, one: Shown) -> tuple[int, bool] | None:
    """GitHub's ID of the check run an unclear creation made, from the mirror, and whether it ended."""
    params = {"repository": one.mirror[0], "owner": one.mirror[1], "sha": one.sha, "name": one.name}
    params |= {"app": display.app()[0], "repo": one.repo_id, "ended": one.ended}
    params |= {"run": one.run_id, "attempt": one.attempt, "conclusion": one.result}
    with transaction(pool) as connection:
        row = connection.execute(checkrun.ORPHAN, params).fetchone()
    return None if row is None else (int(row[0]), bool(row[1]))


def _store(
    pool: Any, one: Shown, said: Kept, *, tries: int = 0, next_at: datetime | None = None, failure: str | None = None
) -> None:
    params = {
        "repo": one.repo_id,
        "run": one.run_id,
        "org": one.org_id,
        "sha": one.sha,
        "attempt": said.attempt,
        "name": said.name,
        "ident": said.ident,
        "state": said.state,
        "conclusion": said.conclusion,
        "posted": said.posted_at,
        "tries": tries,
        "next": next_at,
        "failure": failure,
    }
    with transaction(pool) as connection:
        connection.execute(_KEEP, params)


def _keep(pool: Any, one: Shown, ident: int | None, outcome: str, now: datetime) -> None:
    """Store what GitHub shows now, or when the failed write is tried again. A creation that says the run goes and may
    have reached GitHub (`UNCLEAR`) is kept as sent, so its check run is followed to the end; any other failed write
    leaves what GitHub shows, and the doubt an earlier creation left (`Shown.lost`)."""
    state = COMPLETED if one.ended else RUNNING
    since = one.before.posted_at if one.runs and state == RUNNING else now
    said = Kept(one.attempt, one.name, ident, state, one.result, since)
    if outcome == DONE:
        _store(pool, one, said, failure=ENDLESS if one.silent else None)
        return
    unclear = outcome.startswith(UNCLEAR)
    if not (unclear and ident is None and not one.ended and one.on_head):
        said = replace(one.before, ident=None) if outcome in GONE and one.runs else one.before
    if one.late:
        said = replace(said, attempt=one.attempt)  # so `_LATE` finds it again also with this failure
    wait = min(RETRY_FIRST * 2 ** min(one.tries, 10), RETRY_MAX)
    failure = one.failure if one.lost and not unclear else outcome
    _store(pool, one, said, tries=one.tries + 1, next_at=now + wait, failure=failure)


def _write(pool: Any, one: Shown, writer: Any, now: datetime) -> str | None:
    """Bring the check run of `one` to the state of its run: the outcome of the write, None where none was needed."""
    if one.lost:
        found = _orphan(pool, one) if one.runs or one.ended else None
        if found is not None:
            ident, said = found
            if said == one.ended:  # it says already what it should
                _keep(pool, one, ident, DONE, now)
                return None
            one = replace(one, ident=ident, before=replace(one.before, ident=ident))
    if one.ident is None and (one.silent or not one.on_head):
        # GitHub shows nothing of the run, and a commit left behind gets no new check run, but for a late end: there
        # GitHub shows the run as cancelled, which is not true (`_LATE` leaves `on_head` as it is)
        _keep(pool, one, None, DONE if one.ended else one.failure or UNCLEAR, now)
        return None
    if one.ident is None:
        _keep(pool, one, None, SENDING, now)
    outcome, made = writer.send(str(one.org_id).lower(), one.repo, one.ident, one.body())
    if outcome != RATE_LIMITED:
        _keep(pool, one, made, outcome, now)
        if outcome != DONE:
            LOG.error("prflow.run_checks repo=%s run=%d head=%s: %s", one.repo, one.run_id, one.sha, outcome)
    elif one.ident is None:
        _store(
            pool, one, one.before, tries=one.tries, failure=one.failure
        )  # nothing was sent, and the run did not fail
    return str(outcome)


@dataclass(frozen=True)
class Stray:
    """A display no row names that still says something goes (`_STRAY`)."""

    ident: int
    org: str
    repo: str
    sha: str
    name: str
    conclusion: str
    said: str
    url: str

    @classmethod
    def of(cls, row: Sequence[Any]) -> Stray:
        ident, org, repo, sha, name, run, ended, said, url = row
        if run is not None:
            url, said = f"https://github.com/{repo}/actions/runs/{run}", WORDS[ended]
        else:
            ended = cistatus.CONCLUSIONS[ended]
        return cls(int(ident), str(org).lower(), str(repo), str(sha), str(name), str(ended), str(said), str(url))

    def body(self, now: datetime) -> dict[str, Any]:
        """Its end as GitHub gets it (`display.refusal` holds the form)."""
        output = {"title": self.said, "summary": f"Another entry of this name shows it: {self.url}"}
        found = {"name": self.name, "head_sha": self.sha, "status": COMPLETED, "conclusion": self.conclusion}
        return {**found, "details_url": self.url, "completed_at": stamp(now), "output": output}


def _strays(pool: Any, now: datetime) -> tuple[list[tuple[Stray, tuple[datetime, int]]], tuple[datetime, int]]:
    """The strays among the next check runs (`_SCANNED`), each with its own position, and the position after all of
    these check runs: the start again behind the last one."""
    for ident in [ident for ident, again in _TRIED.items() if again <= now]:
        del _TRIED[ident]
    at, after = _SCANNED[0]
    params = {"app": display.app()[0], "light": cistatus.CONTEXT, "own": display.OWN_PREFIX, "scan": SCAN}
    params |= {"at": at, "after": after, "settled": now - SETTLED, "tried": list(_TRIED)}
    with transaction(pool) as connection:
        rows = connection.execute(_STRAY, params).fetchall()
    more = bool(rows) and int(rows[0][2]) == SCAN
    found = [(Stray.of(row[4:]), (row[3], int(row[4]))) for row in rows if row[4] is not None]
    return found, (rows[0][0], int(rows[0][1])) if more else _START


def _place(one: Shown) -> tuple[bool, bool]:
    """The place of a write in a pass (module docstring, "What it costs")."""
    return not (one.runs and one.ended), one.ended


def _close(
    pool: Any, now: datetime, writer: Any, budget: live.Pace, permitted: Callable[[str, str], bool]
) -> dict[str, int]:
    """End the strays with what is left of the budget. A pass that stops early goes on after the last one it dealt with:
    else the first ones of many that stay would take the whole budget again each time `TRIED_FOR` is over."""
    counted: dict[str, int] = {}
    found, position = _strays(pool, now)
    for one, place in found:
        if permitted(one.org, one.repo):
            if not budget.room(now, live.ENTRY_KEEP):
                break  # the next pass begins with this one
            outcome, _ = writer.send(one.org, one.repo, one.ident, one.body(now))
            budget.spend(1)
            counted[outcome] = counted.get(outcome, 0) + 1
            if outcome == RATE_LIMITED:
                budget.hold(now + live.HOLD)
                break  # and with this one, which GitHub did not take
            _TRIED[one.ident] = now + TRIED_FOR
        _SCANNED[0] = place
    else:
        _SCANNED[0] = position
    return counted


def run_pass(pool: Any, now: datetime, writer: Any, pace: live.Pace | None = None) -> dict[str, int]:
    """One pass (module docstring): the count of each outcome of a write, `later` for the check runs `pace` had no room
    for (None: a fresh one), `rebuilding` while the mirror is."""
    if not (writer.available() and writer.known()):
        return {}
    with transaction(pool) as connection:
        position = connection.execute(ci.POSITION).fetchone()
    if position is None or position[0]:
        return {"rebuilding": 1}

    def permitted(org: str, repo: str) -> bool:
        return org in writer.organizations() and bool(writer.permits(org, repo))

    followed, new = _read(pool, now, permitted)
    due = sorted((one for one in (*followed, *new) if permitted(str(one.org_id).lower(), one.repo)), key=_place)
    counted: dict[str, int] = {}
    budget = live.Pace() if pace is None else pace
    for index, one in enumerate(due):
        if not budget.room(now, live.ENTRY_KEEP):
            counted["later"] = len(due) - index
            break
        outcome = _write(pool, one, writer, now)
        if outcome is None:
            continue
        budget.spend(1)
        counted[outcome] = counted.get(outcome, 0) + 1
        if outcome == RATE_LIMITED:
            budget.hold(now + live.HOLD)
            break  # nothing else gets through now; a later pass tries again
    else:
        for outcome, count in _close(pool, now, writer, budget, permitted).items():
            counted[outcome] = counted.get(outcome, 0) + count
    if counted:
        LOG.info("prflow.run_checks %s", " ".join(f"{name}={count}" for name, count in sorted(counted.items())))
    return counted


WRITER: list[Any] = [CheckWriter()]
"""The job's writer (tests set a double)."""


def sweep(context: Any) -> dict[str, int]:
    """The job: one pass where the hub keeps the mirror of the runs."""
    if not ci.enabled_in(context.config.features):
        return {}
    return run_pass(context.pool, context.clock(), WRITER[0], live.PACE[0])


JOBS = (Job("prflow.run_checks", INTERVAL_SECONDS, sweep),)
