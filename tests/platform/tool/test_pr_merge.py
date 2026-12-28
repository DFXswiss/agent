"""`pr merge` (ADR-1822, `agent_platform.prmerge`) against hub doubles: an authorized person or their agent tells the
hub to merge a pull request now; the tool asks exactly the head and base the hub keeps, follows the request and answers
the merge commit or one line per blocker. A blocked pull request is never merged, an unauthorized caller is refused by
the hub and nothing is queued, a release base and a draft are never asked, a live request is followed instead of asked
again, and `--all --repo` reports merged, blocked and pending pull requests. Nothing here talks to GitHub."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from agent_platform import mergerequests, missionclaim, prmerge, relay, tasks
from agent_platform.errors import PlatformError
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
        self.me = account.id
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

    def merged_after_follow(self, number: int) -> None:
        """The hub's row of `number` shows the merge once the request was followed to its end."""
        listing = self.listing

        def moved(body: Any, req: Any) -> tuple[int, Any]:
            answer = listing(body, req)
            if any(r["number"] == number and r["state"] == "merged" for r in self.requests):
                self.rows[number] = {**self.rows[number], "state": "merged"}
            return answer

        self.hub.hooks[("GET", f"/v1/workgroups/{self.wg}/merge-requests")] = moved

    def managers(self, people: list[str] | None, *, can_manage: bool = False, ended: list[str] | None = None) -> None:
        """The organization's merge managers as the hub lists them (`GET /v1/orgs/{org}/merge-managers`): the live
        `people` and the `ended` ones (the hub lists both); None: the list cannot be read."""
        path = ("GET", f"/v1/orgs/{self.org}/merge-managers")
        if people is None:
            self.hub.hooks[path] = lambda body, req: (403, {"error": "forbidden"})
            return
        rows = [manager(person) for person in people] + [manager(person, ended=True) for person in ended or []]
        listed = {"managers": rows, "cut": False, "can_manage": can_manage}
        self.hub.hooks[path] = lambda body, req: (200, listed)

    def no_grant(self, number: int = 42) -> None:
        """The hub refuses the request of `number` for a missing merge grant (ADR-1660 section 2)."""
        self.refusals[number] = (403, {"error": "forbidden", "detail": {"reason": "no_grant"}})


def manager(person: str, *, ended: bool = False) -> dict[str, Any]:
    """A merge manager as the hub lists it; an ended one names who ended it and when (never deleted)."""
    end = {"ended_by": uuid7(), "ended_at": TIME} if ended else {"ended_by": None, "ended_at": None}
    return {"id": uuid7(), "person_id": person, "set_by": uuid7(), "set_at": TIME, **end}


@pytest.fixture
def scene(hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch) -> Scene:
    monkeypatch.setattr(prmerge, "SLEEP", lambda seconds: None)
    return Scene(hub, account)


