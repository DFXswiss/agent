"""What every build of merge facts cost and why it ran (`agent_hub.automerge.buildhours`, ADR-2939 "What a build cost
and why it ran"): the labels of a build, its own requests among those of the hub, and the hours the job writes.

The scene is the one of `test_hubfacts_unchanged`; `Counted` also tells the hub's counter of requests (`github_calls`)
what the reader's client tells it. Red before: the hub counted its requests per job and endpoint, never per build."""

from __future__ import annotations

import asyncio
import contextvars
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import uuid4

import httpx
import psycopg
import pytest

from agent_hub import github_calls
from agent_hub.automerge import buildhours, hubfacts, jobs, mirrored
from agent_hub.deliveryledger import ledger
from agent_hub.http import timing
from agent_hub.pulls import jobs as pull_jobs
from agent_hub.pulls.github_app import GitHubAppError, RestAnswer
from agent_hub.pulls.told import TOLD
from tests.platform.hub.automerge import test_hubfacts_unchanged as again
from tests.platform.hub.automerge import test_mirrored as proofs
from tests.platform.hub.automerge.test_hubfacts_requests import NUMBER, PULL, Desk, GitHub, stored
from tests.platform.hub.automerge.test_mirrored import STATES, Scene, State, gap
from tests.platform.hub.ghmirror import test_checks as checks

__all__ = ["stored"]
NOTHING = (buildhours.NONE, buildhours.OFF, "")
ALL_OF_THE_LEDGER = "comments,reviews,timeline,flows"


@pytest.fixture(autouse=True)
def fresh_memory() -> None:
    TOLD.clear()
    hubfacts.reset()


class Counted(GitHub):
    """GitHub's double whose client counts each request in the hub's counter, as the reader's does."""

    async def rest(self, path: str, params: Any = None, *, keep: bool = True) -> RestAnswer:
        counted = len(self.counted)
        try:
            return await super().rest(path, params, keep=keep)
        finally:
            request = httpx.Request(
                "GET", f"https://api.github.test{path}", extensions=github_calls.identified("app:7")
            )
            status = "ok" if len(self.counted) > counted else "not_modified"
            github_calls.CALLS.count(github_calls.READER, request, status)


