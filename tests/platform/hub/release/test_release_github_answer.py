"""U-HUB-release (ADR-1821 section 12): what GitHub really answers for the release pull request - `clean`, `unstable`,
`blocked`, `behind`, a conflict, nothing computed yet -, built by the hub's own reader (`hubfacts.build`), read by the
page, the approval route and the merge executor, each naming the same true reason.

Red on the old state: only `clean` was mergeable, so `unstable` and `blocked` refused every release as a conflict that
does not exist, and the exception for red checks never took effect."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from agent_hub.automerge import hubfacts, review_columns
from agent_hub.release import exception, merge_word
from tests.platform.hub.automerge import test_hubfacts_build as builds
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.test_merge_constraints import keep
from tests.platform.hub.release.support import HEAD, NUMBER, RED, overview_row
from tests.platform.hub.release.test_release_exception import Release, _green

READ = ("mergeable", hubfacts.GITHUB_MERGE, "approvals", "changes_requested")
"""The facts of GitHub's merge answer and of its reviews, as the build makes them."""
REQUIRED: dict[str, Any] = {"required": ("unit",)}
REVIEW = {"approvals": 1}


@pytest.fixture
def release(checkpoints: Checkpoints) -> Release:
    return Release(checkpoints)


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> Any:
    """`answers(release, mergeable, word, approved=…)`: the reader builds the facts of the release pull request from
    this answer of GitHub and keeps them."""
    monkeypatch.setattr(builds, "REPO", "dfxswiss/agent")
    monkeypatch.setattr(builds, "NUMBER", NUMBER)
    monkeypatch.setattr(builds, "HEAD", HEAD)
    monkeypatch.setattr(hubfacts, "_rules", builds.Rules().modules)

    def answers(release: Release, mergeable: bool | None, word: str, approved: bool = False) -> None:
        read = builds.world()
        base = "/repos/dfxswiss/agent"
        read.answers[f"{base}/rules/branches/main"] = []
        if not approved:
            read.answers[f"{base}/pulls/{NUMBER}/reviews"] = []
        head = {"sha": HEAD, "ref": "staging", "repo": {"full_name": "DFXswiss/agent"}}
        main = {"ref": "main", "repo": {"default_branch": "develop"}}
        read.pulls = [builds.pull(mergeable=mergeable, mergeable_state=word, head=head, base=main)]
        with monkeypatch.context() as patch:
            # the stand-in of the guard reads review comments alone; which reviews decide does not touch `READ`
            patch.setattr(review_columns, "_BOUND", [False])
            built = asyncio.run(hubfacts.build(read, "dfxswiss/agent", NUMBER, protected=(), now=builds.NOW)).facts
        release.checkpoints.outbox.desk.execute(
            "UPDATE hub.core_pull_facts SET facts = facts || %s::jsonb WHERE number = %s",
            json.dumps({name: built[name] for name in READ}),
            NUMBER,
        )

    return answers


def test_a_green_release_goes_on_with_clean_and_unstable(release: Release, github: Any) -> None:
    """`unstable` on a green head: a status the hub does not count (its own `agent/hub`) did not pass at GitHub."""
    _green(release.checkpoints)
    for word in ("clean", "unstable"):
        github(release, True, word)
        assert release.page()["lock"] is None
    release.order(None)
    assert release.stored() == []
    keep(release.checkpoints)
    assert [row[0] for row in release.run()[1]] == ["merged"]


@pytest.mark.parametrize("approved", [False, True], ids=["no review rule", "a review GitHub asks for is given"])
def test_the_exception_takes_effect_with_githubs_unstable(release: Release, github: Any, approved: bool) -> None:
    overview_row(release.checkpoints, approvals=int(approved))
    github(release, True, "unstable", approved)
    page = release.page()
    assert (page["lock"], page["exception"]) == ("checks_red", {"reason": None, "checks": []})
    release.order()
    keep(release.checkpoints)
    writer, rows = release.run()
    assert [(head, method) for _id, head, method in writer.calls] == [(HEAD, "merge")]
    assert [row[0] for row in rows] == ["merged"]