def test_the_hub_merges_and_the_answer_names_the_merge_commit(tool: Tool, scene: Scene) -> None:
    scene.keep(row())
    scene.answers[42] = [{"state": "running"}, {"state": "merged", "merge_sha": MERGED}]
    scene.merged_after_follow(42)
    found = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg)[1]
    assert (found["outcome"], found["merge_sha"], found["blockers"]) == ("merged", MERGED, None)
    # the hub's own synchronized row shows it merged at exactly the pinned head
    assert (found["verified"], found["verification"]) == (True, "merged")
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
        f"  > {found['own_way']['who']}: agent-platform pr merge {REPO}#42 --own-account",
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
    [({"base": "main"}, "release_pull"), ({"base": "staging"}, "release_pull"), ({"draft": True}, "draft"),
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


def tasked(scene: Scene, task: str, status: int = 200) -> None:
    """The hub's task row of `task` in the scene's workgroup, or a refusal of it."""
    answer = {"task": {"task_id": task, "wg_id": scene.wg}} if status == 200 else {"error": "not_found"}
    scene.hub.hooks[("GET", f"/v1/tasks/{task}")] = lambda body, req: (status, answer)


def test_one_task_is_read_once_and_an_unreadable_task_blocks_only_its_pull_request(tool: Tool, scene: Scene) -> None:
    task, hidden = uuid7(), uuid7()
    tasked(scene, task)
    tasked(scene, hidden, 404)
    scene.keep(row(1, task={"id": task}))
    scene.keep(row(2, task={"id": task}))
    scene.keep(row(3, task={"id": hidden}))
    scene.answers[1] = [{"state": "merged", "merge_sha": MERGED}]
    scene.answers[2] = [{"state": "merged", "merge_sha": MERGED}]
    found = tool.run("pr", "merge", "--all", "--repo", REPO)[1]
    assert [r["pull"] for r in found["merged"]] == ["dfxswiss/agent#1", "dfxswiss/agent#2"]
    [blocked] = found["blocked"]
    assert (blocked["pull"], blocked["blockers"]) == ("dfxswiss/agent#3", [prmerge._blocker("task_unreadable")])
    reads = [r.path for r in scene.hub.requests if r.method == "GET" and r.path.startswith("/v1/tasks/")]
    assert reads == [f"/v1/tasks/{task}", f"/v1/tasks/{hidden}"]


def test_a_request_the_hub_answered_out_of_form_is_found_and_followed(tool: Tool, scene: Scene) -> None:
    """The POST reached the hub, which queued the request, but its answer was out of form: the tool finds the live
    request in the workgroup's list and follows it - it is never reported `blocked`."""
    scene.keep(row(1))
    scene.keep(row(2))
    asked = scene.ask

    def other_head(body: Any, req: Any) -> tuple[int, Any]:
        status, made = asked(body, req)
        return (status, {**made, "head_sha": "b" * 40}) if made["number"] == 1 else (status, made)

    scene.hub.hooks[("POST", f"/v1/workgroups/{scene.wg}/merge-requests")] = other_head
    scene.answers[1] = [{}, {"state": "merged", "merge_sha": MERGED}]
    scene.answers[2] = [{"state": "merged", "merge_sha": MERGED}]
    found = tool.run("pr", "merge", "--all", "--repo", REPO, "--wg", scene.wg)[1]
    assert [r["pull"] for r in found["merged"]] == ["dfxswiss/agent#1", "dfxswiss/agent#2"]
    assert found["merged"][0]["request_id"] == scene.requests[0]["id"]
    assert found["blocked"] == found["unclear"] == []


@pytest.mark.parametrize("list_readable", [True, False])
def test_a_call_whose_outcome_is_unknown_is_unclear_never_blocked(
    tool: Tool, scene: Scene, monkeypatch: pytest.MonkeyPatch, list_readable: bool
) -> None:
    scene.keep(row())

    def unreachable(value: str) -> str:
        raise PlatformError("hub_unreachable")

    def unreadable(account: Any, wg: str) -> dict[str, Any]:
        raise PlatformError("hub_unreachable")

    monkeypatch.setattr(prmerge, "segment", unreachable)
    if not list_readable:
        monkeypatch.setattr(mergerequests, "merge_list", unreadable)
    found = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg)[1]
    assert (found["outcome"], found["merge_sha"]) == ("unclear", None)
    assert found["blockers"] == [{"code": "hub_unreachable", "text": prmerge.UNANSWERED}]
    assert "merge list" in prmerge.UNANSWERED
    assert "may still merge" in prmerge.UNANSWERED
    assert found["lines"][0] == f"unclear: {REPO}#42"
    assert prmerge._failure(PlatformError("hub_refused", hub_error="Not A Code")) == "unanswered"


def test_a_followed_request_read_out_of_form_is_unclear_with_its_id(tool: Tool, scene: Scene) -> None:
    scene.keep(row())
    scene.answers[42] = [{"state": "refused", "blockers": [{"code": "Bad Code", "text": "x"}]}]
    found = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg)[1]
    assert found["outcome"] == "unclear"
    assert found["blockers"] == [{"code": "response_invalid", "text": prmerge.UNANSWERED}]
    assert found["request_id"] == scene.requests[0]["id"]


@pytest.mark.parametrize(
    ("state", "reason"), [("refused", "stale_head"), ("cancelled", None), ("failed", "read_failed")]
)
def test_a_request_ended_without_blockers_names_its_reason(
    tool: Tool, scene: Scene, state: str, reason: str | None
) -> None:
    scene.keep(row())
    scene.answers[42] = [{"state": state, "reason": reason}]
    found = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg)[1]
    assert found["outcome"] == ("blocked" if state == "refused" else state)
    assert found["blockers"] == [{"code": reason or state, "text": f"The hub ended the request {state}."}]


