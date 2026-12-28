"""Every dispatched workflow run shows on the page of its pull request as a run that is running (ADR-3794).

GitHub lists no check run of a run started by `workflow_dispatch` in a pull request's checks (ADR-2111). The job
`prflow.run_checks` makes one check run of the App `dfx-agent` for such a run instead: `in_progress` while it goes,
which GitHub draws with the turning symbol, and the run's own conclusion at its end, linked to the run.

**Which runs.** Every run of the event `workflow_dispatch` whose commit is the head of an open pull request of a listed,
coordinated core repository the App may write (`Coordination.permits`): of the hub, a gate, a session or a person, of
every workflow the repository has, by no list in the code. The runs are those of the hub's mirror of GitHub's
`workflow_run` deliveries (`hub.gh_workflow_run`, ADR-2032), so nothing polls GitHub. A run that GitHub skipped, and one
whose newest delivery is older than `RECENT`, gets none.

**What it costs.** Two writes a run: one when it starts and one when it ends. A queued run has none, since that would be
a third; one that ended before the hub saw it start gets the one write with its result. A run repeated while its check
run still says that it runs keeps that check run; one repeated after its end gets a new one, since a check run that
ended never changes back. One pass sends at most `POSTS`, starts first, so that together with the entry of the light
checks (`cistatus.POSTS`) the hub stays below GitHub's secondary limit of 80 content-creating requests a minute.

**Nothing runs for ever.** A check run that says that its run goes is followed until it ends (`_OPEN`), also after the
pull request was pushed over, merged or closed. The end comes from the mirror. A run whose end never arrived is read at
GitHub `ASK_FIRST` after its start and then at doubled intervals up to `ASK_MAX`, at most `ASKS` a pass, through the
hub's central read client: its real state closes the check run, and a run GitHub has no more ends `cancelled`. A
creation without a usable answer is followed by its name in the mirror (`checkrun.ORPHAN`).

**A display, never a verdict** (`agent_hub.dfx_app.display`). The name is the workflow's own, as GitHub shows it; one
that a gate or the repository's trusted lifecycle reads as a verdict gets `run of` before it (`display.name_of`), and
every reader of the checks of a head leaves these check runs out. The run itself is judged by its own check runs.

A failed write is tried again after `RETRY_FIRST`, doubled up to `RETRY_MAX`; GitHub's rate limit ends the pass. All of
it runs in the job, outside every transaction and every request of the Agent API (ADR-1191). While the mirror is rebuilt
the pass does nothing; a development or staging hub has no provider and does nothing either.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub import github_access
from agent_hub.automerge.rules.read import is_holding
from agent_hub.coordinator.writes import RATE_LIMITED
from agent_hub.db.pool import transaction
from agent_hub.dfx_app import display
from agent_hub.ghmirror import ci
from agent_hub.jobs import Job
from agent_hub.mergepolicy import inputs
from agent_hub.pulls.github_app import GitHubAppError

from . import checkrun, store
from .checkrun import DONE, GONE, UNCLEAR, CheckWriter, stamp

LOG = logging.getLogger("agent_hub.prflow")
INTERVAL_SECONDS = 15.0
PAGE = 100
"""The open pull requests, and the check runs followed, one statement reads at most."""
PAGES = 50
"""The pages one pass reads at most."""
POSTS = 4
"""The check runs one pass writes at most: 16 a minute beside the 60 of `cistatus`."""
ASKS = 2
"""The runs one pass reads at GitHub at most."""
RECENT = timedelta(hours=24)
"""How old the newest delivery of a run may be that gets its first check run."""
ASK_FIRST = timedelta(hours=1)
"""How long after its start a run is read at GitHub for the first time: longer than all but the longest suites."""
ASK_MAX = timedelta(days=4)
"""The longest time between two such reads. GitHub ends every run after 35 days, so it is read about ten times."""
RETRY_FIRST = timedelta(seconds=30)
RETRY_MAX = timedelta(minutes=15)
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
_KEPT = (
    "d.attempt, d.name, d.check_run_id, d.state, COALESCE(d.tries, 0), d.next_at, d.failure, COALESCE(d.asks, 0),"
    " d.ask_at"
)
_PAGE = (
    "SELECT p.repo_id, p.number FROM hub.core_pull p WHERE p.state = 'open'"
    " AND (p.repo_id, p.number) > (%(repo)s, %(number)s) ORDER BY p.repo_id, p.number LIMIT %(limit)s"
)
"""The open pull requests after a position, by the partial index `core_pull_open_number`."""
_NEW = (
    "SELECT p.org_id, p.repo_id, p.number, r.full_name, p.head_sha, m.id, m.owner, w.id, w.attempt, w.status,"
    " w.conclusion, w.workflow_name, w.workflow_file, w.created_at, w.as_of,"
    " f.facts -> %(policy)s -> 'config' -> 'lifecycle' -> 'required_checks', " + _KEPT + ""
    " FROM unnest(%(repos)s::uuid[], %(numbers)s::integer[]) AS h(repo_id, number)"
    " JOIN hub.core_pull p ON p.repo_id = h.repo_id AND p.number = h.number JOIN hub.core_repo r ON r.id = p.repo_id"
    + _MIRRORED
    + " JOIN LATERAL (SELECT DISTINCT ON (x.id) x.* FROM hub.gh_workflow_run x WHERE x.repository_id = m.id"
    "   AND x.head_sha = p.head_sha AND x.owner = m.owner ORDER BY x.id, x.attempt DESC) w"
    "   ON w.event = 'workflow_dispatch' AND w.status IN ('in_progress', 'completed') AND w.as_of > %(since)s"
    "   AND w.conclusion IS DISTINCT FROM 'skipped'"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " LEFT JOIN hub.core_run_check d ON d.repo_id = p.repo_id AND d.run_id = w.id"
    " WHERE p.state = 'open' AND r.unlisted_at IS NULL AND r.coordinated AND r.full_name IS NOT NULL"
    " AND d.state IS DISTINCT FROM 'in_progress' AND (d.state IS NULL OR d.attempt < w.attempt)"
    " AND (d.next_at IS NULL OR d.next_at <= %(now)s) ORDER BY w.as_of, w.id"
)
"""The dispatched runs on the heads of a page of pull requests that have no check run yet, or one of an earlier attempt
that ended: each run at its newest attempt (`gh_workflow_run_head`)."""
_OPEN = (
    "SELECT d.org_id, d.repo_id, NULL, r.full_name, d.head_sha, m.id, m.owner, d.run_id,"
    " COALESCE(w.attempt, d.attempt), COALESCE(w.status, 'in_progress'), w.conclusion, NULL, NULL,"
    " w.created_at, w.as_of, NULL, " + _KEPT + ","
    " EXISTS (SELECT 1 FROM hub.core_pull p WHERE p.repo_id = d.repo_id AND p.head_sha = d.head_sha"
    "   AND p.state = 'open')"
    " FROM hub.core_run_check d JOIN hub.core_repo r ON r.id = d.repo_id" + _MIRRORED + ""
    " LEFT JOIN LATERAL (SELECT x.* FROM hub.gh_workflow_run x WHERE x.id = d.run_id AND x.owner = m.owner"
    "   ORDER BY x.attempt DESC LIMIT 1) w ON true"
    " WHERE d.state = 'in_progress' AND (w.status = 'completed' OR d.ask_at <= %(now)s OR d.check_run_id IS NULL)"
    " AND (d.next_at IS NULL OR d.next_at <= %(now)s) ORDER BY d.posted_at LIMIT %(limit)s"
)
"""The check runs that say their run goes (the partial index `core_run_check_open`) and have something to do: the run
ended, its real state is due to be read, or the check run's ID is not known. The last column: whether the commit is
still the head of an open pull request."""
_SENT = (
    "INSERT INTO hub.core_run_check AS d (repo_id, run_id, org_id, head_sha, attempt, name, check_run_id, state,"
    " conclusion, posted_at, ask_at, asks, tries, next_at, failure)"
    " VALUES (%(repo)s, %(run)s, %(org)s, %(sha)s, %(attempt)s, %(name)s, %(ident)s, %(state)s, %(conclusion)s,"
    " %(now)s, %(ask)s, 0, %(tries)s, %(next)s, %(failure)s) ON CONFLICT (repo_id, run_id) DO UPDATE SET"
    " head_sha = EXCLUDED.head_sha, attempt = EXCLUDED.attempt, name = EXCLUDED.name,"
    " check_run_id = EXCLUDED.check_run_id, state = EXCLUDED.state, conclusion = EXCLUDED.conclusion,"
    " posted_at = EXCLUDED.posted_at, ask_at = EXCLUDED.ask_at, asks = 0, tries = EXCLUDED.tries,"
    " next_at = EXCLUDED.next_at, failure = EXCLUDED.failure"
)
"""A write GitHub took, or may have taken."""
_FAILED = (
    "INSERT INTO hub.core_run_check AS d (repo_id, run_id, org_id, head_sha, attempt, name, check_run_id, tries,"
    " next_at, failure) VALUES (%(repo)s, %(run)s, %(org)s, %(sha)s, %(attempt)s, %(name)s, NULL, %(tries)s, %(next)s,"
    " %(failure)s) ON CONFLICT (repo_id, run_id) DO UPDATE SET"
    " check_run_id = CASE WHEN %(gone)s THEN NULL ELSE d.check_run_id END, tries = EXCLUDED.tries,"
    " next_at = EXCLUDED.next_at, failure = EXCLUDED.failure"
)
"""A write GitHub did not take: what it shows stays, but for a check run it changes no more (`checkrun.GONE`)."""
_ASKED = "UPDATE hub.core_run_check SET asks = asks + 1, ask_at = %s WHERE repo_id = %s AND run_id = %s"
STATEMENTS = (_PAGE, _NEW, _OPEN, _SENT, _FAILED, _ASKED, checkrun.ORPHAN)
"""`tests/platform/hub/prflow/test_runchecks_timing.py` times each."""


@dataclass(frozen=True)
class Shown:
    """A run with what its check run says now (`check_run_id` to `asks`, of `hub.core_run_check`)."""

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
    ident: int | None = None
    kept: str | None = None
    """The state sent last, None before the first write."""
    tries: int = 0
    failure: str | None = None
    asks: int = 0
    ask_at: datetime | None = None
    on_head: bool = True
    """The commit is the head of an open pull request."""

    @property
    def ended(self) -> bool:
        return self.status == COMPLETED

    @property
    def result(self) -> str | None:
        """The conclusion the check run gets, None while the run goes."""
        if not self.ended:
            return None
        found = self.conclusion or ""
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
            said = WORDS[self.result]
            found["conclusion"] = self.result
            if self.as_of is not None:
                found["completed_at"] = stamp(self.as_of)
        started = self.created_at if self.ended else self.as_of
        if self.ident is None and started is not None:
            found["started_at"] = stamp(started)
        found["output"] = {"title": said, "summary": f"The run on GitHub Actions: {url}"}
        return found


def _shown(row: Sequence[Any]) -> Shown:
    """A row of `_NEW` or `_OPEN`. A run whose check run says that it goes keeps the name it has."""
    required = [name for names in row[15].values() for name in names] if isinstance(row[15], Mapping) else []
    held, kept = row[17], row[19]
    workflow = row[11] or str(row[12] or "workflow").rsplit("/", 1)[-1].rsplit(".", 1)[0]
    name = held if kept == RUNNING else display.name_of(str(workflow), map(str, required))
    return Shown(
        org_id=row[0],
        repo_id=row[1],
        repo=str(row[3]),
        sha=str(row[4]),
        mirror=(int(row[5]), str(row[6])),
        run_id=int(row[7]),
        attempt=int(row[8]),
        status=str(row[9]),
        conclusion=row[10],
        name=str(name),
        created_at=row[13],
        as_of=row[14],
        ident=row[18] if kept == RUNNING else None,  # one that ended never changes: a new attempt gets a new one
        kept=kept,
        tries=int(row[20]),
        failure=row[22],
        asks=int(row[23]),
        ask_at=row[24],
        on_head=len(row) < 26 or bool(row[25]),
    )


def _read(pool: Any, now: datetime) -> tuple[list[Shown], list[Shown]]:
    """The check runs to follow, and the runs without one, each once; every page in a transaction of its own."""
    with transaction(pool) as connection:
        followed = [_shown(row) for row in connection.execute(_OPEN, {"now": now, "limit": PAGE})]
    found: dict[tuple[UUID, int], Shown] = {}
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
            for row in connection.execute(_NEW, params):
                one = _shown(row)
                found.setdefault((one.repo_id, one.run_id), one)
        if len(page) < PAGE:
            break
        after = (page[-1][0], int(page[-1][1]))
    return followed, list(found.values())


def _orphan(pool: Any, one: Shown) -> int | None:
    """GitHub's ID of the check run an unclear creation made, from the mirror."""
    params = {"repository": one.mirror[0], "owner": one.mirror[1], "sha": one.sha, "name": one.name}
    params |= {"app": display.app()[0], "repo": one.repo_id, "ended": one.kept != RUNNING}
    with transaction(pool) as connection:
        row = connection.execute(checkrun.ORPHAN, params).fetchone()
    return None if row is None else int(row[0])


