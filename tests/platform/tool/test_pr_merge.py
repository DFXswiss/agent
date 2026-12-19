"""`pr merge` (ADR-1822, `agent_platform.prmerge`) against hub doubles: an authorized person or their agent tells the
hub to merge a pull request now; the tool asks exactly the head and base the hub keeps, follows the request and answers
the merge commit or one line per blocker. A blocked pull request is never merged, an unauthorized caller is refused by
the hub and nothing is queued, a release base and a draft are never asked, a live request is followed instead of asked
again, and `--all --repo` reports merged, blocked and pending pull requests. Nothing here talks to GitHub."""

from __future__ import annotations

import json
from typing import Any

import pytest

from agent_platform import prmerge, relay
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .hubfake import HubFake, User
from .seeding import default_wg, private_org

HEAD = "a" * 40
MERGED = "c" * 40
TIME = "2026-12-19T17:00:00.000Z"
REPO = "DFXswiss/agent"


def row(number: int = 42, **changes: Any) -> dict[str, Any]:
    """The hub's row of a pull request (ADR-1137) with its responsible task."""
    found: dict[str, Any] = {
        "id": uuid7(),
        "repo": "dfxswiss/agent",
        "number": number,
        "state": "open",
        "draft": False,
        "base": "develop",
        "head": f"feature/{number}",
        "head_sha": HEAD,
        "mergeable": "clean",
        "mergeable_current": True,
        "read_at": TIME,
        "task": None,
    }
    return {**found, **changes}


def request(number: int = 42, **changes: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "id": uuid7(),
        "repo": "dfxswiss/agent",
        "number": number,
        "base": "develop",
        "head_sha": HEAD,
        "actor_kind": "user",
        "actor_id": uuid7(),
        "origin": "api",
        "state": "queued",
        "reason": None,
        "cancel_requested": False,
        "created_at": TIME,
        "updated_at": TIME,
        "merge_sha": None,
        "blockers": None,
    }
    return {**found, **changes}


class Scene:
    """The hub's answers of one test: the kept repository, its rows, the requests and what was asked."""

    def __init__(self, hub: HubFake, account: User) -> None:
        self.hub, self.org, self.wg = hub, private_org(hub, account), default_wg(hub, account)
        hub.features = {"merge_requests": True}
        self.rows: dict[int, dict[str, Any]] = {}
        self.requests: list[dict[str, Any]] = []
        self.answers: dict[int, list[dict[str, Any]]] = {}
        self.refusals: dict[int, tuple[int, Any]] = {}
        self.listed = 0
        hub.hooks[("GET", f"/v1/orgs/{self.org}/pulls/summary")] = lambda body, req: (200, self.summary())
        hub.hooks[("GET", f"/v1/orgs/{self.org}/pulls")] = lambda body, req: (200, self.page())
        hub.hooks[("POST", f"/v1/workgroups/{self.wg}/merge-requests")] = self.ask
        hub.hooks[("GET", f"/v1/workgroups/{self.wg}/merge-requests")] = self.listing

    def summary(self) -> dict[str, Any]:
        reader = {"state": "ok", "reconcile_seconds": 60, "reset_at": None}
        repos = [{"repo": "dfxswiss/agent", "reader": reader, "read_error": None, "read_at": TIME}]
        return {"repos": repos, "totals": {}, "blocked": 0, "ignored": 0}

    def page(self) -> dict[str, Any]:
        return {"pulls": [r for r in self.rows.values() if r["state"] == "open"], "more": False, "next": None}

    def keep(self, found: dict[str, Any]) -> None:
        self.rows[found["number"]] = found
        path = f"/v1/orgs/{self.org}/pulls/DFXswiss/agent/{found['number']}"
        self.hub.hooks[("GET", path)] = lambda body, req: (200, self.rows[found["number"]])

    def ask(self, body: Any, req: Any) -> tuple[int, Any]:
        sent = json.loads(req.raw)
        number = sent["number"]
        if number in self.refusals:
            return self.refusals[number]
        made = request(number, head_sha=sent["head_sha"], base=sent["base"], idempotency_key=sent["idempotency_key"])
        self.requests.append(made)
        return 200, made

    def listing(self, body: Any, req: Any) -> tuple[int, Any]:
        """Each read moves every request to its next answer (`answers`), as the executor's passes would."""
        self.listed += 1
        for index, made in enumerate(self.requests):
            steps = self.answers.get(made["number"], [])
            if steps:
                self.requests[index] = {**made, **steps.pop(0)}
        return 200, {"requests": list(reversed(self.requests)), "cut": False}

    def posted(self) -> list[dict[str, Any]]:
        return [
            json.loads(r.raw) for r in self.hub.requests if r.method == "POST" and r.path.endswith("/merge-requests")
        ]