def test_a_request_the_hub_ended_at_once_is_not_followed(tool: Tool, scene: Scene) -> None:
    scene.keep(row())
    asked = scene.ask
    scene.hub.hooks[("POST", f"/v1/workgroups/{scene.wg}/merge-requests")] = lambda body, req: (
        200,
        {**asked(body, req)[1], "state": "merged", "merge_sha": MERGED},
    )
    found = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg)[1]
    assert (found["outcome"], found["merge_sha"], scene.listed) == ("merged", MERGED, 0)


def test_a_follow_that_cannot_read_leaves_the_request_pending(
    tool: Tool, scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene.keep(row())

    def unreadable(account: Any, wg: str) -> dict[str, Any]:
        raise PlatformError("hub_unreachable")

    monkeypatch.setattr(mergerequests, "merge_list", unreadable)
    found = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg)[1]
    assert (found["outcome"], found["request_id"]) == ("pending", scene.requests[0]["id"])


def test_the_follow_reads_only_its_own_requests_until_the_wait_ends(
    tool: Tool, scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene.keep(row())
    scene.requests.append(request(7, state="queued"))  # another request of the workgroup
    now = [0.0]
    monkeypatch.setattr(prmerge, "CLOCK", lambda: now[0])
    monkeypatch.setattr(prmerge, "SLEEP", lambda seconds: now.__setitem__(0, now[0] + seconds))
    found = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg, "--wait", "10")[1]
    assert (found["outcome"], found["state"]) == ("pending", "queued")
    assert scene.listed == 3  # at 0, 5 and 10 seconds


@pytest.mark.parametrize(
    "ended",
    [
        # an old refusal of exactly this head, from before its checks turned green: never taken as the answer
        {"state": "refused", "reason": "assessment_failed", "blockers": [{"code": "checks", "text": "x"}]},
        # a merge of this head that may or may not be the one that held it
        {"state": "merged", "merge_sha": MERGED},
    ],
)
def test_a_duplicate_without_a_live_request_here_is_unclear_never_blocked(
    tool: Tool, scene: Scene, ended: dict[str, Any]
) -> None:
    """Another workgroup's live request holds the pull request, or the one that held it ended meanwhile: the outcome
    is unknown here, whatever ended requests of the same head the list shows."""
    scene.keep(row())
    scene.requests.append(request(42, **ended))
    scene.requests.append(request(9, state="running"))
    scene.refusals[42] = (409, {"error": "conflict", "detail": {"reason": "duplicate"}})
    found = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg)[1]
    assert (found["outcome"], found["merge_sha"]) == ("unclear", None)
    assert found["blockers"] == [{"code": "duplicate", "text": prmerge.UNANSWERED}]


@pytest.mark.parametrize("changes", [{"base": None}, {"base": "bad base!"}, {"head_sha": "short"}, {"draft": "no"}])
def test_a_row_of_the_hub_out_of_form_is_refused(tool: Tool, scene: Scene, changes: dict[str, Any]) -> None:
    scene.keep(row(**changes))
    single = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg)[1]
    assert (single["error"], single["reason"]) == ("hub_refused", "response_invalid")
    every = tool.run("pr", "merge", "--all", "--repo", REPO, "--wg", scene.wg)[1]
    assert (every["error"], every["reason"]) == ("hub_refused", "response_invalid")
    assert scene.posted() == []