def _keep(pool: Any, one: Shown, ident: int | None, outcome: str, now: datetime) -> None:
    """Store what GitHub shows now, or when the failed write is tried again. An unclear creation that says the run goes
    is kept as sent, so its check run is followed to the end; any other failed write leaves what GitHub shows."""
    failed = outcome != DONE
    wait = min(RETRY_FIRST * 2 ** min(one.tries, 10), RETRY_MAX)
    params = {
        "repo": one.repo_id,
        "run": one.run_id,
        "org": one.org_id,
        "sha": one.sha,
        "attempt": one.attempt,
        "name": one.name,
        "ident": ident,
        "gone": outcome in GONE,
        "state": COMPLETED if one.ended else RUNNING,
        "conclusion": one.result,
        "now": now,
        "ask": None if one.ended else now + ASK_FIRST,
        "tries": one.tries + 1 if failed else 0,
        "next": now + wait if failed else None,
        "failure": outcome if failed else None,
    }
    unclear = outcome.startswith(UNCLEAR) and ident is None and not one.ended and one.on_head
    taken = not failed or unclear
    with transaction(pool) as connection:
        connection.execute(_SENT if taken else _FAILED, params)


def _write(pool: Any, one: Shown, writer: Any, now: datetime) -> str | None:
    """Bring the check run of `one` to the state of its run: the outcome of the write, None where none was needed."""
    if one.lost:
        ident = None if one.kept != RUNNING and not one.ended else _orphan(pool, one)
        if ident is not None:
            if one.ended != (one.kept == RUNNING):  # it says already what it should
                _keep(pool, one, ident, DONE, now)
                return None
            one = replace(one, ident=ident)
    if one.ident is None and not one.on_head:
        # GitHub shows nothing of the run, and a commit left behind gets no new check run
        _keep(pool, one, None, DONE if one.ended else one.failure or UNCLEAR, now)
        return None
    outcome, made = writer.send(str(one.org_id).lower(), one.repo, one.ident, one.body())
    if outcome != RATE_LIMITED:
        _keep(pool, one, made, outcome, now)
        if outcome != DONE:
            LOG.error("prflow.run_checks repo=%s run=%d head=%s: %s", one.repo, one.run_id, one.sha, outcome)
    return str(outcome)