@pytest.fixture
def scene(hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch) -> Scene:
    monkeypatch.setattr(prmerge, "SLEEP", lambda seconds: None)
    return Scene(hub, account)


def test_the_hub_merges_and_the_answer_names_the_merge_commit(tool: Tool, scene: Scene) -> None:
    scene.keep(row())
    scene.answers[42] = [{"state": "running"}, {"state": "merged", "merge_sha": MERGED}]
    found = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg)[1]
    assert (found["outcome"], found["merge_sha"], found["blockers"]) == ("merged", MERGED, None)
    assert found["lines"] == [f"merged: {REPO}#42 -> {MERGED}"]
    [sent] = scene.posted()
    # exactly the head and base the hub keeps, never a release
    assert {key: sent[key] for key in ("repo", "number", "base", "head_sha")} == {
        "repo": "dfxswiss/agent",
        "number": 42,
        "base": "develop",
        "head_sha": HEAD,
    }
    # only the hub's routes, never GitHub
    assert all(r.path.startswith("/v1/") for r in scene.hub.requests)


def test_a_blocked_pull_request_is_not_merged_and_every_blocker_is_a_line(tool: Tool, scene: Scene) -> None:
    scene.keep(row())
    blockers = [
        {"code": "review2", "text": "Review 2 of exactly this head is missing or reports defects."},
        {"code": "checks", "text": "Not every check is green."},
    ]
    scene.answers[42] = [{"state": "refused", "reason": "assessment_failed", "blockers": blockers}]
    found = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg)[1]
    assert (found["outcome"], found["merge_sha"], found["blockers"]) == ("blocked", None, blockers)
    assert found["lines"] == [
        f"blocked: {REPO}#42",
        "  - review2: Review 2 of exactly this head is missing or reports defects.",
        "  - checks: Not every check is green.",
    ]


def test_an_unauthorized_caller_is_refused_by_the_hub_and_nothing_is_queued(tool: Tool, scene: Scene) -> None:
    scene.keep(row())
    for status, answer, code in (
        (403, {"error": "forbidden", "detail": {"reason": "no_grant"}}, "no_grant"),
        (403, {"error": "forbidden"}, "forbidden"),
        (403, {"error": "mode_needs_instruction"}, "mode_needs_instruction"),
        (409, {"error": "conflict", "detail": {"reason": "frozen"}}, "frozen"),
    ):
        scene.refusals[42] = (status, answer)
        found = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg)[1]
        assert (found["outcome"], [b["code"] for b in found["blockers"]]) == ("blocked", [code]), answer
        assert found["merge_sha"] is None
    assert scene.requests == []


@pytest.mark.parametrize(
    ("changes", "code"),
    [({"base": "main"}, "release_base"), ({"base": "staging"}, "release_base"), ({"draft": True}, "draft"),
     ({"state": "merged"}, "not_open")],
)  # fmt: skip
def test_a_release_a_draft_or_an_ended_pull_request_is_never_asked(
    tool: Tool, scene: Scene, changes: dict[str, Any], code: str
) -> None:
    scene.keep(row(**changes))
    found = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg)[1]
    assert (found["outcome"], [b["code"] for b in found["blockers"]]) == ("blocked", [code])
    assert scene.posted() == []


def test_a_pull_request_the_hub_does_not_keep_is_blocked(tool: Tool, scene: Scene) -> None:
    found = tool.run("pr", "merge", "DFXswiss/other#1", "--wg", scene.wg)[1]
    assert (found["outcome"], [b["code"] for b in found["blockers"]]) == ("blocked", ["not_kept"])
    assert scene.posted() == []


