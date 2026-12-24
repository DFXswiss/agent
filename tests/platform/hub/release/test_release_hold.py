"""U-HUB-release (ADR-1821 section 7): a release waits for its GitHub approval as GitHub really answers, with the hub's
own build of the facts (`hubfacts.build`), its assessment (`HubAssessor`, `KeptCriteria`) and its executor. GitHub
answers `mergeable_state` `blocked` while the required review is missing; that is no conflict, so the request waits and
merges once the approval counts. A real conflict, a red or missing required check and any other protection refuse at
once. The reviews of the head are those the build read, as before the switch `records_decide` (`review_columns`).

Red on the old state: `blocked` failed `not_mergeable` beside `approvals_missing`, and the request ended `refused` in
its first pass (`test_a_blocked_release_waits_for_its_approval_and_then_merges`)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.automerge import hubfacts, review_columns
from agent_hub.crypto.encoding import format_time
from agent_hub.mergepolicy import engine, inputs
from agent_hub.mergepolicy.constraints import KeptCriteria
from agent_hub.merging import executor, policy
from agent_hub.pulls.github_app import GitHubAppError
from agent_hub.release import gate, merge_word
from tests.platform.hub.automerge import test_hubfacts_build as github
from tests.platform.hub.automerge.test_executor_handover import kept
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.mergepolicy.corpus import CONFIGS, REPOS
from tests.platform.hub.merging.support import Writer
from tests.platform.hub.release.support import HEAD, NUMBER, facts, github_facts
from tests.platform.hub.release.test_release_review import STEP, Release, changed_before

REPO = "DFXswiss/agent"
RULES = [
    {"type": "deletion"},
    {"type": "non_fast_forward"},
    {"type": "pull_request", "parameters": {"required_approving_review_count": 1, "allowed_merge_methods": ["merge"]}},
    {"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "release gate"}]}},
]
WAITS = ("queued", policy.REVIEW_PENDING)


@pytest.fixture(params=[0, 1])
def asked(request: pytest.FixtureRequest, checkpoints: Checkpoints) -> int:
    """The approvals the workgroup's own criteria ask for: with none the assessment names only `not_mergeable`."""
    kept(checkpoints, approvals=request.param)
    return int(request.param)


