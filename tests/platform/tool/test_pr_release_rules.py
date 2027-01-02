"""`pr release-rules` (ADR-4767, `agent_platform.prrules`) against hub doubles: the tool passes the release of exactly
one pull request at exactly one head to the hub, repeats every refusal of the hub in its words, waits for the read of
the right and never decides itself. Nothing here talks to GitHub."""

from __future__ import annotations

import json
from typing import Any

import pytest

from agent_platform import personacts, prrules, pulls
from agent_platform.errors import PlatformError

from .conftest import Tool
from .hubfake import HubFake, User
from .test_pr_merge import HEAD, REPO, TIME, Scene, row

ASKED = ("pr", "release-rules", "--repo", REPO, "--pr", "42")


class Releases:
    """The hub's answers to the release of pull request 42, in order; the last one repeats."""

    def __init__(self, scene: Scene) -> None:
        self.path = f"/v1/orgs/{scene.org}/pulls/dfxswiss/agent/42/rules-release"
        self.steps: list[str] = []
        self.sent: list[dict[str, Any]] = []
        scene.hub.hooks[("POST", self.path)] = self.answer

    def answer(self, body: Any, req: Any) -> tuple[int, Any]:
        sent = json.loads(req.raw)
        self.sent.append(sent)
        reason = self.steps.pop(0) if len(self.steps) > 1 else (self.steps or [""])[0]
        if reason == "mode_needs_instruction":
            return 403, {"error": reason}
        if reason:
            return 409, {"error": "conflict", "detail": {"reason": reason}}
        return 200, {"release": {"head_sha": sent["head_sha"], "released_at": TIME}}


@pytest.fixture
def scene(hub: HubFake, account: User) -> Scene:
    return Scene(hub, account)


@pytest.fixture
def releases(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> Releases:
    now = [0.0]
    monkeypatch.setattr(prrules, "CLOCK", lambda: now[0])
    monkeypatch.setattr(prrules, "SLEEP", lambda seconds: now.__setitem__(0, now[0] + seconds))
    scene.keep(row())
    return Releases(scene)


def test_the_release_names_exactly_the_head_the_hub_keeps(tool: Tool, scene: Scene, releases: Releases) -> None:
    code, found = tool.run(*ASKED)
    assert (code, found["outcome"], found["pull"]) == (0, "released", "dfxswiss/agent#42")
    assert (found["head_sha"], found["released_at"], found["blockers"]) == (HEAD, TIME, None)
    # nothing but the head is sent: who the person is the hub knows from the signed request
    assert releases.sent == [{"head_sha": HEAD}]
    assert scene.posted() == []


def test_a_named_head_is_passed_on_as_named(tool: Tool, releases: Releases) -> None:
    """The hub refuses a head that moved; the tool never puts the newer one in its place."""
    releases.steps = ["stale_head"]
    found = tool.run(*ASKED, "--head", "b" * 40)[1]
    assert (found["outcome"], [b["code"] for b in found["blockers"]]) == ("blocked", ["stale_head"])
    assert releases.sent == [{"head_sha": "b" * 40}]


@pytest.mark.parametrize("head", ["b" * 40, None])
def test_the_command_pr_show_names_is_the_one_that_releases(tool: Tool, releases: Releases, head: str | None) -> None:
    """What the line of a waiting pull request says (`pulls.release_command`) runs as it stands there."""
    program, *args = pulls.release_command((REPO, 42), head).split()
    code, found = tool.run(*args)
    assert (program, code, found["outcome"]) == ("agent-platform", 0, "released")
    assert releases.sent == [{"head_sha": head or HEAD}]


@pytest.mark.parametrize("reason", sorted(set(prrules.TEXTS) - {"right_unread", *personacts.UNPROVEN}))
def test_every_refusal_of_the_hub_is_a_blocker_with_its_sentence(tool: Tool, releases: Releases, reason: str) -> None:
    releases.steps = [reason]
    code, found = tool.run(*ASKED)
    assert (found["outcome"], found["released_at"]) == ("blocked", None)
    # no success: the release the user asked for did not happen (11-agent-access.md section 8.4)
    assert (code, found["ok"], found["error"]) == (1, False, "not_done")
    assert [(item["step"], item["reason"]) for item in found["refused"]] == [("rules_release", reason)]
    assert found["blockers"] == [{"code": reason, "text": prrules.TEXTS[reason]}]
    assert len(releases.sent) == 1


def test_a_pull_request_the_hub_does_not_keep_is_never_asked(tool: Tool, releases: Releases) -> None:
    code, found = tool.run("pr", "release-rules", "--repo", "DFXswiss/other", "--pr", "42")
    assert (code, found["error"]) == (1, "not_done")
    assert (found["outcome"], [b["code"] for b in found["blockers"]]) == ("blocked", ["not_kept"])
    assert releases.sent == []


def test_the_tool_waits_for_the_read_of_the_right_and_ends(tool: Tool, releases: Releases) -> None:
    releases.steps = ["right_unread", "right_unread", ""]
    code, found = tool.run(*ASKED)
    # the refusals before the release took effect are no missing part of it
    assert (code, found["outcome"], "refused" in found) == (0, "released", False)
    assert len(releases.sent) == 3
    releases.steps = ["right_unread"]
    assert [b["code"] for b in tool.run(*ASKED)[1]["blockers"]] == ["right_unread"]


@pytest.mark.parametrize(
    ("known", "expected"),
    [
        ((None, False), ("account_unknown", 1)),
        ((object(), False), ("account_unconfirmed", 1)),
        ((object(), True), (None, 2)),
    ],
)
def test_an_account_the_hub_does_not_know_is_named_and_confirmed_first(
    tool: Tool,
    releases: Releases,
    monkeypatch: pytest.MonkeyPatch,
    known: tuple[object | None, bool],
    expected: tuple[str | None, int],
) -> None:
    named, proven = known
    outcome, asked = expected
    monkeypatch.setattr(personacts, "name_account", lambda account: named)
    monkeypatch.setattr(personacts, "prove", lambda account: proven)
    releases.steps = ["account_unknown", ""]
    found = tool.run(*ASKED)[1]
    assert (found["blockers"] or [{"code": None}])[0]["code"] == outcome
    assert len(releases.sent) == asked


def test_an_answer_for_another_head_or_of_another_form_is_no_release(
    tool: Tool, scene: Scene, releases: Releases
) -> None:
    answers: list[Any] = [{"head_sha": "b" * 40, "released_at": TIME}, {"head_sha": HEAD}, None]
    scene.hub.hooks[("POST", releases.path)] = lambda body, req: (200, {"release": answers[0]})
    while answers:
        code, found = tool.run(*ASKED)
        assert (code != 0, found["reason"]) == (True, "response_invalid"), answers[0]
        answers.pop(0)


@pytest.mark.parametrize(
    ("repo", "number", "head", "reason"),
    [("nonsense", 1, None, "repo"), (REPO, 0, None, "pull_request"), (REPO, 1, "abc", "head")],
)
def test_malformed_arguments_reach_no_hub(repo: str, number: int, head: str | None, reason: str) -> None:
    with pytest.raises(PlatformError) as caught:
        prrules.release_rules(None, repo, number, head)  # type: ignore[arg-type]
    assert caught.value.fields["reason"] == reason