def test_the_bulk_form_reads_every_page_and_refuses_what_it_cannot_read(tool: Tool, scene: Scene) -> None:
    first, second = row(1, base="main"), row(2, draft=True)
    pages = {None: {"pulls": [first], "more": True, "next": "p2"}, "p2": {"pulls": [second], "more": False}}
    scene.hub.hooks[("GET", f"/v1/orgs/{scene.org}/pulls")] = lambda body, req: (200, pages[req.query.get("after")])
    found = tool.run("pr", "merge", "--all", "--repo", REPO, "--wg", scene.wg)[1]
    assert [r["pull"] for r in found["blocked"]] == ["dfxswiss/agent#1", "dfxswiss/agent#2"]
    scene.hub.hooks[("GET", f"/v1/orgs/{scene.org}/pulls")] = lambda body, req: (200, {"pulls": "x"})
    refused = tool.run("pr", "merge", "--all", "--repo", REPO, "--wg", scene.wg)[1]
    assert (refused["error"], refused["reason"]) == ("hub_refused", "response_invalid")
    assert tool.run("pr", "merge", "--all", "--repo", "no repo", "--wg", scene.wg)[1]["reason"] == "repo"
    unkept = tool.run("pr", "merge", "--all", "--repo", "DFXswiss/other", "--wg", scene.wg)[1]
    assert (unkept["error"], unkept["reason"]) == ("hub_refused", "not_kept")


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
        ("dfxswiss/agent#4", ["release_pull"]),
    ]
    assert found["counts"] == {"merged": 1, "blocked": 3, "pending": 0, "unclear": 0, "ended": 0}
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


# --- provisioning after the hub's no_grant, and completion (ADR-1822 amendment of 2026-12-20) ---


def codes(found: dict[str, Any]) -> list[str]:
    return [item["code"] for item in found["blockers"]]


def test_the_incident_the_hubs_no_grant_comes_with_its_supported_provisioning(tool: Tool, scene: Scene) -> None:
    """The hub's state of the incident: it refuses `no_grant` and lists no live merge manager, the caller manages
    none. The tool asked once, judged nothing itself, and names both supported steps, an admin's appointment first,
    with the exact organization, workgroup, person, repository and base; it writes nothing else."""
    scene.keep(row())
    scene.no_grant()
    scene.managers([], can_manage=False)
    found = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg)[1]
    assert (found["outcome"], codes(found)) == ("blocked", ["no_grant"])
    assert len(scene.posted()) == 1  # the hub decided the refusal
    [remedy] = found["remediation"]
    assert (remedy["missing"], remedy["can_manage"], remedy["managers"]) == ("merge_grant", False, [])
    assert [step["command"] for step in remedy["steps"]] == [
        f"agent-platform merge manager-set --org {scene.org} --person <user_id>",
        f"agent-platform merge grant-set --wg {scene.wg} --person {scene.me} --repo dfxswiss/agent --base develop",
    ]
    assert found["lines"][1] == "  - no_grant: No merge grant covers you, this repository and this base."
    assert found["lines"][2].startswith("  > an admin of the organization appoints a merge manager (never a session):")
    writes = [r.path for r in scene.hub.requests if r.method != "GET" and "merge" in r.path]
    assert writes == [f"/v1/workgroups/{scene.wg}/merge-requests"]  # no grant, no manager: only the request
    assert all(r.path.startswith("/v1/") for r in scene.hub.requests)  # never GitHub


def test_with_a_merge_manager_only_the_grant_step_is_shown(tool: Tool, scene: Scene) -> None:
    scene.keep(row())
    scene.no_grant()
    boss = uuid7()
    scene.managers([boss])
    found = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg)[1]
    [remedy] = found["remediation"]
    assert remedy["managers"] == [boss]
    assert [step["command"].split(" --")[0] for step in remedy["steps"]] == ["agent-platform merge grant-set"]


def test_an_ended_manager_is_no_manager(tool: Tool, scene: Scene) -> None:
    """The hub lists ended managers as well: an organization whose only manager was ended needs an admin's
    appointment first, and only a live manager makes the grant step the only one."""
    scene.keep(row())
    scene.no_grant()
    scene.managers([], ended=[uuid7()])
    [remedy] = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg)[1]["remediation"]
    assert remedy["managers"] == []
    assert remedy["steps"][0]["who"] == "an admin of the organization appoints a merge manager (never a session)"
    assert [step["command"].split(" --")[0] for step in remedy["steps"]] == [
        "agent-platform merge manager-set",
        "agent-platform merge grant-set",
    ]
    live = uuid7()
    scene.managers([live], ended=[uuid7()])
    [remedy] = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg)[1]["remediation"]
    assert remedy["managers"] == [live]
    assert [step["command"].split(" --")[0] for step in remedy["steps"]] == ["agent-platform merge grant-set"]


