"""The facts of auto-merge by the event (ADR-2939: `hubfacts.build_told`, `pulls.told`, `pulls.ready`).

The owner's order of 2026-12-26: a change of the head, a review or a check leads to a new decision at once, and the
merge starts within 5 seconds after its last condition.
Red on the old state: the reader built one pull request after the other inside its pass, and a push to the base put
every open pull request of it before the one whose last check had just passed (DFXswiss/app#2444: more than ten
minutes).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import CheckRun, Repo
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.automerge import hubdecide, hubfacts, reads, selfmerge
from agent_hub.contexts import linkstates
from agent_hub.features import HUB_SELF_MERGE, MERGE_EXECUTOR, Switches
from agent_hub.jobs import runner as job_runner
from agent_hub.merging import jobs as merging_jobs
from agent_hub.merging import policy
from agent_hub.merging import requests as merge_requests
from agent_hub.prflow import live
from agent_hub.pulls import github_app, handoff
from agent_hub.pulls import reader as pull_reader
from agent_hub.pulls import ready as ready_job
from agent_hub.pulls import told as told_area
from agent_hub.pulls.github_app import GitHubAppError, RateGuard, RestAnswer
from agent_hub.pulls.queue import DirtyQueue, Key
from agent_hub.pulls.told import AGAIN_S, KEYS_MAX, TOLD, Told
from agent_hub.pulls.told import again as told_again
from tests.platform.hub.automerge import support
from tests.platform.hub.automerge.test_executor_handover import kept
from tests.platform.hub.automerge.test_hubdecide import requests
from tests.platform.hub.automerge.test_hubfacts_build import EXPECTED, NOW, NUMBER, REPO, Rules, rules
from tests.platform.hub.automerge.test_hubfacts_lifecycle import HEAD, Scene, built
from tests.platform.hub.automerge.test_hubfacts_memo import Clock, FakeApp, _app_of_world
from tests.platform.hub.automerge.test_merge_inputs_lifecycle import FINISHED, _kept, _many, _row
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import Engine, Writer
from tests.platform.hub.operations.test_readying_register import EveryOrg

__all__ = ["rules"]

PROTECTED = (".github/workflows/**",)
MERGE_SECONDS = 5.0


@pytest.fixture(autouse=True)
def fresh_memory() -> Iterator[None]:
    def clear() -> None:
        TOLD.clear()
        hubdecide.WAITING.clear()
        hubfacts.reset()
        policy.set_hand_over(False)
        policy.configure()
        selfmerge.bind(Switches("prd"))

    clear()
    yield
    clear()


@dataclass
class SlowApp(FakeApp):
    """GitHub as the build tests answer it, each answer after `pause` seconds; the most requests at once in `most`."""

    pause: float = 0.02
    flying: int = 0
    most: int = 0
    failing: set[str] = field(default_factory=set)

    async def rest(self, path: str, params: Any = None, *, keep: bool = True) -> RestAnswer:
        self.flying += 1
        self.most = max(self.most, self.flying)
        try:
            await asyncio.sleep(self.pause)
            if path in self.failing:
                raise GitHubAppError("unreachable")
            return await super().rest(path, params, keep=keep)
        finally:
            self.flying -= 1


def slow_world() -> SlowApp:
    return SlowApp(_app_of_world().answers)


def build(app: Any) -> tuple[hubfacts.Built, dict[hubfacts.Ask, None], hubfacts.AppRead]:
    """One build of the world's pull request with the reads it asked."""

    async def run() -> tuple[hubfacts.Built, dict[hubfacts.Ask, None], hubfacts.AppRead]:
        read = hubfacts.AppRead(app, Clock())
        await hubfacts.warm(read, REPO, NUMBER)
        warmed = read.asked
        asks: dict[hubfacts.Ask, None] = {}
        token = hubfacts.ASKS.set(asks)
        try:
            found = await hubfacts.build(read, REPO, NUMBER, protected=PROTECTED, now=NOW)
        finally:
            hubfacts.ASKS.reset(token)
        hubfacts.learn(REPO, NUMBER, await read.get(f"/repos/{REPO}/pulls/{NUMBER}"), asks)
        read.settled = warmed  # what `warm` asked, for the caller
        return found, asks, read

    return asyncio.run(run())


def test_the_next_build_of_a_repository_asks_beside_each_other(rules: Rules) -> None:
    """The first build of a repository asks one answer after the other; the next one asks what the first one asked all
    at once, gives the same facts, asks nothing twice and leaves the build only its last look at the head."""
    first = slow_world()
    found, asks, alone = build(first)
    assert found.facts == EXPECTED
    assert first.most == 1
    assert len(asks) > 10
    second = slow_world()
    again, _asks, warmed = build(second)
    assert again == found
    assert second.most > 5
    assert warmed.asked == alone.asked  # no request more
    assert warmed.asked - warmed.settled == 1  # `warmed.settled`: what `warm` asked


def test_a_read_that_fails_beforehand_is_the_builds_own(rules: Rules) -> None:
    build(slow_world())
    app = slow_world()
    app.failing = {f"/repos/{REPO}/pulls/{NUMBER}"}
    with pytest.raises(GitHubAppError, match="unreachable"):
        build(app)


def test_the_shape_of_a_build_holds_for_another_pull_request() -> None:
    head, merge, other = "a" * 40, "b" * 40, "d" * 40
    pull = {"head": {"sha": head, "ref": "fix"}, "merge_commit_sha": merge}
    asks = [
        hubfacts.Ask("one", "/repos/o/r"),
        hubfacts.Ask("list", "/repos/o/r/pulls/7/files", (), None, 30),
        hubfacts.Ask("list", "/repos/o/r/issues/7/comments", (), None, 10),
        hubfacts.Ask("one", f"/repos/o/r/commits/{head}/status", (("per_page", 100),)),
        hubfacts.Ask("list", "/repos/o/r/actions/runs", (("head_sha", merge),), "workflow_runs", 10),
        hubfacts.Ask("one", "/repos/o/r/activity", (("ref", "refs/heads/fix"),)),
        hubfacts.Ask("one", f"/repos/o/r/commits/{other}"),  # a commit of this pull request alone
        hubfacts.Ask("one", f"/repos/o/r/git/blobs/{head}"),  # never kept (E-67)
    ]
    hubfacts.learn("o/r", 7, pull, asks)
    wanted = ("", "/pulls/8/files", "/issues/8/comments", f"/commits/{other}/status", "/activity")
    answers: dict[str, Any] = {f"/repos/o/r{path}": [] for path in wanted}
    app = FakeApp({**answers, "/repos/o/r/pulls/8": {"mergeable": True, "head": {"sha": other, "ref": "next"}}})
    asyncio.run(hubfacts.warm(hubfacts.AppRead(app, Clock()), "o/r", 8))  # type: ignore[arg-type]
    paged = (("page", "1"), ("per_page", "100"))
    # GitHub named no merge commit of #8: its runs are left to the build
    assert sorted(app.calls) == sorted(
        [
            ("/repos/o/r/pulls/8", ()),
            ("/repos/o/r", ()),
            ("/repos/o/r/pulls/8/files", paged),
            ("/repos/o/r/issues/8/comments", paged),
            (f"/repos/o/r/commits/{other}/status", (("per_page", "100"),)),
            ("/repos/o/r/activity", (("ref", "refs/heads/next"),)),
        ]
    )