def test_the_workgroup_is_that_of_the_pull_requests_task(tool: Tool, scene: Scene) -> None:
    task = uuid7()
    scene.keep(row(task={"id": task}))
    scene.hub.hooks[("GET", f"/v1/tasks/{task}")] = lambda body, req: (
        200,
        {"task": {"task_id": task, "wg_id": scene.wg}},
    )
    scene.answers[42] = [{"state": "merged", "merge_sha": MERGED}]
    found = tool.run("pr", "merge", f"{REPO}#42")[1]
    assert (found["outcome"], found["wg_id"]) == ("merged", scene.wg)
    # without a task and without --wg the hub would refuse: blocked, never asked
    scene.keep(row(43))
    assert [b["code"] for b in tool.run("pr", "merge", f"{REPO}#43")[1]["blockers"]] == ["no_task"]


def test_a_live_request_is_followed_instead_of_asked_again(tool: Tool, scene: Scene) -> None:
    scene.keep(row())
    live = request(state="running")
    scene.requests.append(live)
    scene.refusals[42] = (409, {"error": "conflict", "detail": {"reason": "duplicate"}})
    scene.answers[42] = [{}, {"state": "merged", "merge_sha": MERGED}]
    found = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg)[1]
    assert (found["outcome"], found["request_id"], found["merge_sha"]) == ("merged", live["id"], MERGED)


def test_without_waiting_the_answer_is_pending(tool: Tool, scene: Scene) -> None:
    scene.keep(row())
    found = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg, "--wait", "0")[1]
    assert (found["outcome"], found["state"]) == ("pending", "queued")
    assert scene.listed == 0
    for wait in ("-1", "3601"):
        assert tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg, "--wait", wait)[1]["reason"] == "wait"


def test_all_ready_pull_requests_of_a_repository(tool: Tool, scene: Scene) -> None:
    for number in (1, 2, 3, 4):
        scene.keep(row(number, draft=number == 3, base="main" if number == 4 else "develop"))
    scene.answers[1] = [{"state": "merged", "merge_sha": MERGED}]
    scene.answers[2] = [{"state": "refused", "reason": "stale_head", "blockers": [{"code": "stale_head", "text": "x"}]}]
    found = tool.run("pr", "merge", "--all", "--repo", REPO, "--wg", scene.wg)[1]
    assert [r["pull"] for r in found["merged"]] == ["dfxswiss/agent#1"]
    assert [(r["pull"], [b["code"] for b in r["blockers"]]) for r in found["blocked"]] == [
        ("dfxswiss/agent#2", ["stale_head"]),
        ("dfxswiss/agent#3", ["draft"]),
        ("dfxswiss/agent#4", ["release_base"]),
    ]
    assert found["counts"] == {"merged": 1, "blocked": 3, "pending": 0, "ended": 0}
    # only the pull requests that are no draft and no release were asked
    assert sorted(sent["number"] for sent in scene.posted()) == [1, 2]
    assert found["lines"][0] == f"merged: dfxswiss/agent#1 -> {MERGED}"


def test_the_arguments_of_one_or_all(tool: Tool, scene: Scene) -> None:
    every: list[tuple[str, ...]] = [("pr", "merge", "--all"), ("pr", "merge", f"{REPO}#1", "--all", "--repo", REPO)]
    for argv in every:
        assert tool.run(*argv)[1]["reason"] == "all_needs_repo"
    one: list[tuple[str, ...]] = [("pr", "merge"), ("pr", "merge", f"{REPO}#1", "--repo", REPO)]
    for argv in one:
        assert tool.run(*argv)[1]["reason"] == "pull_request"


def test_nothing_is_asked_while_the_switch_is_off(tool: Tool, scene: Scene) -> None:
    scene.keep(row())
    scene.hub.features = {"merge_requests": False}
    found = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg)[1]
    assert (found["error"], found["reason"]) == ("hub_refused", "merge_requests_off")
    assert scene.posted() == []


def test_the_hosted_orchestrator_may_run_it() -> None:
    """ADR-1528, ADR-1750: `pr merge` is no step of the person; the hub decides the merge by the agent that asks."""
    assert relay.refused_in_session(["pr", "merge", f"{REPO}#42"]) is False
    assert relay.refused_in_session(["pr", "merge", "--all", "--repo", REPO]) is False