def test_an_unreadable_managers_list_shows_both_steps_conditionally(tool: Tool, scene: Scene) -> None:
    scene.keep(row())
    scene.no_grant()
    scene.managers(None)
    found = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg)[1]
    [remedy] = found["remediation"]
    assert (remedy["managers"], remedy["can_manage"]) == (None, None)
    assert remedy["steps"][0]["who"].endswith(", if the organization has none")
    assert [step["command"].split(" --")[0] for step in remedy["steps"]] == [
        "agent-platform merge manager-set",
        "agent-platform merge grant-set",
    ]


def test_no_other_refusal_and_no_ask_without_a_refusal_reads_the_managers(tool: Tool, scene: Scene) -> None:
    """The steps follow only the hub's own `no_grant`: another refusal carries none, and a request the hub took reads
    nothing for them - the tool keeps no authorization check of its own."""
    scene.keep(row())
    scene.managers([])
    scene.refusals[42] = (409, {"error": "conflict", "detail": {"reason": "frozen"}})
    frozen = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg)[1]
    assert (codes(frozen), frozen.get("remediation")) == (["frozen"], None)
    del scene.refusals[42]
    scene.answers[42] = [{"state": "merged", "merge_sha": MERGED}]
    asked = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg)[1]
    assert asked["outcome"] == "merged"
    reads = [r.path for r in scene.hub.requests if "merge-managers" in r.path or "merge-grants" in r.path]
    assert reads == []
    assert not any("merge-constraints" in r.path for r in scene.hub.requests)


def test_a_merge_the_hubs_row_does_not_show_yet_is_merged_but_not_verified(tool: Tool, scene: Scene) -> None:
    scene.keep(row())
    scene.answers[42] = [{"state": "merged", "merge_sha": MERGED}]
    found = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg)[1]
    assert (found["outcome"], found["verified"], found["verification"]) == ("merged", False, "not_merged")
    assert found["lines"] == [f"merged: {REPO}#42 -> {MERGED}", f"  ! {prmerge.UNVERIFIED}"]


@pytest.mark.parametrize("status", [404, 403])  # no row (None), and a refusal of the read (PlatformError)
def test_a_merge_whose_hub_row_cannot_be_read_is_not_verified(tool: Tool, scene: Scene, status: int) -> None:
    scene.keep(row())
    scene.answers[42] = [{"state": "running"}, {"state": "merged", "merge_sha": MERGED}]
    listing = scene.listing
    path = ("GET", f"/v1/orgs/{scene.org}/pulls/DFXswiss/agent/42")

    def gone(body: Any, req: Any) -> tuple[int, Any]:
        answer = listing(body, req)
        if any(r["state"] == "merged" for r in scene.requests):
            error = "not_found" if status == 404 else "forbidden"
            scene.hub.hooks[path] = lambda body, req: (status, {"error": error})
        return answer

    scene.hub.hooks[("GET", f"/v1/workgroups/{scene.wg}/merge-requests")] = gone
    found = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg)[1]
    assert (found["outcome"], found["verified"], found["verification"]) == ("merged", False, "unreadable")
    assert found["lines"] == [f"merged: {REPO}#42 -> {MERGED}", f"  ! {prmerge.UNVERIFIED}"]


def test_two_refusals_of_one_command_read_the_managers_once(tool: Tool, scene: Scene) -> None:
    for number in (1, 2):
        scene.keep(row(number))
        scene.no_grant(number)
    scene.managers([])
    found = tool.run("pr", "merge", "--all", "--repo", REPO, "--wg", scene.wg)[1]
    assert [(r["pull"], codes(r)) for r in found["blocked"]] == [
        ("dfxswiss/agent#1", ["no_grant"]),
        ("dfxswiss/agent#2", ["no_grant"]),
    ]
    assert all(len(r["remediation"][0]["steps"]) == 2 for r in found["blocked"])
    reads = [r.path for r in scene.hub.requests if r.method == "GET" and r.path.endswith("/merge-managers")]
    assert reads == [f"/v1/orgs/{scene.org}/merge-managers"]