def test_an_answer_github_still_computes_is_asked_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub answers `mergeable` null until it computed it: the build then finds the computed answer."""
    monkeypatch.setattr(hubfacts, "MERGEABLE_WAITS", (0.0, 0.0, 0.0))
    path = "/repos/o/r/pulls/8"
    app = FakeApp({path: {"state": "open", "mergeable": None, "head": {}}})
    read = hubfacts.AppRead(app, Clock())  # type: ignore[arg-type]
    asyncio.run(hubfacts.warm(read, "o/r", 8))
    assert len(app.calls) == 4  # never more
    asked = len(app.calls)

    async def answered() -> Any:
        app.answers[path] = {"state": "open", "mergeable": True, "head": {}}
        await read.again(path)
        return await read.get(path)

    assert asyncio.run(answered())["mergeable"] is True
    assert len(app.calls) == asked + 1


# --------------------------------------------------------------------------------------------- the announcements


def test_an_announcement_is_served_only_by_a_build_that_knew_it() -> None:
    told, one, two = Told(), (uuid4(), 1), (uuid4(), 2)
    told.tell([one, two])
    known = told.known()
    told.tell([one])
    told.served(one, known[one])  # announced again since: it stays
    told.served(two, known[two])
    assert set(told.known()) == {one}
    assert told.last == 3


def test_the_announcements_are_bounded() -> None:
    told, repo = Told(), uuid4()
    told.tell((repo, number) for number in range(KEYS_MAX + 5))
    assert len(told.known()) == KEYS_MAX
    assert (repo, 0) not in told.known()


def test_missing_facts_are_built_again_at_bounded_times(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [100.0]
    monkeypatch.setattr("agent_hub.pulls.told._monotonic", lambda: now[0])
    told, key = Told(), (uuid4(), 1)
    for wait in AGAIN_S:
        assert told.again(key)
        assert not told.again(key)  # it waits already
        assert (key in told.asked()) == (wait == 0)
        now[0] += wait
        assert set(told.asked()) == {key}
        told.served(key, told.last)
    assert not told.again(key)
    told.tell([key])  # an event: the tries begin anew
    assert told.again(key)


def test_a_delivery_announces_the_pull_requests_it_changed_and_wakes_the_job(monkeypatch: pytest.MonkeyPatch) -> None:
    woken: list[str] = []
    monkeypatch.setattr("agent_hub.pulls.told.wake", woken.append)
    repo = UUID(int=5)
    pulls = [
        handoff.Read(Key.pull(repo, 1), "check", throttled=True),  # its read waits, its facts do not
        handoff.Read(Key.pull(repo, 2), "base_moved"),
        handoff.Read(Key.branch_of(repo, "develop"), "push"),
    ]
    handoff.enqueue(pulls, DirtyQueue())
    assert set(TOLD.known()) == {(repo, 1)}
    # the build, the pass that plans the checks of a new head, and the one that stores what holds each merge
    every = ["pulls.ready", "cicontrol.plan", "evaluation.hold"]
    assert woken == every
    handoff.enqueue([handoff.Read(Key.repo(repo), "issues")], DirtyQueue())
    assert woken == every
    queue = DirtyQueue()
    assert handoff.enqueue(handoff.Reads(unread=[(repo, 3)]), queue) == 0  # a check ended, the CI state stayed
    assert set(TOLD.known()) == {(repo, 1), (repo, 3)}
    assert woken == every * 2


def test_a_build_asked_for_once_more_wakes_the_job_when_it_is_due(monkeypatch: pytest.MonkeyPatch) -> None:
    woken: list[float] = []
    monkeypatch.setattr("agent_hub.pulls.told._monotonic", lambda: 100.0)
    monkeypatch.setattr("agent_hub.pulls.told.wake", lambda _job, after: woken.append(after))
    key = (uuid4(), 1)
    for _ in AGAIN_S:
        told_again(key)
        TOLD.served(key, TOLD.last)
    told_again(key)  # every wait was used
    assert tuple(woken) == AGAIN_S


@pytest.mark.parametrize(
    ("changes", "woken"),
    [
        ([], []),
        (["waiting", "merged"], []),
        (["readied"], ["prflow.ready"]),
        (["waiting", "ordered"], ["merging.execute"]),
    ],
)
def test_a_decision_from_a_devices_report_wakes_its_writer(
    monkeypatch: pytest.MonkeyPatch, changes: list[str], woken: list[str]
) -> None:
    found: list[str] = []
    monkeypatch.setattr(hubdecide, "wake", found.append)
    hubdecide.wake_writers(changes)
    assert found == woken


# ------------------------------------------------------------------------------------------------------ the builds


def told_scene(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> Scene:
    """The scene of the reader whose builds all find a finished pull request, with an App client `warm` may ask."""
    scene = Scene(checkpoints, monkeypatch)
    app: Any = scene.reader.app

    async def rest(*_args: Any, **_named: Any) -> RestAnswer:
        raise GitHubAppError("not_found", 404)

    app.rest = rest
    return scene


def lane(scene: Scene, *builds: Any, scarce: bool = False) -> int:
    scene.builds = list(builds)
    app: Any = scene.reader.app
    repos = {scene.repo.id: scene.repo.org_id}
    return asyncio.run(hubfacts.build_told(scene.context, app, repos, scarce=scarce))


def test_the_event_of_the_last_check_decides_while_every_other_pull_request_changed_too(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DFXswiss/app#2444: a push to the base changed every reviewed pull request, then the last check of one passed.
    Its facts are the first ones built, and it is decided right after them, before the others are built."""
    scene = told_scene(checkpoints, monkeypatch)
    _many(scene, 30)
    scene.desk.execute(
        "UPDATE hub.core_pull SET review1_on_head = true, review1_result = 'no_defect', review2_on_head = true,"
        " review2_result = 'no_defect', ci = 'success', changed_at = read_at + interval '1 second' WHERE repo_id = %s",
        str(scene.repo.id),
    )
    decided: list[tuple[Any, int]] = []

    def decide(*_args: Any, pulls: Any, patient: bool) -> int:
        assert patient
        decided.append((pulls, len(scene.built)))
        return 0

    monkeypatch.setattr(hubdecide, "decide_finished", decide)
    monkeypatch.setattr(hubfacts, "CONCURRENT", 1)
    TOLD.tell([(scene.repo.id, support.NUMBER)])  # as the delivery's hand-off does
    started = time.monotonic()
    assert lane(scene, *[built() for _ in range(40)]) > 1
    assert scene.built[0][1] == support.NUMBER
    assert decided[0] == ([(scene.repo.id, support.NUMBER)], 1)
    assert TOLD.known() == {}
    assert time.monotonic() - started < MERGE_SECONDS