Ask = Callable[[str, int], tuple[str, str | None]]
"""Reads the real state of a run at GitHub: its status and conclusion; `GitHubAppError` when that does not read."""


def _asked(pool: Any, one: Shown, ask: Ask, now: datetime) -> Shown | None:
    """`one` with its real state where the run has ended, None while it goes; `GitHubAppError` for a hold of GitHub's
    rate limit. The next question follows after twice the time, also after a read that failed."""
    try:
        status, conclusion = ask(one.repo, one.run_id)
    except GitHubAppError as error:
        if is_holding(error):
            raise
        LOG.warning("prflow.run_checks repo=%s run=%d: its state was not read (%s)", one.repo, one.run_id, error.code)
        status, conclusion = RUNNING, None
    if status == COMPLETED:
        return replace(one, status=COMPLETED, conclusion=conclusion, as_of=None)
    later = now + min(ASK_FIRST * 2 ** min(one.asks + 1, 10), ASK_MAX)
    with transaction(pool) as connection:
        connection.execute(_ASKED, (later, one.repo_id, one.run_id))
    return None


def _real(pool: Any, followed: Sequence[Shown], ask: Ask | None, now: datetime) -> list[Shown]:
    """The followed check runs that need a write, those whose end never arrived with the state GitHub names."""
    due: list[Shown] = []
    asks = ASKS if ask is not None else 0
    for one in followed:
        if one.ended or one.ask_at is None or one.ask_at > now:
            due.append(one)
            continue
        if asks == 0 or ask is None:
            continue
        asks -= 1
        try:
            found = _asked(pool, one, ask, now)
        except GitHubAppError:
            asks = 0  # nothing is read while GitHub's rate limit holds; the next pass asks again
            continue
        if found is not None:
            due.append(found)
    return due