class GitHub:
    """The release pull request at GitHub; `build` keeps the reader's facts of it as they are now."""

    def __init__(self, checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
        for name, value in (("REPO", REPO), ("NUMBER", NUMBER), ("HEAD", HEAD)):
            monkeypatch.setattr(github, name, value)  # its `world`, `pull` and `Answers` read them when called
        monkeypatch.setattr(hubfacts, "_rules", github.Rules().modules)
        monkeypatch.setattr(review_columns, "_BOUND", [False])
        self.checkpoints = checkpoints
        self.world = github.world()
        self.root = f"/repos/{REPO}"
        self.world.files[".github/pr-guard.json"] = (CONFIGS / str(REPOS[0].config_file)).read_text()
        self.world.answers[self.root]["allow_merge_commit"] = True
        self.world.answers[f"{self.root}/rules/branches/main"] = list(RULES)
        self.world.answers[f"{self.root}/pulls/{NUMBER}/reviews"] = []
        self.gate("success")
        self.answers(True, "blocked")

    def answers(self, mergeable: bool | None, state: str) -> None:
        side = {"repo": {"full_name": REPO, "default_branch": "develop"}}
        self.world.pulls = [
            github.pull(
                mergeable=mergeable,
                mergeable_state=state,
                head={"sha": HEAD, "ref": "staging", **side},
                base={"ref": "main", **side},
            )
        ]

    def gate(self, state: str | None) -> None:
        statuses = [{"context": "agent/migrations", "state": "success"}]
        statuses += [] if state is None else [{"context": "release gate", "state": state}]
        self.world.answers[f"{self.root}/commits/{HEAD}/status"] = {"statuses": statuses, "total_count": len(statuses)}

    def approve(self, at: datetime) -> None:
        self.world.answers[f"{self.root}/pulls/{NUMBER}/reviews"] = [
            {"id": 1, "user": {"login": "dev-one"}, "state": "APPROVED", "commit_id": HEAD}
            | {"submitted_at": format_time(at)}
        ]

    def build(self) -> None:
        async def built() -> hubfacts.Built:
            now = self.checkpoints.outbox.hub.clock()
            found = await hubfacts.build(self.world, REPO, NUMBER, protected=(), now=now)
            return await inputs.with_inputs(self.world, REPO, found)

        github_facts(self.checkpoints, asyncio.run(built()).facts)


class Scene:
    """An ordered release, GitHub and the hub's own executor with its own assessor."""

    def __init__(self, checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, *, sealed: bool = True) -> None:
        self.release = Release(checkpoints)
        self.github = GitHub(checkpoints, monkeypatch)
        self.github.build()
        self.envelope = self.release.ordered(gate.REQUIRED, sealed=sealed)
        self.release.desk.execute("UPDATE hub.merge_request SET policy_version = %s", engine.VERSION)
        self.writer = Writer()
        hub = self.release.hub
        self.assessor = engine.HubAssessor(hub.pool, hub.clock, criteria_on_hub=True, criteria=KeptCriteria(hub.clock))

    def run(self, *, build: bool = True) -> tuple[Any, ...]:
        """The reader builds the facts anew, then the executor's next pass."""
        hub = self.release.hub
        hub.clock.advance(STEP)
        if build:
            self.github.build()
        hub.clock.advance(STEP)
        executor.run_pass(hub.pool, hub.clock, assessor=self.assessor, writer=self.writer)
        [row] = self.release.desk.rows("SELECT state, reason FROM hub.merge_request")
        return tuple(row)

    def blockers(self) -> set[str]:
        [(found,)] = self.release.desk.rows("SELECT blockers FROM hub.merge_request")
        return set(found)


@pytest.mark.parametrize("sealed", [True, False])
def test_a_blocked_release_waits_for_its_approval_and_then_merges(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, asked: int, sealed: bool
) -> None:
    scene = Scene(checkpoints, monkeypatch, sealed=sealed)
    assert scene.run() == WAITS
    assert scene.run() == WAITS  # built anew, still without the review
    if sealed:
        assert scene.release.answer(scene.envelope, "given") == (200, {})
    scene.github.approve(scene.release.hub.clock())
    assert scene.run() == WAITS  # GitHub has not taken the approval into account yet
    assert scene.writer.calls == []
    scene.github.answers(True, "clean")
    assert scene.run() == ("merged", None)
    assert [(head, method) for _id, head, method in scene.writer.calls] == [(HEAD, "merge")]


def test_a_merge_github_still_computes_is_read_again(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, asked: int
) -> None:
    """The approval stands and GitHub is computing: no event follows, so the executor makes the reader look again."""
    scene = Scene(checkpoints, monkeypatch)
    scene.github.answers(None, "unknown")
    assert scene.run() == WAITS
    scene.github.approve(scene.release.hub.clock())
    changed_before(scene.release, owner)
    assert scene.run() == WAITS
    assert scene.release.desk.rows("SELECT changed_at FROM hub.core_pull WHERE number = %s", NUMBER) == [
        (scene.release.hub.clock(),)
    ]
    scene.github.answers(True, "clean")
    assert scene.run() == ("merged", None)


def _conflict(scene: Scene) -> None:
    scene.github.answers(False, "dirty")


def _behind(scene: Scene) -> None:
    scene.github.answers(True, "behind")


def _red(scene: Scene) -> None:
    scene.github.gate("failure")


def _pending(scene: Scene) -> None:
    scene.github.gate("pending")


def _missing(scene: Scene) -> None:
    scene.github.gate(None)


@pytest.mark.parametrize("review_first", [True, False])
@pytest.mark.parametrize("checks", [_red, _pending, _missing])
def test_checks_that_are_not_green_hold_the_merge_and_never_the_review(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, asked: int, checks: Any, review_first: bool
) -> None:
    """The checks turned since the approval, whose GitHub approval is given before and after the executor looked; the
    review replaces no check, also when GitHub itself would merge."""
    scene = Scene(checkpoints, monkeypatch)
    checks(scene)
    assert [found[1:3] for found in scene.release.requests()] == [("github.release_review", "pending")]
    if not review_first:
        assert scene.run()[0] == "refused"
    assert scene.release.answer(scene.envelope, "given") == (200, {})
    assert scene.release.shown()["state"] == "given"
    scene.github.approve(scene.release.hub.clock())
    scene.github.answers(True, "clean")
    assert scene.run()[0] == "refused"
    assert "release_gate" in scene.blockers()
    assert scene.writer.calls == []


def _other_rule(scene: Scene) -> None:
    scene.github.world.answers[f"{scene.github.root}/rules/branches/main"] = [*RULES, {"type": "required_signatures"}]


def _unread(scene: Scene) -> None:
    scene.github.world.answers[f"{scene.github.root}/rules/branches/main"] = GitHubAppError("not_found", 404)


def _approved_and_still_blocked(scene: Scene) -> None:
    """An unresolved conversation, for example: the approval counts, and GitHub blocks all the same."""
    scene.github.approve(scene.release.hub.clock() - timedelta(minutes=10))


HELD = {
    _conflict: merge_word.CONFLICT,
    _behind: merge_word.BEHIND,
    _red: merge_word.REVIEW,
    _missing: merge_word.REVIEW,
    _other_rule: merge_word.BLOCKED,
    _unread: merge_word.BLOCKED,
    _approved_and_still_blocked: merge_word.BLOCKED,
}
"""What GitHub's word on the merge means for each (`merge_word.reasons`)."""


@pytest.mark.parametrize("held", HELD)
def test_what_is_not_the_missing_review_refuses_at_once(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, asked: int, held: Any
) -> None:
    scene = Scene(checkpoints, monkeypatch)
    held(scene)
    state, reason = scene.run()
    assert state == "refused", reason
    assert set(HELD.values()) & scene.blockers() == {HELD[held]}  # the true one alone
    assert ("release_gate" in scene.blockers()) == (held in (_red, _missing, _unread))
    assert (reason == "rule_required_signatures") == (held is _other_rule)  # red before: the reason named no rule
    assert scene.writer.calls == []


def test_a_conflict_that_comes_while_it_waits_ends_the_wait(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, asked: int
) -> None:
    scene = Scene(checkpoints, monkeypatch)
    assert scene.run() == WAITS
    _conflict(scene)
    assert scene.run()[0] == "refused"
    assert scene.writer.calls == []


def test_the_wait_of_a_blocked_release_is_bounded(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, asked: int
) -> None:
    scene = Scene(checkpoints, monkeypatch, sealed=False)
    assert scene.run() == WAITS
    scene.release.hub.clock.advance(executor.REVIEW_WAIT_SECONDS)
    facts(checkpoints)
    assert scene.run() == ("refused", policy.APPROVALS_MISSING)
    assert scene.writer.calls == []