def changed(scene: Scene, **columns: Any) -> None:
    """Set columns of the scene's pull request after its newest build: the reader's change is later than all it read."""
    _row(scene, support.NUMBER, **columns)
    scene.later(
        "UPDATE hub.core_pull SET changed_at = GREATEST(changed_at, read_at) + interval '1 second' WHERE repo_id = %s"
    )


def test_a_check_that_fails_on_a_reviewed_head_is_built_at_once_and_only_once(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red on the old state: the failed check took the head out of what the job builds, so its facts said `success`
    until the reader came to it. Once they say `failure`, another event of the head is left to the reader."""
    scene = told_scene(checkpoints, monkeypatch)
    key = (scene.repo.id, support.NUMBER)
    _row(scene, support.NUMBER, **FINISHED)
    assert lane(scene, built({**built().facts, "checks": "success"})) == 1
    assert lane(scene) == 0
    changed(scene, ci="failure")
    assert lane(scene) == 0  # no event named it: a change of a head that cannot be merged
    TOLD.tell([key])
    assert lane(scene, built({**built().facts, "checks": "failure"})) == 1
    assert scene.desk.rows("SELECT facts ->> 'checks' FROM hub.core_pull_facts") == [("failure",)]
    changed(scene, title="Another title")
    TOLD.tell([key])
    assert lane(scene) == 0
    assert TOLD.known() == {}


def test_a_red_reviewed_head_whose_build_brought_nothing_is_built_once_more(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #3568: red on the old state, the failed build of a head with a failed check waited for the reader,
    although every other reviewed head is built again at once (ADR-2939, point 7). The retries stay bounded."""
    scene = told_scene(checkpoints, monkeypatch)
    monkeypatch.setattr("agent_hub.pulls.told.AGAIN_S", (0.0, 0.0))
    key = (scene.repo.id, support.NUMBER)
    _row(scene, support.NUMBER, **FINISHED)
    assert lane(scene, built({**built().facts, "checks": "success"})) == 1
    changed(scene, ci="failure")
    TOLD.tell([key])
    assert lane(scene, GitHubAppError("unreachable"), built({**built().facts, "checks": "failure"})) == 2
    assert scene.desk.rows("SELECT facts ->> 'checks' FROM hub.core_pull_facts") == [("failure",)]
    assert (TOLD.known(), lane(scene)) == ({}, 0)
    changed(scene, title="Another title")
    TOLD.tell([key])
    assert TOLD.again(key)
    assert lane(scene, *[GitHubAppError("unreachable") for _ in range(9)]) == 2
    assert (TOLD.known(), lane(scene)) == ({}, 0)


def draft_built(hold: str = "none", **changes: Any) -> hubfacts.Built:
    """A build of a head with a clean Review 1 and green checks whose Review 2 follows the merge."""
    kept_hold = {"state": hold, "holder": None, "else": hold, "ready": None}
    facts = {**built().facts, "draft": True, "draft_hold": hold, "review2": "missing", "review2_model_read": True}
    return built({**facts, "ready_hold": kept_hold, **changes})


@pytest.mark.parametrize(
    "missing",
    [GitHubAppError("unreachable"), hubfacts.Moved(), draft_built("unavailable")],
    ids=["failed", "moved", "unread"],
)
def test_missing_facts_are_rebuilt_at_once_and_ready_and_merge_follow(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, missing: Any
) -> None:
    """DFXswiss/agent#2924 on 2026-12-26: a draft with a clean Review 1, green checks and no conflict whose facts of
    the current head were missing. Red on the old state: nothing asked for them again, so every Ready was refused
    `facts_unavailable` for minutes. No event and no second Ready of a session is needed."""
    scene = told_scene(checkpoints, monkeypatch)
    kept(checkpoints)
    policy.set_hand_over(True)
    selfmerge.bind(Switches("dev", frozenset({HUB_SELF_MERGE})))
    monkeypatch.setattr(live, "WRITER", [EveryOrg(True)])
    scene.desk.execute("UPDATE hub.core_repo SET full_name = 'dfxswiss/agent' WHERE id = %s", str(scene.repo.id))
    support.merge_rule(scene.desk, "dfxswiss/agent")
    clock = scene.desk.hub.clock
    clock.advance((datetime.now(UTC) - clock()).total_seconds())  # the Ready rule reads the database's time
    row = {**FINISHED, "review2_on_head": False, "review2_result": None}
    _row(scene, support.NUMBER, **{**row, "draft": True})
    plain = hubfacts.build

    async def build(*args: Any, **named: Any) -> hubfacts.Built:
        clock.advance(0.01)  # the next build is taken later: the hub leaves a decided build alone (`hubdecide.WAITING`)
        return await plain(*args, **named)

    monkeypatch.setattr(hubfacts, "build", build)
    started = time.monotonic()
    TOLD.tell([(scene.repo.id, support.NUMBER)])  # the event of the last check; its build brings no usable facts
    assert lane(scene, missing, draft_built()) == 2
    intents = "SELECT kind, head_sha FROM hub.core_pull_intent WHERE number = %s"
    assert scene.desk.rows(intents, support.NUMBER) == [("ready", HEAD)]
    assert requests(checkpoints) == 0
    _row(scene, support.NUMBER, draft=False, read_at=clock.advance(1))  # GitHub's delivery of the hub's Ready
    TOLD.tell([(scene.repo.id, support.NUMBER)])
    assert lane(scene, draft_built(draft=False)) == 1
    assert requests(checkpoints) == 1
    assert time.monotonic() - started < MERGE_SECONDS


def test_a_build_that_keeps_failing_is_not_tried_for_ever(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = told_scene(checkpoints, monkeypatch)
    monkeypatch.setattr("agent_hub.pulls.told.AGAIN_S", (0.0, 0.0))
    _row(scene, support.NUMBER, **FINISHED)
    TOLD.tell([(scene.repo.id, support.NUMBER)])
    assert lane(scene, *[GitHubAppError("unreachable") for _ in range(9)]) == 3
    assert TOLD.known() == {}
    assert lane(scene) == 0


def test_the_answer_a_build_learns_from_is_never_a_request() -> None:
    """The kept answer of the pull request, also once it is older than `MEMO_S`: a read here could fail and lose the
    finished build."""
    clock, path = Clock(), "/repos/o/r/pulls/8"
    app = FakeApp({path: {"number": 8}})
    read = hubfacts.AppRead(app, clock)  # type: ignore[arg-type]
    assert read.known(path) is None
    asyncio.run(read.get(path))
    clock.now += hubfacts.MEMO_S + 1
    app.answers[path] = GitHubAppError("unreachable")
    assert read.known(path) == {"number": 8}
    assert len(app.calls) == 1


@pytest.mark.parametrize("slow", [False, True])
def test_the_facts_of_a_reviewed_pull_request_are_renewed_before_they_expire(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, slow: bool
) -> None:
    """No event renews them, and a Ready or a merge refused for want of facts asks for nothing (KONZEPT E-93). Red on
    the old state while the guard is slow: nobody renewed them then (DFXswiss/packages#423)."""
    scene = told_scene(checkpoints, monkeypatch)
    _row(scene, support.NUMBER, **FINISHED)
    now = scene.desk.hub.clock()
    _kept(scene, support.NUMBER, built=now - timedelta(seconds=hubfacts.RENEW_S - 1), changed=False)
    monkeypatch.setattr(hubfacts, "slow", lambda *_args: slow)
    assert lane(scene) == 0
    scene.desk.hub.clock.advance(2)
    assert lane(scene, built()) == 1


@pytest.mark.parametrize("scarce", [False, True])
def test_the_job_builds_overdue_facts_only_after_what_a_merge_waits_for(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, scarce: bool
) -> None:
    """The facts of three drafts are an hour old and one finished pull request changed: the finished one is built first,
    then `OVERDUE_PER_CALL` of the drafts; while the budget is scarce none of them."""
    scene = told_scene(checkpoints, monkeypatch)
    _many(scene, 3)
    now = scene.desk.hub.clock()
    _row(scene, support.NUMBER, **FINISHED)
    _kept(scene, support.NUMBER, built=now - timedelta(minutes=1), changed=True)
    for number in range(support.NUMBER + 1, support.NUMBER + 4):
        _row(scene, number, draft=True)
        _kept(scene, number, built=now - timedelta(minutes=60), changed=False)
    monkeypatch.setattr(hubfacts, "CONCURRENT", 1)
    overdue = 0 if scarce else hubfacts.OVERDUE_PER_CALL
    assert lane(scene, *[built() for _ in range(4)], scarce=scarce) == 1 + overdue
    assert scene.built[0][1] == support.NUMBER


def test_a_budget_that_runs_low_leaves_one_builder(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    scene = told_scene(checkpoints, monkeypatch)
    _many(scene, 8)
    at_start = [False]
    monkeypatch.setattr(hubfacts, "slow", lambda *_args: at_start.pop() if at_start else True)
    flying: list[int] = []
    plain = hubfacts.build

    async def build(*args: Any, **named: Any) -> hubfacts.Built:
        flying.append(len(hubfacts._IN_LANE))
        await asyncio.sleep(0.01)
        return await plain(*args, **named)

    monkeypatch.setattr(hubfacts, "build", build)
    assert lane(scene, *[built() for _ in range(9)]) == 9
    assert max(flying) == 1


def while_one_builds(monkeypatch: pytest.MonkeyPatch, takes: list[Any], during: Any) -> list[Any]:
    """`_next_told` while another build is in flight: `takes` is what each take finds, `during` runs at each poll; what
    was taken and, last, the answer."""
    state = hubfacts._Lane(began=time.monotonic())
    taken: list[Any] = []
    state.now_at.add((uuid4(), 99))

    def take(*_args: Any) -> Any:
        taken.append(takes[len(taken)])
        return taken[-1]

    allowed = [True]

    async def poll(_seconds: float) -> None:
        during(state, allowed)

    monkeypatch.setattr(hubfacts, "_take_told", take)
    monkeypatch.setattr(asyncio, "sleep", poll)
    found = asyncio.run(hubfacts._next_told(None, {}, state, lambda: allowed[0]))
    return [*taken, found]


def test_an_idle_builder_takes_nothing_once_the_budget_ran_low(monkeypatch: pytest.MonkeyPatch) -> None:
    """The budget is asked again after the wait: an event during it is not built once the budget ran low. Red on the
    old state, which asked before the wait only."""

    def during(_state: Any, allowed: list[bool]) -> None:
        allowed[0] = False
        TOLD.tell([(uuid4(), 1)])

    assert while_one_builds(monkeypatch, [None, "job"], during) == [None, None]


def test_an_idle_builder_takes_a_retry_when_it_is_due(monkeypatch: pytest.MonkeyPatch) -> None:
    """Red on the old state: only an event ended the wait, so the retry waited for the end of the other build."""
    now = [100.0]
    monkeypatch.setattr("agent_hub.pulls.told._monotonic", lambda: now[0])
    key, polls = (uuid4(), 1), []
    assert TOLD.again(key)  # the first one is due at once
    TOLD.served(key, TOLD.last)
    assert TOLD.again(key)

    def during(state: Any, _allowed: list[bool]) -> None:
        polls.append(now[0])
        now[0] += 1.0
        if len(polls) > AGAIN_S[1]:  # the other build ends, too late
            state.now_at.clear()

    assert while_one_builds(monkeypatch, [None, "job"], during) == [None, "job", "job"]
    assert len(polls) == AGAIN_S[1]


@pytest.mark.parametrize(
    ("columns", "kept"),
    [
        ({}, 1),
        ({"review1_on_head": False, "review1_result": None}, 0),  # a head without a review
        ({"review2_result": "defects"}, 0),
        ({"ci": "failure"}, 0),
        ({"mergeable": "conflict", "mergeable_current": True}, 0),
        ({"mergeable": "conflict", "mergeable_current": False}, 1),  # a conflict of an older state says nothing
    ],
)
def test_a_scarce_budget_builds_only_what_waits_for_nothing_but_facts(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, columns: dict[str, Any], kept: int
) -> None:
    """DFXswiss/packages#423, #419 and DFXswiss/app#2476 on 2026-12-27: both reviews clean, the checks green, and the
    decision `unknown` for want of facts while the budget was low."""
    scene = told_scene(checkpoints, monkeypatch)
    _row(scene, support.NUMBER, **{**FINISHED, **columns})
    assert lane(scene, built(), scarce=True) == kept
    assert lane(scene, built()) == 1 - kept  # with the reserve left the job builds these heads without facts, too


def test_a_scarce_budget_builds_for_a_live_merge_request(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = told_scene(checkpoints, monkeypatch)
    assert lane(scene, built(), scarce=True) == 0
    queued_request(scene)
    assert lane(scene, built(), scarce=True) == 1


def left(scene: Scene, points: int) -> None:
    """The reader's guard knows `points` of 7 850 left in a window of `core` that ends in 50 minutes."""
    guard, now = RateGuard(), scene.desk.hub.clock().timestamp()
    guard.observe(points, now + 3000.0, now=now, limit=7850)
    app: Any = scene.reader.app
    app.guard = guard


def noting_the_class(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Whether the writer's requests were admitted in each build."""
    found: list[bool] = []
    plain = hubfacts.build

    async def build(*args: Any, **named: Any) -> hubfacts.Built:
        found.append(github_app._WRITER.get())
        return await plain(*args, **named)

    monkeypatch.setattr(hubfacts, "build", build)
    return found


@pytest.mark.parametrize(
    ("columns", "kept"),
    [
        ({}, 1),
        ({"draft": True}, 1),  # a draft with its clean reviews: a Ready waits for these facts
        ({"draft": True, "review1_on_head": False, "review1_result": None}, 0),
        ({"review2_result": "defects"}, 0),
        ({"ci": "pending"}, 0),
        ({"ci": "failure"}, 0),
        ({"mergeable": "conflict", "mergeable_current": True}, 0),
    ],
)
def test_in_the_reserve_only_the_build_a_merge_or_a_ready_waits_for_goes_on(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, columns: dict[str, Any], kept: int
) -> None:
    """DFXswiss/backend#7637 on 2027-01-02: the facts of a finished pull request waited while others had spent the
    budget. Red on the old state: nothing was built below the reserve."""
    scene = told_scene(checkpoints, monkeypatch)
    writers = noting_the_class(monkeypatch)
    _row(scene, support.NUMBER, **{**FINISHED, **columns})
    TOLD.tell([(scene.repo.id, support.NUMBER)])
    left(scene, 199)
    assert lane(scene, built()) == kept
    assert writers == [True] * kept
    assert bool(TOLD.known()) is not bool(kept)  # what waits for the reset stays announced


def test_in_the_reserve_aged_facts_wait_and_a_live_merge_request_does_not(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = told_scene(checkpoints, monkeypatch)
    writers = noting_the_class(monkeypatch)
    _row(scene, support.NUMBER, **FINISHED)
    aged = scene.desk.hub.clock() - timedelta(seconds=hubfacts.RENEW_S + 1)
    _kept(scene, support.NUMBER, built=aged, changed=False)
    left(scene, 199)
    assert lane(scene) == 0  # they only aged
    left(scene, 999)
    assert lane(scene, built()) == 1  # above the reserve the first builder renews them, in no reserve
    assert writers == [False]
    changed(scene, **{**FINISHED, "review2_result": "defects"})
    left(scene, 199)
    assert lane(scene) == 0
    queued_request(scene)
    assert lane(scene, built()) == 1
    assert writers == [False, True]


def test_what_a_merge_waits_for_is_built_beside_the_one_build_of_a_low_budget(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Below 1 000 points one build at a time is left; the writer class does not queue behind it."""
    scene = told_scene(checkpoints, monkeypatch)
    _many(scene, 1)
    for number in (support.NUMBER, support.NUMBER + 1):
        _row(scene, number, **FINISHED)
    left(scene, 999)
    most: list[int] = []
    plain = hubfacts.build

    async def build(*args: Any, **named: Any) -> hubfacts.Built:
        for _ in range(200):
            if len(hubfacts._IN_LANE) == 2:
                break
            await asyncio.sleep(0.01)
        most.append(len(hubfacts._IN_LANE))
        return await plain(*args, **named)

    monkeypatch.setattr(hubfacts, "build", build)
    assert lane(scene, built(), built()) == 2
    assert max(most) == 2


@pytest.mark.parametrize(("code", "tries"), [("unavailable", 2), ("timeout", 2), ("not_found", 1)])
def test_facts_built_over_a_failure_that_passes_are_built_once_more(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, code: str, tries: int
) -> None:
    """A read that failed leaves a failing value (`checks` `failure`, no merge method) in facts that are kept; nothing
    asked again before they aged."""
    scene = told_scene(checkpoints, monkeypatch)
    _row(scene, support.NUMBER, **FINISHED)
    plain, codes = hubfacts.build, [code]

    async def build(*args: Any, **named: Any) -> hubfacts.Built:
        faults = hubfacts.FAULTS.get()
        if codes and faults is not None:
            faults.append(codes.pop())
        return await plain(*args, **named)

    monkeypatch.setattr(hubfacts, "build", build)
    TOLD.tell([(scene.repo.id, support.NUMBER)])
    assert lane(scene, built(), built()) == tries


def test_only_what_a_merge_waits_for_is_built(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """A mere change - here of a head without a review whose facts are of it - is left to the reader, also when an event
    named it; with a clean Review 1 it is built here."""
    scene = told_scene(checkpoints, monkeypatch)
    now = scene.desk.hub.clock()
    _kept(scene, support.NUMBER, built=now, changed=True)
    TOLD.tell([(scene.repo.id, support.NUMBER)])
    assert lane(scene) == 0
    assert TOLD.known() == {}
    _row(scene, support.NUMBER, **{**FINISHED, "review2_result": "defects"})
    assert lane(scene, built()) == 1


def test_a_pull_request_that_changes_while_it_is_built_is_built_once_more(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = told_scene(checkpoints, monkeypatch)
    plain, key = hubfacts.build, (scene.repo.id, support.NUMBER)
    changes = [True, False]

    async def build(*args: Any, **named: Any) -> hubfacts.Built:
        if changes.pop(0):
            scene.later("UPDATE hub.core_pull SET changed_at = changed_at + interval '1 second' WHERE repo_id = %s")
            TOLD.tell([key])
        return await plain(*args, **named)

    monkeypatch.setattr(hubfacts, "build", build)
    _row(scene, support.NUMBER, **FINISHED)
    TOLD.tell([key])
    assert lane(scene, built(), built()) == 2
    assert TOLD.known() == {}
    assert set() == hubfacts._IN_LANE


def test_the_reader_leaves_out_what_the_job_builds_right_now(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = told_scene(checkpoints, monkeypatch)
    hubfacts._IN_LANE.add((scene.repo.id, support.NUMBER))
    scene.run()
    assert scene.built == []
    hubfacts._IN_LANE.clear()
    scene.run(built())
    assert len(scene.built) == 1


def test_a_build_of_an_older_state_never_replaces_a_newer_one(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = told_scene(checkpoints, monkeypatch)
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        now = scene.desk.hub.clock()
        [old] = hubfacts.due(connection, now)
        new = replace(old, source_read_at=old.source_read_at + timedelta(seconds=1))
        later = scene.desk.hub.clock.advance(1)
        org = scene.repo.org_id
        assert hubfacts.keep(connection, org, new, later, built=built(), failure=None)
        assert not hubfacts.keep(connection, org, old, now, built=built({"draft": True}), failure=None)
        assert not hubfacts.keep(connection, org, new, now, built=None, failure="unreachable")
        assert hubfacts.keep(connection, org, old, later, built=built(), failure=None)  # taken later: never held back
    assert scene.row() == (HEAD, True, None, None, True)


# ------------------------------------------------------------------------------------------------ what follows


def test_a_patient_decision_waits_a_moment_for_the_audit_lock(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The decision after an event tries again while another transaction holds the audit lock; it wakes the executor."""
    scene = told_scene(checkpoints, monkeypatch)
    kept(checkpoints)
    _row(scene, support.NUMBER, **FINISHED)
    scene.run(built())
    policy.set_hand_over(True)
    woken: list[str] = []
    monkeypatch.setattr(hubdecide, "wake", woken.append)
    pool = scene.desk.hub.pool
    with pool.connection() as holder:
        transaction = holder.transaction()
        transaction.__enter__()
        holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        waits: list[float] = []

        def wait(seconds: float) -> None:
            waits.append(seconds)
            if len(waits) == 2:
                transaction.__exit__(None, None, None)

        monkeypatch.setattr("agent_hub.automerge.hubdecide.time.sleep", wait)
        assert hubdecide.decide_finished(pool, scene.desk.hub.clock, patient=True) == 1
    assert waits == list(hubdecide.PATIENCE[:2])
    assert woken == ["merging.execute"]


def queued_request(scene: Scene) -> None:
    """A live merge request of the scene's pull request that waits for its facts."""
    desk = scene.desk
    desk.execute(
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
        " idempotency_key, state, reason, created_at, updated_at, looked_at) VALUES (gen_random_uuid(), %s, %s,"
        " 'invented-org/invented-core', %s, 'develop', %s, 'hub', 'auto_merge', 'key-00001', 'queued', %s, now(),"
        " now(), now())",
        desk.org,
        desk.wg,
        support.NUMBER,
        HEAD,
        policy.FACTS_PENDING,
    )


def test_a_request_that_waits_for_facts_is_due_once_they_are_kept(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = told_scene(checkpoints, monkeypatch)
    desk = scene.desk
    queued_request(scene)
    woken: list[str] = []
    monkeypatch.setattr(hubfacts, "wake", woken.append)
    assert lane(scene, built()) == 1
    assert desk.rows("SELECT looked_at FROM hub.merge_request") == [(None,)]
    assert woken == [merge_requests.EXECUTE_JOB]
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert not merge_requests.facts_kept(
            connection, scene.repo.org_id, "invented-org/invented-core", support.NUMBER
        )


@pytest.mark.parametrize("fork", [True, False])
def test_the_facts_of_a_pull_request_from_a_fork_wake_the_job_that_marks_its_link(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, fork: bool
) -> None:
    """contracts/changes/PR-LINK-FORK.md: the row says at once that the hub starts no checks for it."""
    scene = told_scene(checkpoints, monkeypatch)
    _row(scene, support.NUMBER, **FINISHED)
    woken: list[str] = []
    monkeypatch.setattr(linkstates, "wake_job", woken.append)
    assert lane(scene, built({**built().facts, "fork": fork})) == 1
    assert (linkstates.JOB in woken) is fork


# ------------------------------------------------------------------------------------------------------ the job


def test_the_job_builds_with_the_readers_guard_and_repositories(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = told_scene(checkpoints, monkeypatch)
    monkeypatch.setattr(ready_job, "GATHER_SECONDS", 0.0)
    monkeypatch.setattr(ready_job._Lane, "app", None)
    monkeypatch.setitem(pull_reader._state, "reader", None)
    assert ready_job.run(scene.context) == 0  # no reader yet
    monkeypatch.setitem(pull_reader._state, "reader", scene.reader)
    monkeypatch.setattr("agent_hub.github_access.client_for", lambda _config, **_named: None)
    assert ready_job.run(scene.context) == 0  # no client
    reader_app: Any = scene.reader.app
    own = SimpleNamespace(guard=None, rest=reader_app.rest)
    monkeypatch.setattr("agent_hub.github_access.client_for", lambda _config, **_named: own)
    based: list[tuple[Any, list[UUID]]] = []

    async def bases(_context: Any, app: Any, repos: list[UUID]) -> int:
        based.append((app, repos))
        return 0

    monkeypatch.setattr("agent_hub.pulls.mergebase.read_due", bases)
    scene.builds = [GitHubAppError("throttled")]
    assert ready_job.run(scene.context) == 0  # the budget held the build
    assert own.guard is reader_app.guard
    assert based == [(own, [scene.repo.id])]  # the merge bases of the light checks come before the builds
    # less than the reserve of the window's quota left: a head without a review is left to the reader
    at = scene.context.clock().timestamp()
    stand_in, real = reader_app.guard, RateGuard()
    reader_app.guard = real
    real.observe(4990, at + 60.0, now=at, limit=10000)
    real.observe(9900, at + 90.0, now=at, limit=10000)  # neither the fresh other budget of `core` lifts it
    real.observe(9800, at + 3000.0, "graphql", now=at, limit=10000)  # nor the later window of GraphQL
    scene.builds = [built()]
    assert ready_job.run(scene.context) == 0
    assert not real.left_below(ready_job.RESERVE, at + 61.0)  # the reading's window is over
    reader_app.guard = real = RateGuard()
    real.observe(5000, at + 120.0, now=at, limit=10000)  # the reserve is left
    assert ready_job.run(scene.context) == 1
    real.observe(4990, at + 3000.0, "graphql", now=at, limit=10000)  # now GraphQL is below the reserve, `core` is not
    scene.builds = [built()]
    assert ready_job.run(scene.context) == 0
    changed(scene, **FINISHED)
    assert ready_job.run(scene.context) == 1  # a finished one waits for these facts alone
    unnamed = RateGuard()
    unnamed.observe(499, at + 60.0, now=at)
    assert not unnamed.left_below(ready_job.RESERVE, at)  # no answer named the quota yet
    reader_app.guard = low = RateGuard()
    low.observe(199, at + 60.0, now=at, limit=7850)  # only the writer's reserve is left
    passes = len(based)
    changed(scene, **FINISHED)
    scene.builds = [built()]
    assert ready_job.run(scene.context) == 1  # a finished one goes on
    assert len(based) == passes  # and no merge base is read
    low.hold(at + 30.0)  # GitHub answered a rate limit: nothing goes on
    changed(scene, **FINISHED)
    scene.builds = [built()]
    assert ready_job.run(scene.context) == 0
    reader_app.guard = stand_in
    reader_app.guard.paused_until = lambda _at: 1.0
    changed(scene, ci="pending")
    scene.builds = [built()]
    assert ready_job.run(scene.context) == 0
    assert scene.builds  # a paused guard builds nothing, whatever waits
    assert ready_job.JOB.wakeable
    assert ready_job.JOB.interval_seconds <= MERGE_SECONDS


def test_a_wake_begins_the_next_pass_at_once() -> None:
    passes: list[float] = []

    async def run() -> None:
        job = job_runner.Job("test.woken", 3600, lambda _context: passes.append(time.monotonic()), wakeable=True)
        jobs = job_runner.JobRunner([job], None, workers=1, start_offsets=job_runner.no_offsets)
        assert not job_runner.wake("test.woken")
        jobs.start()
        while not passes:
            await asyncio.sleep(0.01)
        await asyncio.to_thread(job_runner.wake, "test.woken")
        async with asyncio.timeout(MERGE_SECONDS):
            while len(passes) < 2:
                await asyncio.sleep(0.01)
        await jobs.stop()
        assert not job_runner.wake("test.woken")

    asyncio.run(run())


def test_a_pass_asks_for_an_earlier_next_one_once() -> None:
    """`next_pass`: the loop waits as long as its pass asked for, once and never beyond the interval, and a pass that
    asks for nothing is followed after the interval."""
    passes: list[float] = []

    def one(_context: object) -> None:
        passes.append(time.monotonic())
        if len(passes) == 1:
            job_runner.next_pass("test.woken", 9000)
            job_runner.next_pass("test.woken", 0.1)

    async def run() -> None:
        job_runner.next_pass("test.woken", 0.0)
        assert "test.woken" not in job_runner._NEXT, "no loop, nothing kept"
        job = job_runner.Job("test.woken", 3600, one, wakeable=True)
        jobs = job_runner.JobRunner([job], None, workers=1, start_offsets=job_runner.no_offsets)
        jobs.start()
        async with asyncio.timeout(MERGE_SECONDS):
            while len(passes) < 2:
                await asyncio.sleep(0.01)
        await asyncio.sleep(0.3)
        await jobs.stop()

    asyncio.run(run())
    assert len(passes) == 2
    assert passes[1] - passes[0] >= 0.05


def test_a_change_and_an_unreadable_repository_name_the_outdated_views_to_the_decision_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """KONZEPT E-105: `told.announce` and `told.outdated` begin the pass that marks the stored views; in the mirror
    process they tell the hub, whose own announcement does it."""
    woken: list[str] = []
    named: list[object] = []
    monkeypatch.setattr("agent_hub.evaluation.decide.outdated", lambda: woken.append("decide"))
    monkeypatch.setattr("agent_hub.evaluation.decide.again", lambda *key: named.append(key))
    monkeypatch.setattr("agent_hub.pulls.told.wake", lambda _job: True)
    keys = [(UUID(int=5), 1), (UUID(int=5), 2)]
    told_area.announce(iter(keys))
    told_area.outdated()
    assert (woken, named) == (["decide"] * 2, keys)
    relayed: list[object] = []
    monkeypatch.setattr(told_area, "_RELAY", [relayed.append])
    monkeypatch.setattr(told_area, "_RELAY_OUTDATED", [lambda: relayed.append("views")])
    told_area.outdated()
    assert (relayed, woken) == (["views"], ["decide"] * 2), "no announcement, which would begin other jobs as well"


@pytest.mark.parametrize("brought", [built(), hubfacts.Unbuilt("config_invalid")], ids=["built", "failed"])
def test_a_build_names_its_pull_request_to_the_decision_job_once_its_facts_are_kept(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, brought: Any
) -> None:
    """KONZEPT E-105, Review 2 of #4664. Red before: what a build says reached the page with the job's next cycle."""
    scene = told_scene(checkpoints, monkeypatch)
    monkeypatch.setattr("agent_hub.pulls.told.AGAIN_S", ())
    named: list[Any] = []
    kept_rows = "SELECT failure FROM hub.core_pull_facts WHERE number = %s"
    monkeypatch.setattr(
        "agent_hub.evaluation.decide.again",
        lambda *key: named.append((key, scene.desk.rows(kept_rows, support.NUMBER))),
    )
    _row(scene, support.NUMBER, **FINISHED)
    assert lane(scene, brought) == 1
    failure = None if isinstance(brought, hubfacts.Built) else "config_invalid"
    assert named == [((scene.repo.id, support.NUMBER), [(failure,)])]


@pytest.mark.parametrize("after", [0.0, 0.2])
def test_a_wake_ends_the_delay_before_the_first_pass(after: float) -> None:
    """Red on the old state: the job took wakes only after its first delay, so a merge ordered right after a start of
    the hub waited it out."""
    passes: list[float] = []

    async def run() -> float:
        job = job_runner.Job(
            "test.woken",
            3600,
            lambda _context: passes.append(time.monotonic()),
            initial_delay_seconds=3600,
            wakeable=True,
        )
        jobs = job_runner.JobRunner([job], None, workers=1, start_offsets=job_runner.no_offsets)
        jobs.start()
        await asyncio.sleep(0.05)
        assert not passes
        began = time.monotonic()
        assert job_runner.wake("test.woken", after=after)
        async with asyncio.timeout(MERGE_SECONDS):
            while not passes:
                await asyncio.sleep(0.01)
        await jobs.stop()
        return passes[0] - began

    assert asyncio.run(run()) >= after - 0.05


def test_a_stop_during_the_first_delay_ends_a_wakeable_job_without_a_pass() -> None:
    passes: list[float] = []

    async def run() -> None:
        job = job_runner.Job(
            "test.woken",
            3600,
            lambda _context: passes.append(time.monotonic()),
            initial_delay_seconds=3600,
            wakeable=True,
        )
        jobs = job_runner.JobRunner([job], None, workers=1, start_offsets=job_runner.no_offsets)
        jobs.start()
        async with asyncio.timeout(MERGE_SECONDS):
            while "test.woken" not in job_runner._LOOPS:
                await asyncio.sleep(0.01)
            await jobs.stop()

    asyncio.run(run())
    assert passes == []
    assert "test.woken" not in job_runner._LOOPS
    assert not job_runner.wake("test.woken")


@pytest.mark.parametrize("after", [0.0, 0.2])
def test_a_wake_on_a_closed_loop_answers_that_none_runs(monkeypatch: pytest.MonkeyPatch, after: float) -> None:
    """The process ends while a job is still registered: whoever wakes it goes on."""
    loop = asyncio.new_event_loop()
    loop.close()
    monkeypatch.setitem(job_runner._LOOPS, "test.woken", (loop, asyncio.Event()))
    assert not job_runner.wake("test.woken", after=after)


def delivered(
    scene: Scene, status: str, conclusion: str | None, seq: int, check: tuple[int, str] = (50, "test")
) -> list[handoff.Read]:
    """GitHub's delivery `seq` of a check run of the scene's head, written as the webhook's request writes it; what
    it hands off after its commit."""
    repo = Repo("Invented-Org", "Invented-Core", 7, 70, "Organization", False, "develop", None, 0)
    now = scene.desk.hub.clock.advance(5)
    run = CheckRun(*check, HEAD, status, conclusion)
    payload = gh.check_run(repo, run, "completed" if conclusion else "created", 1500 + seq, [support.NUMBER])
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        return handoff.hand_off_safely(connection, "check_run", payload, seq, now)


def test_a_further_failed_check_is_built_at_once_while_the_facts_do_not_say_it(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GitHub's deliveries: the overall state of the checks says `failure` already and stays so, the kept facts still
    say `success`; the second failed check hands the head to the job, which builds it exactly once."""
    scene = told_scene(checkpoints, monkeypatch)
    clock = scene.desk.hub.clock
    clock.advance((datetime.now(UTC) - clock()).total_seconds())  # the scene's row was read at the database's time
    _row(scene, support.NUMBER, **FINISHED, review1_head_sha=HEAD, review2_head_sha=HEAD)
    delivered(scene, "completed", "failure", 1)
    states = "SELECT p.ci, f.facts ->> 'checks' FROM hub.core_pull p JOIN hub.core_pull_facts f USING (repo_id, number)"
    _kept(scene, support.NUMBER, built=clock(), changed=False, facts='{"checks": "success"}')
    assert (scene.desk.rows(states), lane(scene)) == ([("failure", "success")], 0)
    handoff.enqueue(delivered(scene, "completed", "failure", 2, (51, "lint")), DirtyQueue())
    assert lane(scene, built({**built().facts, "checks": "failure"})) == 1
    assert scene.desk.rows(states) == [("failure", "failure")]
    assert (TOLD.known(), lane(scene)) == ({}, 0)


def test_the_last_check_reaches_the_executor_through_the_jobs_in_time(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole way in the running jobs: GitHub's delivery of the last check is written and wakes `pulls.ready`, its
    build is decided, and the order wakes the hub's own executor job, which merges, all within 5 seconds and without a
    pass of either job by its interval."""
    scene = told_scene(checkpoints, monkeypatch)
    kept(checkpoints)
    policy.set_hand_over(True)
    reader_app: Any = scene.reader.app
    own = SimpleNamespace(guard=None, rest=reader_app.rest)
    monkeypatch.setattr("agent_hub.github_access.client_for", lambda _config, **_named: own)
    monkeypatch.setattr(ready_job._Lane, "app", None)
    monkeypatch.setattr(ready_job._Lane, "loop", None)
    monkeypatch.setitem(pull_reader._state, "reader", scene.reader)
    scene.context.config = SimpleNamespace(features=Switches("dev", frozenset({MERGE_EXECUTOR})))
    monkeypatch.setattr(merging_jobs._Wired, "done", True)
    monkeypatch.setattr(merging_jobs._Wired, "scope", None)
    writer = Writer()
    policy.configure(assessor=Engine(), writer_=writer)
    clock = scene.desk.hub.clock
    clock.advance((datetime.now(UTC) - clock()).total_seconds())  # the scene's row was read at the database's time
    # the delivery derives from the heads of the reviews that they are of the pull request's head
    _row(scene, support.NUMBER, **FINISHED, review1_head_sha=HEAD, review2_head_sha=HEAD)
    delivered(scene, "in_progress", None, 1)
    columns = "SELECT ci FROM hub.core_pull WHERE number = %s"
    assert scene.desk.rows(columns, support.NUMBER) == [("pending",)]
    _kept(scene, support.NUMBER, built=scene.desk.hub.clock(), changed=False, facts='{"checks": "pending"}')
    scene.builds = [built()]
    jobs = [
        replace(job, interval_seconds=3600, initial_delay_seconds=3600)  # neither runs without a wake
        for job in (ready_job.JOB, *merging_jobs.JOBS)
    ]

    async def run() -> float:
        runner = job_runner.JobRunner(jobs, scene.context, workers=2, start_offsets=job_runner.no_offsets)
        runner.start()
        await asyncio.sleep(0.05)
        started = time.monotonic()
        handoff.enqueue(delivered(scene, "completed", "success", 2), DirtyQueue())
        try:
            async with asyncio.timeout(3 * MERGE_SECONDS):
                while not writer.calls:
                    await asyncio.sleep(0.01)
            return time.monotonic() - started
        finally:
            await runner.stop()

    assert asyncio.run(run()) < MERGE_SECONDS
    assert scene.desk.rows(columns, support.NUMBER) == [("success",)]
    [(ident, state)] = scene.desk.rows("SELECT id::text, state FROM hub.merge_request")
    assert writer.calls == [(ident, HEAD, "squash")]
    assert state == "merged"


# --------------------------------------------------------------------------------------------- the waiting reason


READ = reads.Read(
    mapped=True, listed=True, reader="ok", pull_read=True, repo="DFXswiss/app", base="develop",
    draft=False, review1=True, review2=True, ci="success", conflict=False,
)  # fmt: skip


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({}, "not_read_yet"),
        ({"from_admin": False, "draft": True}, "not_admin"),
        ({"draft": True, "review1": False}, "draft"),
        ({"review1": False, "review2": False}, "review1"),
        ({"review2": False, "ci": "pending"}, "review2"),
        ({"review2": False, "review2_after": "develop"}, "not_read_yet"),  # by the setting Review 2 follows the merge
        ({"ci": "pending"}, "checks"),
        ({"ci": "failure"}, "checks"),
        ({"conflict": True}, "not_mergeable"),
        ({"build_failure": "config_invalid", "ci": "pending"}, "read_failed"),
    ],
)
def test_without_fresh_facts_the_missing_condition_is_named(changes: dict[str, Any], reason: str) -> None:
    selfmerge.bind(Switches("dev", frozenset({HUB_SELF_MERGE})))
    assert reads.reason_of(replace(READ, **changes))[0] == reason


def test_a_persons_merge_order_covers_whose_pull_request_it_is() -> None:
    selfmerge.bind(Switches("dev", frozenset({HUB_SELF_MERGE})))
    assert reads.reason_of(replace(READ, from_admin=False, ci="pending"), ordered=True)[0] == "checks"


def test_without_the_hubs_own_merge_the_reason_stays() -> None:
    assert reads.reason_of(replace(READ, ci="pending")) == ("not_read_yet", {})