def run_pass(pool: Any, now: datetime, writer: Any, ask: Ask | None) -> dict[str, int]:
    """One pass (module docstring): the count of each outcome of a write, `later` for the check runs beyond `POSTS`,
    `rebuilding` while the mirror is; `ask` reads a run at GitHub, None while no read may be spent."""
    if not (writer.available() and writer.known()):
        return {}
    with transaction(pool) as connection:
        position = connection.execute(ci.POSITION).fetchone()
    if position is None or position[0]:
        return {"rebuilding": 1}

    def permitted(one: Shown) -> bool:
        org = str(one.org_id).lower()
        return org in writer.organizations() and bool(writer.permits(org, one.repo))

    followed, new = _read(pool, now)
    due = _real(pool, [one for one in followed if permitted(one)], ask, now) + [one for one in new if permitted(one)]
    # what starts first, then what ends, then the results of runs that were never shown
    due.sort(key=lambda one: (one.ended, one.kept != RUNNING))
    counted: dict[str, int] = {}
    sent = 0
    for index, one in enumerate(due):
        if sent == POSTS:
            counted["later"] = len(due) - index
            break
        outcome = _write(pool, one, writer, now)
        if outcome is None:
            continue
        sent += 1
        counted[outcome] = counted.get(outcome, 0) + 1
        if outcome == RATE_LIMITED:
            break  # nothing else gets through now; the next pass tries again
    if counted:
        LOG.info("prflow.run_checks %s", " ".join(f"{name}={count}" for name, count in sorted(counted.items())))
    return counted