def test_a_row_merged_at_another_head_is_never_verified(tool: Tool, scene: Scene) -> None:
    """The hub's row exposes the head: a pull request the row shows merged at another head than the request pinned is
    no confirmation of this merge."""
    scene.keep(row())
    scene.answers[42] = [{"state": "running"}, {"state": "merged", "merge_sha": MERGED}]
    listing = scene.listing

    def moved(body: Any, req: Any) -> tuple[int, Any]:
        answer = listing(body, req)
        if any(r["state"] == "merged" for r in scene.requests):
            scene.rows[42] = {**scene.rows[42], "state": "merged", "head_sha": "d" * 40}
        return answer

    scene.hub.hooks[("GET", f"/v1/workgroups/{scene.wg}/merge-requests")] = moved
    found = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg)[1]
    assert (found["outcome"], found["head_sha"]) == ("merged", HEAD)
    assert (found["verified"], found["verification"]) == (False, "head_mismatch")
    assert found["lines"] == [f"merged: {REPO}#42 -> {MERGED}", f"  ! {prmerge.HEAD_MISMATCH}"]


def test_the_hosted_orchestrator_may_run_it() -> None:
    """ADR-1528, ADR-1750: `pr merge` is no step of the person; the hub decides the merge by the agent that asks."""
    assert relay.refused_in_session(["pr", "merge", f"{REPO}#42"]) is False
    assert relay.refused_in_session(["pr", "merge", "--all", "--repo", REPO]) is False
    assert relay.refused_in_session(["pr", "ready", f"{REPO}#42"]) is False