class Lane(again.Lane):
    def __init__(self, scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(scene, monkeypatch)
        self.github = Counted(scene.state.world())
        monkeypatch.setattr(github_calls, "CALLS", github_calls.Calls())

    def reviewed(self) -> None:
        self.scene.reader(review1_on_head=True, review1_result="no_defect")

    def row(self) -> tuple[buildhours.Key, buildhours.Counts]:
        """The one build since the last look."""
        [found] = buildhours.BUILDS.drain().items()
        return found

    def callers(self) -> set[str]:
        return {key[2] for key in github_calls.CALLS.snapshot()}


@pytest.fixture
def lane(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> Lane:
    return Lane(Scene(stored, monkeypatch, STATES["reviewed"]), monkeypatch)


# ------------------------------------------------------------------------------------------------ the requests


@pytest.mark.parametrize(("told", "job"), [(False, buildhours.READ), (True, buildhours.READY)])
def test_a_build_counts_its_own_requests_under_its_trigger(lane: Lane, told: bool, job: str) -> None:
    lane.reviewed()
    lane.due()
    with timing.attributed(job):
        sent = lane.build(told=told)
        spent = len(lane.github.spent())
        # the ledger looked up to now, so not beyond the change of this second
        proof = (buildhours.PART, buildhours.BEHIND, ALL_OF_THE_LEDGER)
        assert lane.row() == ((job, buildhours.MOVED, *proof, buildhours.KEPT), (1, sent, spent, sent - spent))
        assert sent == spent > 0  # nothing is known yet
        assert lane.callers() == {f"job {job}.moved"}
        lane.scene.healthy()
        lane.changed()
        sent = lane.build(told=told)
        spent = len(lane.github.spent())
    key, counts = lane.row()
    assert key == (job, buildhours.CHANGED, buildhours.WHOLE, "", "", buildhours.KEPT)
    assert counts == (1, sent, spent, sent - spent)
    assert sent > spent
    assert lane.callers() == {f"job {job}.moved", f"job {job}.changed"}


def test_a_renewal_counts_without_a_request(lane: Lane) -> None:
    lane.ready()
    buildhours.BUILDS.clear()
    lane.due()
    assert lane.build() == 0
    [((_job, trigger, *_proof, outcome), counts)] = [lane.row()]
    assert (trigger, outcome, counts) == (buildhours.CHANGED, buildhours.RENEWED, (1, 0, 0, 0))


def test_requests_beside_each_other_count_for_the_build_that_sent_them() -> None:
    """Two builds of one pass, one on another thread as the DFX App's client sends: each has its own requests. A
    request with the App's own JWT spends another limit; a refused and an unanswered one are in the sum alone."""
    calls = github_calls.Calls()

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/o/n/late":
            raise httpx.ConnectTimeout("late")
        status = {"/repos/o/n/pulls": 304, "/repos/o/n/issues": 403}.get(request.url.path, 200)
        return httpx.Response(status, headers={"retry-after": "9"} if status == 403 else {})

    def send(*paths: str) -> None:
        with github_calls.counted(
            httpx.Client(transport=httpx.MockTransport(answer)), github_calls.READER, calls=calls
        ) as client:
            for path in paths:
                try:
                    client.get(f"https://api.github.test{path}")
                except httpx.ConnectTimeout:
                    continue

    async def one(trigger: str, *paths: str) -> None:
        with buildhours.measured(buildhours.READY, trigger):
            await asyncio.sleep(0)
            run = contextvars.copy_context().run
            await asyncio.get_running_loop().run_in_executor(None, run, send, *paths)
            buildhours.ended(buildhours.KEPT)

    async def both() -> None:
        await asyncio.gather(
            one(buildhours.AGED, "/repos/o/n", "/repos/o/n/pulls", "/app"),
            one(buildhours.ASKED, "/repos/o/n", "/repos/o/n/issues", "/repos/o/n/late"),
        )

    with timing.attributed("pulls.ready"):
        asyncio.run(both())
        send("/repos/o/n")
    found = {key[1]: counts for key, counts in buildhours.BUILDS.drain().items()}
    assert found == {buildhours.AGED: (1, 2, 1, 1), buildhours.ASKED: (1, 3, 1, 0)}
    kinds = {github_calls.kind_of(key[2]) for key in calls.snapshot()}
    assert kinds == {"hub.pulls.ready", "hub.pulls.ready.aged", "hub.pulls.ready.asked"}


def test_a_request_without_an_owner_or_of_the_api_names_no_build() -> None:
    with buildhours.measured(buildhours.READ, buildhours.AGED):
        assert github_calls.caller() == github_calls.NO_CALLER
        token = timing.CURRENT.set(timing.Owner("GET", "/v1/x"))
        try:
            assert github_calls.caller() == "request GET /v1/x"
        finally:
            timing.CURRENT.reset(token)


# ------------------------------------------------------------------------------------------------ the trigger


def due(lane: Lane, **more: Any) -> list[str]:
    with lane.stored.desk.hub.pool.connection() as connection:
        return [item.trigger for item in hubfacts.due(connection, lane.scene.clock(), **more)]


def failed(lane: Lane) -> None:
    """The build of a new head failed, which keeps the facts of the old one."""
    lane.scene.execute("UPDATE hub.core_pull_facts SET failure = 'unavailable', head_sha = repeat('e', 40)")
    lane.scene.clock.advance(hubfacts.FAILED_RETRY_S + 1)


def aged(lane: Lane) -> None:
    lane.scene.clock.advance(hubfacts.RENEW_S + 1)


def forgotten(lane: Lane) -> None:
    """The kept facts are no longer those of this pull request (the hub's writer may delete none)."""
    lane.scene.execute("UPDATE hub.core_pull_facts SET number = number + 1")


FINE = {"on_head": True, "result": "no_defect"}


def aged_and_changed(lane: Lane) -> None:
    aged(lane)
    lane.changed()


Change = Callable[[Lane], object]
TRIGGERS: dict[str, tuple[Change, bool, bool, str]] = {
    # what happened since the kept build, whether it is a renewal's turn, whether it is asked for once more
    "a new head": (lambda lane: lane.scene.reader(head_sha="e" * 40), False, False, buildhours.MOVED),
    "never built": (forgotten, False, False, buildhours.MOVED),
    "a change": (lambda lane: lane.changed(), False, False, buildhours.CHANGED),
    "a change on a renewal's turn": (aged_and_changed, True, False, buildhours.CHANGED),
    "a change asked for": (lambda lane: lane.changed(), False, True, buildhours.CHANGED),
    "aged": (aged, False, False, buildhours.AGED),
    "aged on a renewal's turn": (aged, True, False, buildhours.RENEWAL),
    "a failure": (failed, False, False, buildhours.RETRY),
    "a failure asked for": (failed, False, True, buildhours.ASKED),
    "asked for": (lambda lane: None, False, True, buildhours.ASKED),
}


@pytest.mark.parametrize("name", TRIGGERS)
def test_the_trigger_says_why_the_pull_request_is_due(lane: Lane, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    change, renew, asked, trigger = TRIGGERS[name]
    both = {f"review{run}_{column}": value for run in (1, 2) for column, value in FINE.items()}
    lane.scene.reader(**both)
    lane.due()
    lane.build()
    monkeypatch.setattr(hubfacts, "REBUILD_UNMERGEABLE_S", hubfacts.REBUILD_S)
    change(lane)
    key = (lane.stored.repo, NUMBER)
    more: dict[str, Any] = {"told": [key], "asked": [key]} if asked else {}
    assert due(lane, renew=renew, **more) == [trigger]


# ------------------------------------------------------------------------------------------------ what the mirror gave


def before_the_opening(scene: Scene) -> None:
    gap(scene, "check_run", closed_by="expired", minute=-1)


def behind_and_lost_before(scene: Scene) -> None:
    scene.healthy(ahead=0)
    before_the_opening(scene)


def behind_and_lost(scene: Scene) -> None:
    behind_and_lost_before(scene)
    gap(scene, "status", closed_by="expired")


Told = Callable[[Scene], object]
GAVE: dict[str, tuple[Told, str, str, str]] = {
    "whole": (lambda scene: None, buildhours.WHOLE, "", ""),
    "not reconciled": (proofs.UNPROVEN["not-reconciled"], buildhours.NONE, buildhours.NOT_RECONCILED, ""),
    "never reconciled": (
        lambda scene: scene.execute("UPDATE hub.core_repo SET reconciled_at = NULL"),
        buildhours.NONE, buildhours.NOT_RECONCILED, "",
    ),
    "not read": (proofs.UNPROVEN["reader-failed"], buildhours.NONE, buildhours.UNREAD, ""),
    "closed": (proofs.UNPROVEN["closed"], buildhours.NONE, buildhours.NO_ROW, ""),
    "gone": (lambda scene: setattr(scene.stored, "repo", uuid4()), buildhours.NONE, buildhours.NO_ROW, ""),
    "a repository without its id": (
        lambda scene: scene.execute("UPDATE hub.core_repo SET github_id = NULL"),
        buildhours.NONE, buildhours.NO_ROW, "",
    ),
    "not mirrored": (
        lambda scene: scene.execute("UPDATE hub.core_repo SET github_id = github_id + 1"),
        buildhours.NONE, buildhours.NO_ROW, "",
    ),
    "a rebuild": (proofs.UNPROVEN["a-rebuild"], buildhours.NONE, buildhours.REBUILD, ""),
    "a gap": (proofs.UNPROVEN["a-lost-review"], buildhours.NONE, buildhours.GAP, ""),
    "not compared": (proofs.UNPROVEN["not-compared"], buildhours.NONE, buildhours.GAP, ""),
    "a late delivery": (proofs.UNPROVEN["a-later-change"], buildhours.NONE, buildhours.LATE, ""),
    "another base": (proofs.UNPROVEN["another-base"], buildhours.NONE, buildhours.DISAGREE, ""),
    "waiting": (proofs.waiting, buildhours.NONE, buildhours.PROJECTING, ""),
    "a lost delivery": (
        proofs.LOST["a review the route refused"], buildhours.PART, buildhours.LOST, ALL_OF_THE_LEDGER,
    ),
    "a pause": (proofs.LOST["a pause beyond GitHub's list"], buildhours.PART, buildhours.UNLISTED, ALL_OF_THE_LEDGER),
    "a late floor": (
        proofs.LOST["a list compared only since later"], buildhours.PART, buildhours.FLOOR, ALL_OF_THE_LEDGER,
    ),
    "behind": (
        lambda scene: scene.healthy(ahead=mirrored.PROVEN_S - 1), buildhours.PART, buildhours.BEHIND, ALL_OF_THE_LEDGER,
    ),
    "a loss before what passes": (
        behind_and_lost,
        buildhours.PART, buildhours.LOST, "comments,reviews,timeline,head,flows",
    ),
    "a check lost before the opening before what passes": (
        behind_and_lost_before,
        buildhours.PART, buildhours.LOST, "comments,reviews,timeline,head,flows",
    ),
    "a check lost before the opening": (before_the_opening, buildhours.PART, buildhours.LOST, "head,flows"),
    "more comments": (lambda scene: scene.reader(comments=9), buildhours.PART, buildhours.ROWS, "comments"),
    "other checks": (lambda scene: scene.reader(ci="failure"), buildhours.PART, buildhours.ROWS, "head"),
}  # fmt: skip


@pytest.mark.parametrize("name", GAVE)
def test_the_proof_names_what_the_mirror_gave_and_the_first_reason_for_no_more(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    change, mirror, reason, missing = GAVE[name]
    scene = Scene(stored, monkeypatch, STATES["reviewed"])
    monkeypatch.setattr(hubfacts, "PROJECTED_S", 0.0)
    change(scene)
    assert proof_of(scene) == (mirror, reason, missing)


def proof_of(scene: Scene) -> tuple[str, str, str]:
    with buildhours.measured(buildhours.READ, buildhours.AGED) as build:
        held = proofs.mirror_of(scene)
    found = build.proof
    assert (found.mirror == buildhours.WHOLE) is (isinstance(held, mirrored.Mirrored) and held.whole)
    assert (found.mirror == buildhours.NONE) is (held is None)
    return found.mirror, found.reason, found.missing


def test_a_pull_request_without_its_opening_and_one_with_an_open_reason(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(stored, monkeypatch, State(), opened=False)
    assert proof_of(scene) == (buildhours.PART, buildhours.UNOPENED, ALL_OF_THE_LEDGER)
    for draft in (True, False):  # two deliveries of one second that contradict each other
        item = {**scene.state.item(), "draft": draft, "updated_at": checks.at(6)}
        stored.deliver(("pull_request", {"action": "edited", "number": NUMBER, "pull_request": item}))
    assert proof_of(scene) == (buildhours.NONE, buildhours.OPEN_REASON, "")


def test_a_news_of_the_commit_beyond_the_ledger_leaves_its_flows_to_github(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(stored, monkeypatch, State())
    monkeypatch.setattr(mirrored, "_commit", lambda *_: scene.clock() + timedelta(hours=1))
    assert proof_of(scene) == (buildhours.PART, buildhours.BEHIND, "flows")


def test_without_the_mirror_the_checks_of_a_draft_are_named(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    lane = Lane(Scene(stored, monkeypatch, STATES["draft"]), monkeypatch)
    monkeypatch.setattr(ledger, "current_hooks", lambda _config: frozenset())
    lane.build()
    assert lane.row()[0][2:5] == (buildhours.CHECKS, buildhours.OFF, "")
    stored.context.config.features = None
    lane.due()
    lane.build()
    assert lane.row()[0][2:5] == NOTHING


# ------------------------------------------------------------------------------------------------ the outcome


def test_a_failed_a_moved_and_a_held_build(lane: Lane, monkeypatch: pytest.MonkeyPatch) -> None:
    fine = lane.github.world.answers[PULL]
    lane.github.world.answers[PULL] = GitHubAppError("unavailable", 502)
    lane.build()
    assert lane.row()[0][-1] == buildhours.FAILED

    lane.github.world.answers[PULL] = fine
    lane.due()
    with monkeypatch.context() as patch:
        patch.setattr(hubfacts, "build", raising(hubfacts.Moved()))
        lane.build()
    assert lane.row()[0][-1] == buildhours.MOVED
    lane.due()
    lane.github.world.answers[PULL] = GitHubAppError("throttled")
    with pytest.raises(GitHubAppError):
        lane.build()
    assert lane.row()[0][-1] == buildhours.HELD


def raising(error: Exception) -> Any:
    async def run(*_args: Any, **_named: Any) -> Any:
        raise error

    return run


def test_a_build_a_newer_one_overtook_is_superseded(lane: Lane, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hubfacts, "keep", lambda *_, **_named: False)
    org = {lane.stored.repo: lane.stored.desk.org}
    assert asyncio.run(hubfacts.build_due(lane.stored.context, lane.github, org)) == 0  # type: ignore[arg-type]
    assert lane.row()[0][-1] == buildhours.SUPERSEDED


def test_an_error_outside_github_counts_as_failed_and_goes_on(lane: Lane, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: Any, **_named: Any) -> Any:
        raise RuntimeError("no database")

    monkeypatch.setattr(mirrored, "load", broken)
    with pytest.raises(RuntimeError):
        lane.build()
    key, counts = lane.row()
    assert key[2:] == (buildhours.NONE, buildhours.UNFINISHED, "", buildhours.FAILED)
    assert counts == (1, 0, 0, 0)


# ------------------------------------------------------------------------------------------------ the hours

WROTE = "SELECT job, trigger, mirror, reason, missing, outcome, builds, requests, counted, not_modified"


def ran(outcome: str = buildhours.KEPT, *, requests: int = 0) -> None:
    with buildhours.measured(buildhours.READ, buildhours.AGED) as build:
        for _ in range(requests):
            build.requests.add(github_calls.CORE, github_calls.COUNTED)
        build.proof.gave((), "")
        buildhours.ended(outcome)


def test_the_job_adds_the_builds_to_their_hour(stored: Desk) -> None:
    context, rows = stored.context, stored.desk.rows
    label = (buildhours.READ, buildhours.AGED, buildhours.WHOLE, "", "", buildhours.KEPT)
    assert buildhours.flush(context) == 0
    ran(requests=2)
    ran()
    assert buildhours.flush(context) == 1
    ran(requests=1)
    assert buildhours.flush(context) == 1
    assert rows(f"{WROTE} FROM hub.core_pull_build_hour") == [(*label, 3, 3, 3, 0)]
    context.clock.advance(3600)
    ran()
    assert buildhours.flush(context) == 1
    hours = rows("SELECT hour, builds FROM hub.core_pull_build_hour ORDER BY hour")
    now = context.clock().replace(minute=0, second=0, microsecond=0)
    assert hours == [(now - timedelta(hours=1), 3), (now, 1)]


def test_a_failed_pass_keeps_its_builds_for_the_next(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    ran(requests=1)
    with monkeypatch.context() as patch:
        patch.setattr(buildhours, "UPSERT", "SELECT nothing")
        with pytest.raises(psycopg.Error):
            buildhours.flush(stored.context)
    ran()
    assert buildhours.flush(stored.context) == 1
    assert stored.desk.rows("SELECT builds, counted FROM hub.core_pull_build_hour") == [(2, 1)]


def test_a_pass_writes_the_builds_with_the_most_requests_first(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(buildhours, "ROWS_PER_PASS", 1)
    ran(buildhours.RENEWED)
    ran(requests=5)
    for outcome in (buildhours.KEPT, buildhours.RENEWED):
        [key] = buildhours.BUILDS.drain()
        assert key[-1] == outcome
    assert buildhours.BUILDS.drain() == {}


NO_MORE = (
    buildhours.OFF, buildhours.UNFINISHED, buildhours.PROJECTING, buildhours.UNREAD, buildhours.NOT_RECONCILED,
    buildhours.REBUILD, buildhours.NO_ROW, buildhours.GAP, buildhours.OPEN_REASON, buildhours.LATE, buildhours.DISAGREE,
)  # fmt: skip
IN_PART = (
    buildhours.UNOPENED, buildhours.FLOOR, buildhours.UNLISTED, buildhours.LOST, buildhours.BEHIND, buildhours.ROWS,
)  # fmt: skip


def test_the_table_takes_every_label_and_refuses_any_other(stored: Desk) -> None:
    """A label the table refused would fail every pass of the job from then on."""
    triggers = (
        buildhours.RETRY, buildhours.MOVED, buildhours.CHANGED, buildhours.AGED, buildhours.RENEWAL, buildhours.ASKED,
    )  # fmt: skip
    outcomes = (
        buildhours.KEPT, buildhours.RENEWED, buildhours.SUPERSEDED, buildhours.MOVED, buildhours.FAILED,
        buildhours.HELD,
    )  # fmt: skip
    proofs_ = [
        buildhours.Proof(mirror, reason) for mirror in (buildhours.CHECKS, buildhours.NONE) for reason in NO_MORE
    ]
    parts = [[*buildhours.PARTS], *([part] for part in buildhours.PARTS), ["comments", "flows"], []]
    for missing in parts:
        for reason in IN_PART:
            proofs_.append(buildhours.Proof())
            proofs_[-1].gave(missing, reason)
    labels = [
        (job, trigger, outcome) for job in ("pulls.read", "pulls.ready") for trigger in triggers for outcome in outcomes
    ]
    written = 0
    for at, proof in enumerate(proofs_ + [buildhours.Proof("whole", "")] * len(labels)):
        job, trigger, outcome = labels[at % len(labels)]
        with buildhours.measured(job, trigger) as build:
            build.proof = proof
            build.outcome = outcome
    while (found := buildhours.flush(stored.context)) > 0:
        written += found
    assert stored.desk.rows("SELECT count(*) FROM hub.core_pull_build_hour") == [(written,)]
    for column in ("job", "trigger", "mirror", "reason", "missing", "outcome"):
        with pytest.raises(psycopg.errors.CheckViolation):
            stored.desk.execute(f"UPDATE hub.core_pull_build_hour SET {column} = 'other'")


def test_the_jobs_are_named_as_they_run_and_the_hours_are_written() -> None:
    names = {job.name for job in (*pull_jobs.JOBS, *jobs.JOBS)}
    assert {buildhours.READ, buildhours.READY, "automerge.build_hours"} <= names
    [job] = [job for job in jobs.JOBS if job.name == "automerge.build_hours"]
    assert job.interval_seconds == buildhours.FLUSH_SECONDS


def test_outside_a_build_nothing_is_counted() -> None:
    buildhours.proof().nothing(buildhours.GAP)
    buildhours.ended(buildhours.KEPT)
    assert buildhours.BUILDS.drain() == {}
