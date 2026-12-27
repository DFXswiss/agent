"""A finished pull request is decided at once (ADR-3487, the case DFXswiss/agent#3449): its Ready keeps the facts of the
same head (`agent_hub.automerge.readied`), a merge state GitHub still computes is read again and never decided on
(`hubfacts.computed`, `decidable`), and what follows a build follows it at once (`hubfacts._follow`).

Red on the old state: the Ready alone built every fact anew, the reader's builds took "not computed yet" for "not
mergeable", and a pass decided only after its last build.

The scene is the one of `test_hubfacts_unchanged`: the real passes of builds against one state of GitHub."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from agent_hub.automerge import hubdecide, hubfacts, readied
from agent_hub.coordinator import jobs as coordinator_jobs
from agent_hub.merging import requests
from agent_hub.pulls import derive
from agent_hub.pulls.github_app import GitHubAppError
from agent_hub.pulls.told import TOLD
from tests.platform.hub.automerge.test_hubfacts_lifecycle import built as finished_build
from tests.platform.hub.automerge.test_hubfacts_requests import HEAD, NUMBER, PULL, REPO, Desk, stored
from tests.platform.hub.automerge.test_hubfacts_told import told_scene
from tests.platform.hub.automerge.test_hubfacts_unchanged import NEXT, OWN, Lane, red
from tests.platform.hub.automerge.test_merge_inputs_lifecycle import FINISHED, _many, _row
from tests.platform.hub.automerge.test_mirrored import AUTHOR, STATES, Scene, State, at
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.ghmirror import test_checks as checks

__all__ = ["stored"]
DRAFT = {"draft": True, "mergeable_state": "draft"}


@pytest.fixture(autouse=True)
def fresh_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    TOLD.clear()
    hubfacts.reset()
    monkeypatch.setattr(hubfacts, "MERGEABLE_WAITS", (0.0, 0.0, 0.0))


class Readied(Lane):
    """The kept facts of a draft, which a delivery then takes out of draft."""

    def __init__(self, stored: Desk, monkeypatch: pytest.MonkeyPatch, state: State | None = None) -> None:
        super().__init__(Scene(stored, monkeypatch, state or State(pull=DRAFT)), monkeypatch)
        self.key = (stored.repo, NUMBER)
        self.scene.reader(review1_on_head=True, review1_result="no_defect")
        self.due()
        self.build()
        facts = self.kept()[0]
        assert (facts["draft"], facts["draft_hold"], facts["mergeable"]) == (True, "none", False)

    def changed_at(self) -> datetime:
        [(found,)] = self.stored.desk.rows("SELECT changed_at FROM hub.core_pull")
        moved: datetime = found
        return moved

    def out_of_draft(self, **answer: Any) -> None:
        """The delivery of the Ready: the mirror, the reader's row and the note (`handoff`), and GitHub's `answer`."""
        self.scene.clock.advance(2)
        self.scene.healthy(ahead=0)
        self.stored.reconciled(self.scene.clock())
        item = {**self.scene.state.item(), "draft": False, "mergeable_state": "clean", "updated_at": at(6)}
        self.github.world.answers[PULL] = {**item, **answer}
        told = {**item, "mergeable": None, "mergeable_state": "unknown"}
        payload = {"action": "ready_for_review", "number": NUMBER, "pull_request": told, "sender": AUTHOR}
        self.stored.deliver(("pull_request", payload))
        before = self.changed_at()
        self.scene.reader(draft=False)
        self.scene.execute(
            "UPDATE hub.core_pull SET changed_at = GREATEST(changed_at, read_at, %s) + interval '1 second'", before
        )
        TOLD.readied(self.key, before, self.changed_at())
        TOLD.tell([self.key])


@pytest.fixture
def draft(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> Readied:
    return Readied(stored, monkeypatch)


@pytest.mark.parametrize("told", [True, False], ids=["event", "reader"])
def test_a_ready_keeps_the_facts_of_the_head_with_one_request(
    draft: Readied, monkeypatch: pytest.MonkeyPatch, told: bool
) -> None:
    before, built, _knew, _failure = draft.kept()
    woken: list[str] = []
    monkeypatch.setattr(requests, "facts_kept", lambda *_: True)
    monkeypatch.setattr(hubfacts, "wake", woken.append)
    draft.out_of_draft()
    assert draft.build(told=told) == 1
    facts, now, knew, failure = draft.kept()
    hold = {name: value for name, value in before["ready_hold"].items() if name != "ready"}
    assert facts == {**before, "draft": False, "mergeable": True, "ready_hold": {**hold, "newest": None}}
    assert (now, knew, failure) == (built, draft.changed_at(), None)  # the time of the build stays the true one
    assert draft.decided[-1] == [draft.key]
    assert woken == [requests.EXECUTE_JOB]  # a live merge request waited for these facts
    draft.due()
    assert draft.build(told=told) > 1  # the next change is built as before


def test_a_carried_ready_says_what_a_whole_build_says(draft: Readied) -> None:
    draft.out_of_draft()
    assert draft.build() == 1
    carried = draft.kept()[0]
    draft.due()
    assert draft.build() > 1
    whole = draft.kept()[0]
    apart = {"ready_hold", "head_at"}
    assert {name: value for name, value in carried.items() if name not in apart} == {
        name: value for name, value in whole.items() if name not in apart
    }


def test_a_head_held_by_the_hubs_own_status_alone_is_mergeable(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    own = checks.status(9, "pending", 2, context=derive.LIGHT_STATUS)
    draft = Readied(stored, monkeypatch, State(pull=DRAFT, statuses=[own]))
    built = draft.kept()[1]
    draft.out_of_draft(mergeable_state="unstable")
    draft.build()
    facts, now, *_rest = draft.kept()
    assert (facts["draft"], facts["mergeable"], now) == (False, True, built)


def another_merge_commit(draft: Readied, *runs: dict[str, Any]) -> None:
    world = draft.github.world
    world.answers[PULL]["merge_commit_sha"] = OWN
    world.answers[f"/repos/{REPO}/commits/{OWN}/status"] = {"sha": OWN, "statuses": [], "total_count": 0}
    world.lists[f"/repos/{REPO}/commits/{OWN}/statuses"] = []
    world.lists[f"/repos/{REPO}/commits/{OWN}/check-runs"] = [run["check_run"] for run in runs]


def test_another_merge_commit_without_a_check_of_its_own_changes_nothing(draft: Readied) -> None:
    built = draft.kept()[1]
    draft.out_of_draft()
    another_merge_commit(draft)
    draft.build()
    facts, now, *_rest = draft.kept()
    assert (facts["draft"], facts["mergeable"], now) == (False, True, built)
    assert draft.stored.desk.rows("SELECT merge_sha FROM hub.core_pull_facts") == [(OWN,)]


def kept_fact(path: str, value: str) -> Callable[[Readied], object]:
    return lambda draft: draft.scene.execute(
        "UPDATE hub.core_pull_facts SET facts = jsonb_set(facts, %s::text[], %s::jsonb)", path, value
    )


def change_then_another(draft: Readied) -> None:
    red(draft)
    draft.changed()


BEFORE: dict[str, Callable[[Readied], object]] = {
    "a check the facts miss": change_then_another,
    "a person's hold": kept_fact("{draft_hold}", '"held"'),
    "a fact that did not read": kept_fact("{light_unread}", "true"),
    "a fork": kept_fact("{fork}", "true"),
}
AFTER: dict[str, Callable[[Readied], object]] = {
    "a check beside it": change_then_another,
    "a push to the base": lambda draft: draft.branch("develop", NEXT),
    "no note": lambda _draft: TOLD.clear(),
    "a restart": lambda _draft: hubfacts.reset(),
    "aged facts": lambda draft: draft.scene.clock.advance(hubfacts.REBUILD_S + 1),
    "a check of the merge commit": lambda draft: another_merge_commit(
        draft, checks.run(9, "completed", 6, conclusion="failure", name="test", sha=OWN)
    ),
}
ANSWERS: dict[str, dict[str, Any]] = {
    "a body": {"body": "EN:\nAnother text."},
    "a title": {"title": "Another title"},
    "a label": {"labels": [{"id": 4, "name": "ci", "color": "ededed"}]},
    "a comment": {"comments": 4},
    "still a draft": {"draft": True},
}
"""What GitHub answers although no delivery of it arrived yet."""


@pytest.mark.parametrize("name", [*BEFORE, *AFTER, *ANSWERS])
def test_every_other_change_and_every_doubt_builds_again(draft: Readied, name: str) -> None:
    built = draft.kept()[1]
    BEFORE.get(name, lambda _draft: None)(draft)
    draft.out_of_draft(**ANSWERS.get(name, {}))
    AFTER.get(name, lambda _draft: None)(draft)
    assert draft.build() > 1
    assert built < draft.kept()[1] == draft.scene.clock()


def test_a_change_during_the_read_is_never_taken_for_known(draft: Readied, monkeypatch: pytest.MonkeyPatch) -> None:
    plain, built = hubfacts._ready_answer, draft.kept()[1]

    async def answer(*args: Any) -> Any:
        draft.changed()
        return await plain(*args)

    monkeypatch.setattr(hubfacts, "_ready_answer", answer)
    draft.out_of_draft()
    assert draft.build() > 1
    _facts, now, knew, _failure = draft.kept()
    assert now > built
    assert knew < draft.changed_at()  # the change is not in these facts: they decide nothing and are built again


@pytest.mark.parametrize("code", ["unavailable", "rate_limited"])
def test_a_read_that_fails_builds_or_ends_the_pass(draft: Readied, monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    async def answer(*_args: Any) -> Any:
        raise GitHubAppError(code)

    monkeypatch.setattr(hubfacts, "_ready_answer", answer)
    draft.out_of_draft()
    if code == "unavailable":
        assert draft.build() > 1
        assert draft.kept()[0]["draft"] is False
        return
    with pytest.raises(GitHubAppError, match=code):  # a hold of the budget: nothing else is asked
        draft.build()
    assert draft.kept()[0]["draft"] is True


def test_the_memory_of_the_drafts_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(readied, "DRAFTED_MAX", 2)
    drafts, repo, now = readied.Drafts(), uuid4(), datetime.now().astimezone()
    one = readied.Drafted("", "", "develop", NEXT, None, now)
    for number in range(3):
        drafts.keep((repo, number), one)
    assert [drafts.of((repo, number)) for number in range(3)] == [None, one, one]
    drafts.keep((repo, 2), None)
    assert drafts.of((repo, 2)) is None
    drafts.clear()
    assert drafts.of((repo, 1)) is None


def test_the_digest_leaves_out_what_a_ready_changes_alone() -> None:
    said = {"state": "open", "draft": True, "mergeable": None, "updated_at": "1", "labels": [{"name": "b"}, {}]}
    same = {**said, "draft": False, "mergeable": True, "updated_at": "2", "labels": [{}, {"name": "b"}]}
    assert readied.digest(said) == readied.digest(same)
    assert readied.digest(said) != readied.digest({**said, "labels": None})


# ------------------------------------------------------------------------------------------- the merge state of GitHub


def computing(lane: Lane, monkeypatch: pytest.MonkeyPatch, nulls: int) -> list[bool]:
    """GitHub answers `mergeable` null `nulls` times, then that it can merge; one entry per read of the pull request."""
    asked: list[bool] = []
    plain, item = lane.github.rest, dict(lane.github.world.answers[PULL])

    async def rest(path: str, params: Any = None, *, keep: bool = True) -> Any:
        if path.lower() == PULL.lower():
            known = len(asked) >= nulls
            asked.append(known)
            state = ("clean", True) if known else ("unknown", None)
            lane.github.world.answers[PULL] = {**item, "mergeable_state": state[0], "mergeable": state[1]}
        return await plain(path, params, keep=keep)

    monkeypatch.setattr(lane.github, "rest", rest)
    return asked


@pytest.fixture
def lane(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> Lane:
    found = Lane(Scene(stored, monkeypatch, STATES["reviewed"]), monkeypatch)
    found.scene.reader(review1_on_head=True, review1_result="no_defect")
    return found


@pytest.mark.parametrize("told", [True, False], ids=["event", "reader"])
def test_a_merge_state_github_computes_is_read_again_in_the_same_build(
    lane: Lane, monkeypatch: pytest.MonkeyPatch, told: bool
) -> None:
    asked = computing(lane, monkeypatch, 2)
    lane.due()
    if told:
        TOLD.tell([(lane.stored.repo, NUMBER)])
    lane.build(told=told)
    facts = lane.kept()[0]
    assert facts["mergeable"] is True
    assert hubfacts.MERGEABLE_UNREAD not in facts
    assert asked[:3] == [False, False, True]


def test_a_merge_state_never_computed_is_no_decision_and_is_built_once_more(
    lane: Lane, monkeypatch: pytest.MonkeyPatch
) -> None:
    most = len(hubfacts.MERGEABLE_WAITS) + 1
    asked = computing(lane, monkeypatch, most)
    lane.due()
    lane.build()
    facts = lane.kept()[0]
    assert (facts["mergeable"], facts[hubfacts.MERGEABLE_UNREAD]) == (False, True)
    assert asked[:most] == [False] * most
    assert len(asked) <= most + 1  # bounded: at most the look for a moved head beside them
    now = lane.scene.clock()
    row = (HEAD, HEAD, facts, None, now, now, now, "ok", None, None)
    assert hubfacts.fresh(row, now)
    assert not hubfacts.decidable(row, now)
    key = (lane.stored.repo, NUMBER)
    assert set(TOLD.asked()) == {key}  # no event names it: the hub builds it once more by itself
    lane.scene.clock.advance(1)
    lane.build(told=True)
    facts = lane.kept()[0]
    assert facts["mergeable"] is True
    assert hubfacts.MERGEABLE_UNREAD not in facts
    assert hubfacts.decidable((*row[:2], facts, *row[3:]), now)


def test_a_conflict_github_computed_is_a_decision(lane: Lane) -> None:
    lane.github.world.answers[PULL].update(mergeable=False, mergeable_state="dirty")
    lane.due()
    lane.build()
    facts = lane.kept()[0]
    assert facts["mergeable"] is False
    assert hubfacts.MERGEABLE_UNREAD not in facts


def test_a_repeated_read_that_fails_leaves_the_state_not_computed() -> None:
    calls: list[str] = []

    async def again(path: str) -> Any:
        calls.append(path)
        raise GitHubAppError("unavailable")

    read, pull = SimpleNamespace(waited=set(), again=again), {"state": "open", "mergeable": None}
    assert asyncio.run(hubfacts.computed(read, "/p", pull)) is pull
    assert calls == ["/p"] * len(hubfacts.MERGEABLE_WAITS)
    assert asyncio.run(hubfacts.computed(read, "/p", pull)) is pull  # once per pull request and pass
    assert len(calls) == len(hubfacts.MERGEABLE_WAITS)


# ------------------------------------------------------------------------------------------------ right after a build


def test_the_reader_decides_each_finished_pull_request_right_after_its_build(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = told_scene(checkpoints, monkeypatch)
    _many(scene, 3)
    _row(scene, NUMBER, **FINISHED)
    decided: list[int] = []

    def decide(*_args: Any, pulls: list[Any]) -> int:
        decided.append(len(scene.built))
        return len(pulls)

    monkeypatch.setattr(hubfacts, "CONCURRENT", 1)
    monkeypatch.setattr(hubdecide, "decide_finished", decide)
    scene.builds = [finished_build() for _ in range(9)]
    app: Any = scene.reader.app
    kept = asyncio.run(hubfacts.build_due(scene.context, app, {scene.repo.id: scene.repo.org_id}))
    assert kept > 1
    assert decided == list(range(1, kept + 1))


@pytest.mark.parametrize("told", [True, False], ids=["event", "reader"])
def test_the_coordinator_steps_after_the_decision(lane: Lane, monkeypatch: pytest.MonkeyPatch, told: bool) -> None:
    monkeypatch.setattr(hubfacts, "_step", lambda _context, job: lane.decided.append(("step", job.pull.number)))
    lane.due()
    TOLD.tell([(lane.stored.repo, NUMBER)])
    lane.build(told=told)
    assert lane.decided == [[(lane.stored.repo, NUMBER)], ("step", NUMBER)]


@pytest.mark.parametrize(("coordinated", "changed", "steps"), [(True, True, 1), (False, True, 0), (True, False, 0)])
def test_only_a_change_of_a_coordinators_pull_request_is_a_step(
    monkeypatch: pytest.MonkeyPatch, coordinated: bool, changed: bool, steps: int
) -> None:
    stepped: list[Any] = []
    monkeypatch.setattr(coordinator_jobs, "step_pull", lambda _context, key: stepped.append(key))
    repo = UUID(int=3)
    pull = SimpleNamespace(coordinated=coordinated, changed=changed, repo_id=repo, number=7)
    job: Any = SimpleNamespace(pull=pull)
    hubfacts._step(None, job)
    assert stepped == [(repo, 7)] * steps


def test_the_facts_of_a_draft_are_never_older_than_a_rebuild(draft: Readied) -> None:
    """The bound of the kept time: `REBUILD_S` lies well within `MAX_AGE_S`, so what is kept is still decided on."""
    draft.out_of_draft()
    draft.build()
    age = draft.scene.clock() - draft.kept()[1]
    assert age < timedelta(seconds=hubfacts.REBUILD_S) < timedelta(seconds=hubfacts.MAX_AGE_S)