CAUSES: dict[str, tuple[bool | None, str, dict[str, Any], bool, str]] = {
    "a missing review": (True, "blocked", REVIEW, False, merge_word.REVIEW),
    "a missing review beside a required check": (True, "blocked", {**REVIEW, **REQUIRED}, False, merge_word.REVIEW),
    "a cause the hub cannot name": (True, "blocked", {}, False, merge_word.BLOCKED),
    "a cause beside the given review": (True, "blocked", REVIEW, True, merge_word.BLOCKED),
    "behind": (True, "behind", {}, False, merge_word.BEHIND),
    "a draft since": (True, "draft", {}, False, merge_word.DRAFT),
    "a conflict": (False, "dirty", {}, False, merge_word.CONFLICT),
    "not computed": (None, "unknown", {}, False, merge_word.UNCLEAR),
    "a word the hub does not know": (True, "has_hooks", {}, False, merge_word.UNCLEAR),
}


CASES = [
    pytest.param(cause, green, id=f"{cause}, {'green' if green else 'red'}")
    for cause, (_mergeable, _word, rules, _approved, _reason) in CAUSES.items()
    for green in (True, False)
    if not (green and "required" in rules)  # a green head has no open required check
]


@pytest.mark.parametrize(("cause", "green"), CASES)
def test_the_page_the_route_and_the_executor_name_githubs_true_reason(
    release: Release, github: Any, cause: str, green: bool
) -> None:
    mergeable, word, rules, approved, reason = CAUSES[cause]
    names = None if green else RED
    if green:
        _green(release.checkpoints)
    github(release, mergeable, word, approved)
    overview_row(release.checkpoints, **rules)
    page = release.page()
    assert (page["lock"], page["exception"]) == (reason, None)
    assert release.reason(release.give(exception=names)) == reason
    # GitHub's answer turned to this one only after the approval
    overview_row(release.checkpoints)
    github(release, True, "clean" if green else "unstable")
    release.order(names)
    github(release, mergeable, word, approved)
    overview_row(release.checkpoints, **rules)
    keep(release.checkpoints)
    writer, [(state, _reason, blockers)] = release.run()
    assert (writer.calls, state) == ([], "refused")
    assert reason in blockers
    assert (merge_word.CONFLICT in blockers) is (reason == merge_word.CONFLICT)


def test_a_red_check_github_requires_is_the_reason_of_its_blocked(release: Release, github: Any) -> None:
    release.order()
    overview_row(release.checkpoints, **REQUIRED)
    github(release, True, "blocked")
    page = release.page()
    assert (page["lock"], page["exception"]) == ("checks_red", {"reason": exception.REQUIRED, "checks": [RED[0]]})
    keep(release.checkpoints)
    writer, [(state, _reason, blockers)] = release.run()
    assert (writer.calls, state, blockers[0]) == ([], "refused", exception.REQUIRED)
    assert merge_word.CONFLICT not in blockers


def test_without_githubs_rules_a_blocked_head_has_no_named_cause(release: Release, github: Any) -> None:
    """The hub never guesses a missing review: without a read of the rules it says only that GitHub blocks."""
    release.checkpoints.outbox.desk.execute(
        "UPDATE hub.release_overview SET required = NULL, approvals_required = NULL, rules_read_at = NULL"
    )
    github(release, True, "blocked")
    assert release.page()["lock"] == merge_word.BLOCKED
    assert release.reason(release.give(exception=RED)) == merge_word.BLOCKED


def test_facts_kept_before_the_answers_were_kept_apart_are_unclear(release: Release) -> None:
    release.checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull_facts SET facts = facts - %s::text WHERE number = %s", hubfacts.GITHUB_MERGE, NUMBER
    )
    assert release.page()["lock"] == merge_word.UNCLEAR