async def state_of(app: Any, repo: str, run: int) -> tuple[str, str | None]:
    """The run's status and conclusion as GitHub's REST API answers them now; a run it has no more is `cancelled`."""
    try:
        answer = await app.rest(f"/repos/{repo}/actions/runs/{run}", keep=False)
    except GitHubAppError as error:
        if error.code == "not_found":
            return COMPLETED, CANCELLED
        raise
    found = answer.data if isinstance(answer.data, dict) else {}
    conclusion = found.get("conclusion")
    if not isinstance(found.get("status"), str):
        raise GitHubAppError("invalid_answer")
    return found["status"], conclusion if isinstance(conclusion, str) else None


@dataclass
class _Process:
    """The job's own event loop, on which its read client runs."""

    loop: asyncio.AbstractEventLoop = field(default_factory=asyncio.new_event_loop)


PROCESS = _Process()


def _ask_of(app: Any, now: datetime) -> Ask | None:
    """The read of a run through the hub's central client, None without one and while its budget is below the slow mark
    (`RateGuard.state`), which leaves the rest to the pull reader (ADR-1137 section 3)."""
    if app is None or app.guard.state(now.timestamp()) != "ok":
        return None
    return lambda repo, run: PROCESS.loop.run_until_complete(state_of(app, repo, run))


WRITER: list[Any] = [CheckWriter()]
"""The job's writer (tests set a double)."""


def sweep(context: Any) -> dict[str, int]:
    """The job: one pass where the hub keeps the mirror of the runs."""
    if not ci.enabled_in(context.config.features):
        return {}
    now = context.clock()
    return run_pass(context.pool, now, WRITER[0], _ask_of(github_access.client_of(context), now))


JOBS = (Job("prflow.run_checks", INTERVAL_SECONDS, sweep),)