def handed(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """The prompts `pr ready` sends (`tasks.task_prompt`, whose sealing and route the task suites test)."""
    sent: list[tuple[str, str]] = []

    def prompt(account: Any, task: str, text: str) -> dict[str, Any]:
        sent.append((task, text))
        return {"task_id": task, "session_id": None, "url": f"https://agent.example/t/{task}"}

    monkeypatch.setattr(tasks, "task_prompt", prompt)  # the module `prmerge` calls it through
    return sent


def test_a_draft_names_its_step_out_of_draft_and_is_never_asked(
    tool: Tool, scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of f3570ce (ADR-1905): `pr merge` of a fully reviewed draft no longer ends in a person's click - it names
    the supported step out of draft, `pr ready`, and asks nothing; `--all` also only names it and takes no draft out
    of draft."""
    sent = handed(monkeypatch)
    scene.keep(row(draft=True, task={"id": uuid7()}))
    found = tool.run("pr", "merge", f"{REPO}#42", "--wg", scene.wg)[1]
    assert (found["outcome"], [b["code"] for b in found["blockers"]]) == ("blocked", ["draft"])
    assert found["remediation"] == [prmerge.ready_remedy(f"{REPO}#42")]
    assert found["own_way"]["command"] == f"agent-platform pr merge {REPO}#42 --own-account"
    assert found["lines"][-2] == (
        "  > the pull request's task takes it out of draft once both reviews name its head (ADR-1905): "
        f"agent-platform pr ready {REPO}#42"
    )
    every = tool.run("pr", "merge", "--all", "--repo", REPO, "--wg", scene.wg)[1]
    assert [b["code"] for b in every["blocked"][0]["blockers"]] == ["draft"]
    assert (scene.posted(), sent) == ([], [])


def test_pr_ready_hands_the_draft_to_its_task_s_session(
    tool: Tool, scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`pr ready` sends the pull request's task one instruction for exactly the head the hub keeps; it asks no merge
    and calls no GitHub (the session's Ready rule decides, ADR-1298)."""
    sent = handed(monkeypatch)
    task = uuid7()
    scene.keep(row(draft=True, task={"id": task}))
    found = tool.run("pr", "ready", f"{REPO}#42")[1]
    assert (found["outcome"], found["task_id"], found["head_sha"]) == ("handed", task, HEAD)
    [(to, text)] = sent
    assert to == task
    assert f"head {HEAD}" in text
    assert "github.update_pull_request with repo DFXswiss/agent, number 42 and draft false" in text
    assert "draft hold" in text
    assert scene.posted() == []
    assert all(r.path.startswith("/v1/") for r in scene.hub.requests)


def test_pr_ready_is_a_ready_order_only_that_checks_the_pinned_head_first(
    tool: Tool, scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Operator review of 24028e9 (ADR-1905): the hand-off reads the pull request and stops when its head is no longer
    the pinned one before it requests anything, ends at reporting Ready or the refusal, and never tells the session to
    ask for a merge; a merge needs its own authorized instruction and the task's instructions stay binding."""
    sent = handed(monkeypatch)
    scene.keep(row(draft=True, task={"id": uuid7()}))
    tool.run("pr", "ready", f"{REPO}#42")
    [(_, text)] = sent
    check = text.index("First read the pull request (github.get_pull_request)")
    stale = text.index(f"when its head is no longer {HEAD} or it is no longer a draft, change nothing")
    ready = text.index("request github.update_pull_request")
    assert check < stale < ready
    assert "if it refuses, change nothing else and answer the refusal" in text
    assert "Then answer whether the pull request is ready, and stop." in text
    assert "This order asks for no merge: do not request github.merge for it" in text
    assert "a merge needs its own authorized instruction, and your task's own instructions stay binding" in text
    assert "ask for the merge" not in text
    assert text.count("github.merge") == 1


def test_a_session_is_pointed_at_its_own_merge_operation() -> None:
    """Operator review of 24028e9: `mode_needs_instruction` names the path that works for a session now
    (`github.merge`), never a later hub."""
    text = prmerge.LOCAL_TEXTS["mode_needs_instruction"]
    assert "github.merge" in text
    assert "newer hub" not in text


def test_pr_ready_leaves_a_pull_request_another_orchestrator_leads(
    tool: Tool, scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The order is sealed, so the tool asks the hub who leads the pull request before it sends one."""
    sent = handed(monkeypatch)
    scene.keep(row(draft=True, task={"id": uuid7()}))
    asked: list[dict[str, str]] = []
    leads: list[dict[str, Any]] = [{"own": False}]

    def read(body: Any, req: Any) -> tuple[int, Any]:
        asked.append(req.query)
        return 200, {"caller": {"agent_id": uuid7(), "name": "orchestrator"}, "leads": leads}

    scene.hub.hooks[("GET", "/v1/me/orchestration")] = read
    found = tool.run("pr", "ready", f"{REPO}#42", "--as", "orchestrator")[1]
    assert (found["outcome"], [b["code"] for b in found["blockers"]], sent) == ("blocked", ["led_by_other"], [])
    assert asked == [{"repo": REPO, "number": "42"}]
    # after the handover, and for a session without a name, the order goes out
    leads[0] = {"own": True}
    assert tool.run("pr", "ready", f"{REPO}#42", "--as", "orchestrator")[1]["outcome"] == "handed"
    leads[0] = {"own": False}
    assert tool.run("pr", "ready", f"{REPO}#42")[1]["outcome"] == "handed"


def test_pr_ready_of_an_ordinary_session_is_held_by_no_lead(
    tool: Tool, scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A main orchestrator made from a session (ADR-082 section 6) may not read the leads (Review 1 of a48c75c): the
    hub's refusal of that read never stops its order."""
    sent = handed(monkeypatch)
    scene.keep(row(draft=True, task={"id": uuid7()}))
    asked: list[dict[str, str]] = []

    def read(body: Any, req: Any) -> tuple[int, Any]:
        asked.append(req.query)
        return 403, {"error": "mode_needs_instruction"}

    scene.hub.hooks[("GET", "/v1/me/orchestration")] = read
    monkeypatch.setattr(missionclaim, "relay", SimpleNamespace(relay_path=lambda: "/run/relay"))
    assert tool.run("pr", "ready", f"{REPO}#42")[1]["outcome"] == "handed"
    assert (len(asked), len(sent)) == (1, 1)


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"draft": False}, "not_draft"),
        ({"base": "main"}, "release_pull"),
        ({"state": "closed"}, "not_open"),
        ({"task": None}, "no_task"),
    ],
)
def test_pr_ready_hands_nothing_it_may_not(
    tool: Tool, scene: Scene, monkeypatch: pytest.MonkeyPatch, changes: dict[str, Any], code: str
) -> None:
    sent = handed(monkeypatch)
    scene.keep(row(**{"draft": True, "task": {"id": uuid7()}, **changes}))
    found = tool.run("pr", "ready", f"{REPO}#42")[1]
    assert (found["outcome"], [b["code"] for b in found["blockers"]]) == ("blocked", [code])
    assert sent == []
    assert [b["code"] for b in tool.run("pr", "ready", "DFXswiss/other#1")[1]["blockers"]] == ["not_kept"]
