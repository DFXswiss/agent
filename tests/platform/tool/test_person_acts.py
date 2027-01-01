"""The person's own act on GitHub from the command line (ADR-3726 and ADR-3819, `agent_platform.personacts`) against
hub doubles: for a repository the hub does not keep `pr merge`, `pr ready`, `merge target` and `merge request` use it,
for every other one `--own-account` does; the tool names the pull request and waits for the hub's read, names the
person's account by its number and has the central executor confirm it with GitHub, asks for exactly the base, the head,
the node ID and the open conditions of the page, and says what came of it. An agent with full access signs the order
itself, and any other one leaves the signature to the person (ADR-4749). `pr approve|close|reopen` and `workflow-run
rerun|start --own-account` go the same way.

Red on the old state: every one of these commands answered `not_kept`. Nothing here talks to GitHub."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest

from agent_hub.device.features import PERSON_ACT_AGENT
from agent_platform import devicereq, personacts, refusals
from agent_platform.errors import PlatformError
from agent_runner.crypto.encoding import parse_json
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.keys import Identity
from agent_runner.crypto.log import vectors as v
from agent_runner.crypto.log.verify import VerifiedLog, verify_log
from agent_runner.crypto.request import open_request, verify_request
from agent_runner.github import person_act

from .conftest import Tool
from .hubfake import HubFake, User
from .seeding import default_wg, private_org
from .test_credkey import seal
from .test_pr_merge import HEAD, REPO, Scene, row

OTHER, OTHERS = "DFXswiss/example", "dfxswiss/example"
PULL = f"{OTHER}#172"
SHOWN = "2026-12-28T12:30:00.000Z"
ACT = uuid7()


def offer(act: str, *conditions: str, refusal: str | None = None) -> dict[str, Any]:
    return {"act": act, "refusal": refusal, "conditions": list(conditions)}


class Page:
    """The hub's page of one pull request of a person's acts, and what the tool asked for."""

    def __init__(self, hub: HubFake, account: User, *, repo: str = OTHERS, number: int = 172, kept: bool = False):
        self.hub, self.org, self.wg = hub, private_org(hub, account), default_wg(hub, account)
        hub.features = {"merge_requests": True}
        read = {
            "outcome": "read",
            "waiting": False,
            "asked_at": SHOWN,
            "read_at": SHOWN,
            "methods": ["squash", "rebase"],
            "method": "squash",
        }
        self.answer: dict[str, Any] = {
            "repo": repo,
            "number": number,
            "state": "open",
            "draft": False,
            "base": "develop",
            "head": "feature/example",
            "head_sha": HEAD,
            "node_id": "PR_node1",
            "right": {"account_id": 42, "role": "admin", "read_at": SHOWN, "reason": None},
            "acts": [offer("merge", "github_blocked"), offer("ready", refusal="not_draft")],
            "release_wg": None,
            "newest": [],
            "outside": None if kept else read,
        }
        self.named = kept
        self.refusal: tuple[int, Any] | None = None
        self.ends = "done"
        path = f"/v1/orgs/{self.org}/person-acts"
        hub.hooks[("GET", path)] = lambda body, req: self.page()
        hub.hooks[("POST", path)] = self.act
        if not kept:
            hub.hooks[("POST", f"/v1/orgs/{self.org}/person-pulls")] = self.name
            summary = {"repos": [], "totals": {}, "blocked": 0, "ignored": 0}
            hub.hooks[("GET", f"/v1/orgs/{self.org}/pulls/summary")] = lambda body, req: (200, summary)

    def page(self) -> tuple[int, Any]:
        return (200, self.answer) if self.named else (404, {"error": "not_found"})

    def name(self, body: Any, req: Any) -> tuple[int, Any]:
        self.named = True
        return 200, self.answer

    def act(self, body: Any, req: Any) -> tuple[int, Any]:
        if self.refusal is not None:
            return self.refusal
        act = json.loads(req.raw)["act"]
        made = {"id": ACT, "act": act, "state": "waiting", "outcome": None}
        if self.ends:
            state = "done" if self.ends == "done" else "failed"
            changed = {} if act == "approve" else {personacts.SHOWS[act][0]: personacts.SHOWS[act][1]}
            now = [{**made, "state": state, "outcome": self.ends}]
            self.answer = {**self.answer, "newest": now, **(changed if state == "done" else {})}
        return 200, {"act": made}

    def asked(self, end: str = "/person-acts") -> list[dict[str, Any]]:
        return [json.loads(r.raw) for r in self.hub.requests if r.method == "POST" and r.path.endswith(end)]


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The tool's waits pass at once."""
    now = [0.0]
    monkeypatch.setattr(personacts, "CLOCK", lambda: now[0])
    monkeypatch.setattr(personacts, "SLEEP", lambda seconds: now.__setitem__(0, now[0] + seconds))
    return now


DEVICE, DEVICE_KEYS = uuid7(), Identity.generate()
CENTRAL = (DEVICE, (DEVICE_KEYS.kem_public(), DEVICE_KEYS.sig_public()), ["person_act"])


@pytest.fixture(autouse=True)
def reachable(monkeypatch: pytest.MonkeyPatch) -> None:
    """A central executor is online."""
    monkeypatch.setattr(devicereq, "serving_device", lambda *_args, **_options: CENTRAL)


def unsigned(bodies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The orders without the request each of them carries: the agent here holds the person's identity and signs."""
    for body in bodies:
        assert body["request"]["header"]["kind"] == "github.person_act"
    return [{name: value for name, value in body.items() if name != "request"} for body in bodies]


@pytest.fixture
def page(hub: HubFake, account: User) -> Page:
    return Page(hub, account)


def codes(found: dict[str, Any]) -> list[str]:
    return [item["code"] for item in found["blockers"] or []]


def connected(hub: HubFake, account: User, *, number: int = 42, source: str | None = None, opens: bool = True) -> None:
    """The person's sealed record names the account `number`; with `source` "operator" one an operator installed. One
    that does not open here (`opens`) is sealed under a key this tool does not hold."""
    body = {"token": "gho_invented", "login": "octo-user", "user_id": number, "scopes": [], "created_at": SHOWN}
    key = None if opens else b"\x02" * 32
    seal(hub, account, "github", body if source is None else {**body, "source": source}, key=key)


def test_a_method_only_a_rule_excludes_is_a_condition_more(tool: Tool, page: Page) -> None:
    """Rule E-102: GitHub decides who passes the rule. Red on the old state: no such method could be named."""
    page.answer["outside"].update(methods=["merge", "squash"], ruled=["merge"])
    assert tool.run("pr", "merge", PULL)[1]["passed_over"] == ["github_blocked"]
    page.answer.update(state="open", newest=[])
    found = tool.run("pr", "merge", PULL, "--method", "merge")[1]
    assert (found["outcome"], found["passed_over"]) == ("merged", ["github_blocked", "method_ruled"])
    assert (page.asked()[1]["method"], page.asked()[1]["passed_over"]) == ("merge", ["github_blocked", "method_ruled"])
    page.answer.update(state="open", newest=[])
    # what the settings switch off GitHub takes from nobody
    assert codes(tool.run("pr", "merge", PULL, "--method", "rebase")[1]) == ["method_not_allowed"]


def test_a_merge_in_a_repository_the_hub_does_not_keep_is_the_persons_own(tool: Tool, page: Page) -> None:
    found = tool.run("pr", "merge", PULL)[1]
    assert (found["outcome"], found["own_account"], found["verified"]) == ("merged", True, True)
    assert (found["act_id"], found["head_sha"], found["passed_over"]) == (ACT, HEAD, ["github_blocked"])
    assert found["lines"][-1] == "  - passed over: github_blocked"
    assert page.asked("/person-pulls") == [{"repo": OTHERS, "number": 172}]
    assert unsigned(page.asked()) == [
        {
            "act": "merge",
            "repo": OTHERS,
            "number": 172,
            "base": "develop",
            "head_sha": HEAD,
            "method": "squash",
            "node_id": "PR_node1",
            "account_id": 42,
            "passed_over": ["github_blocked"],
        }
    ]


def test_a_draft_there_is_taken_out_of_draft_and_the_method_is_chosen(tool: Tool, page: Page) -> None:
    page.answer.update(draft=True, acts=[offer("merge", "draft", "github_unread"), offer("ready")])
    found = tool.run("pr", "ready", PULL)[1]
    assert (found["outcome"], found["verified"], found["passed_over"]) == ("ready", True, [])
    assert "method" not in page.asked()[0]
    page.answer.update(draft=True, newest=[])
    assert tool.run("pr", "merge", PULL, "--method", "rebase")[1]["outcome"] == "merged"
    assert (page.asked()[1]["method"], page.asked()[1]["passed_over"]) == ("rebase", ["draft", "github_unread"])


def test_the_target_is_shown_and_asked_for_exactly(tool: Tool, page: Page) -> None:
    target = tool.run("merge", "target", PULL, "--wg", page.wg)[1]["target"]
    assert (target["base"], target["head_sha"], target["kept"], target["release"]) == ("develop", HEAD, False, False)
    request = ("merge", "request", PULL, "--wg", page.wg, "--base", "develop", "--head")
    assert tool.run(*request, "b" * 40)[1]["reason"] == "stale_head"
    assert page.asked() == []
    found = tool.run(*request, HEAD)[1]
    assert (found["wg_id"], found["outcome"], found["own_account"]) == (page.wg, "merged", True)
    assert [body["head_sha"] for body in page.asked()] == [HEAD]


def test_what_github_does_not_show_and_a_release_base_name_the_way(tool: Tool, page: Page) -> None:
    facts = dict.fromkeys(("state", "draft", "base", "head", "head_sha", "node_id"))
    whole = page.answer
    for outcome, waiting, code in (
        ("unknown", False, "pull_unknown"),
        ("unread", False, "pull_unread"),
        (None, True, "pull_unread"),
    ):
        read = {"outcome": outcome, "waiting": waiting, "asked_at": SHOWN, "read_at": None}
        page.answer = {**whole, **facts, "acts": [], "outside": read}
        found = tool.run("pr", "merge", PULL)[1]
        assert (found["outcome"], codes(found)) == ("blocked", [code])
        assert tool.run("merge", "target", PULL, "--wg", page.wg)[1]["reason"] == code
    page.answer = {**whole, "base": "main", "acts": [offer("merge", refusal="release_base")]}
    found = tool.run("pr", "merge", PULL)[1]
    assert codes(found) == ["release_base"]
    assert "github.com" in found["blockers"][0]["text"]
    assert page.asked() == []


def test_the_method_is_the_hubs_unless_one_is_named_and_a_refused_one_names_the_allowed(tool: Tool, page: Page) -> None:
    page.answer["outside"].update(methods=["merge", "rebase"], method="merge")
    assert tool.run("pr", "merge", PULL)[1]["outcome"] == "merged"
    assert page.asked()[0]["method"] == "merge"
    page.answer.update(state="open", newest=[])
    found = tool.run("pr", "merge", PULL, "--method", "squash")[1]
    assert (found["outcome"], codes(found), found["allowed_methods"]) == (
        "blocked",
        ["method_not_allowed"],
        ["merge", "rebase"],
    )
    assert "merge, rebase" in found["blockers"][0]["text"]
    assert len(page.asked()) == 1
    # the page did not know them yet, and the hub does now
    page.answer["outside"].update(methods=None, method=None)
    detail = {"reason": "method_not_allowed", "allowed_methods": ["rebase"]}
    page.refusal = (409, {"error": "conflict", "detail": detail})
    assert tool.run("pr", "merge", PULL)[1]["allowed_methods"] == ["rebase"]


def unproven(page: Page, reason: str) -> dict[str, Any]:
    """The hub's page before GitHub named the person's account: it holds nothing of the pull request."""
    whole = page.answer
    facts = dict.fromkeys(("state", "draft", "base", "head", "head_sha", "node_id"))
    read = {"outcome": None, "waiting": True, "asked_at": SHOWN, "read_at": None, "methods": None, "method": None}
    right = {"account_id": None, "role": None, "read_at": None, "reason": reason}
    page.answer = {**whole, **facts, "acts": [], "outside": read, "right": right}
    return whole


@pytest.fixture
def executor(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The central executor that takes the check: the requests it got."""
    asked: list[Any] = []

    def submit(_account: Any, target: Any, kind: str, body: Any, *_args: Any, **_options: Any) -> dict[str, Any]:
        asked.append((target[0], kind, body))
        return {"id": uuid7(), "kind": kind, "device": target[0], "keys": target[1]}

    monkeypatch.setattr(devicereq, "submit", submit)
    monkeypatch.setattr(devicereq, "wait", lambda *_args: {"step": "done", "valid": True})
    return asked


def test_github_names_the_account_before_the_hub_reads(
    tool: Tool, account: User, page: Page, executor: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    hub, whole = page.hub, unproven(page, "account_unknown")
    assert codes(tool.run("pr", "merge", PULL)[1]) == ["account_unknown"]  # no connected account
    assert executor == []
    body = {"token": "gho_invented", "login": "octo-user", "user_id": 42, "scopes": [], "created_at": SHOWN}
    seal(hub, account, "github", body)
    sent: list[Any] = []

    def named(body: Any, req: Any) -> tuple[int, Any]:
        sent.append(json.loads(req.raw))
        return 200, {}

    hub.hooks[("PUT", "/v1/me/github-account")] = named
    wait = devicereq.wait

    def checked(*args: Any) -> Any:
        page.answer = whole
        return wait(*args)

    monkeypatch.setattr(devicereq, "wait", checked)
    assert tool.run("pr", "merge", PULL)[1]["outcome"] == "merged"
    assert sent == [{"account_id": 42}]
    assert executor == [(DEVICE, "credential.check", {"kind": "github"})]
    # each run names the pull request; the second one again after the proof, so its read waits at once
    assert len(page.asked("/person-pulls")) == 3
    assert not any(b"gho_invented" in request.raw for request in hub.requests)


@pytest.mark.parametrize("reason", ["account_unknown", "account_unconfirmed"])
def test_the_operators_account_is_not_the_persons_own(
    tool: Tool, account: User, page: Page, executor: list[Any], reason: str
) -> None:
    """Red on the old state: the tool named the operator's account, had it checked and ordered a re-run with it."""
    hub = page.hub
    unproven(page, reason)
    body = {"token": "gho_invented", "login": "octo-operator", "user_id": 42, "scopes": [], "created_at": SHOWN}
    seal(hub, account, "github", {**body, "source": "operator"})
    for command in (("pr", "merge", PULL), ("pr", "ready", PULL), RUN):
        found = tool.run(*command)[1]
        assert (found["outcome"], codes(found)) == ("blocked", ["account_unknown"])
        assert "Connect your GitHub account" in found["blockers"][0]["text"]
    assert not [request for request in hub.requests if request.path == "/v1/me/github-account"]
    assert (executor, page.asked()) == ([], [])


def _puts(hub: HubFake) -> list[Any]:
    return [request for request in hub.requests if request.path == "/v1/me/github-account"]


def test_a_record_the_tool_cannot_open_is_named_by_github(
    tool: Tool, account: User, page: Page, executor: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red on the old state: `account_unknown`, although the person has an account connected."""
    connected(page.hub, account, opens=False)
    whole = unproven(page, "account_unknown")
    wait = devicereq.wait
    monkeypatch.setattr(devicereq, "wait", lambda *_args: {"step": "failed", "code": "upstream_error"})
    assert codes(tool.run("pr", "merge", PULL)[1]) == ["account_unconfirmed"]

    def checked(*args: Any) -> Any:
        page.answer = whole
        return wait(*args)

    monkeypatch.setattr(devicereq, "wait", checked)
    assert tool.run("pr", "merge", PULL)[1]["outcome"] == "merged"
    assert page.asked()[0]["account_id"] == 42  # the one GitHub named to the hub
    assert (len(executor), _puts(page.hub)) == (2, [])


@pytest.mark.parametrize("held", [42, None])
def test_such_a_record_acts_in_a_kept_repository_with_the_account_the_hub_holds(
    tool: Tool,
    hub: HubFake,
    account: User,
    executor: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    *,
    held: int | None,
) -> None:
    connected(hub, account, opens=False)
    Scene(hub, account).keep(row())
    page = Page(hub, account, repo="dfxswiss/agent", number=42, kept=True)
    whole, wait = page.answer, devicereq.wait
    command = ("pr", "merge", f"{REPO}#42", "--own-account")
    if held is None:
        right = {"account_id": None, "role": None, "read_at": None, "reason": "account_unknown"}
        page.answer = {**whole, "right": right}
        monkeypatch.setattr(devicereq, "wait", lambda *_args: {"step": "failed", "code": "upstream_error"})
        assert codes(tool.run(*command)[1]) == ["account_unconfirmed"]
        assert page.asked() == []

        def checked(*args: Any) -> Any:
            page.answer = whole
            return wait(*args)

        monkeypatch.setattr(devicereq, "wait", checked)
    assert tool.run(*command)[1]["outcome"] == "merged"
    assert page.asked()[0]["account_id"] == 42
    assert (len(executor), _puts(hub)) == (0 if held else 2, [])


def test_an_account_github_does_not_confirm_orders_nothing(
    tool: Tool, account: User, page: Page, executor: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = page.hub
    unproven(page, "account_unconfirmed")
    body = {"token": "gho_invented", "login": "octo-user", "user_id": 42, "scopes": [], "created_at": SHOWN}
    seal(hub, account, "github", body)
    hub.hooks[("PUT", "/v1/me/github-account")] = lambda _body, _req: (200, {})

    monkeypatch.setattr(devicereq, "wait", lambda *_args: {"step": "failed", "code": "upstream_error"})
    assert codes(tool.run("pr", "merge", PULL)[1]) == ["account_unconfirmed"]
    monkeypatch.setattr(devicereq, "serving_device", offline)
    assert codes(tool.run("pr", "ready", PULL)[1]) == ["account_unconfirmed"]
    assert (len(executor), page.asked()) == (1, [])


@pytest.mark.parametrize(
    ("status", "answer", "code"),
    [
        (409, {"error": "conflict", "detail": {"reason": "stale_head"}}, "stale_head"),
        (409, {"error": "conflict", "detail": {"reason": "account_changed"}}, "account_changed"),
        (409, {"error": "conflict", "detail": {"reason": "conditions_changed"}}, "conditions_changed"),
        (403, {"error": "forbidden", "detail": {"reason": "human_only"}}, "human_only"),
        (403, {"error": "forbidden", "detail": {"reason": "confirmation_declined"}}, "confirmation_declined"),
        (403, {"error": "mode_needs_instruction"}, "mode_needs_instruction"),
    ],
)
def test_a_refusal_orders_nothing_and_is_said(tool: Tool, page: Page, status: int, answer: Any, code: str) -> None:
    page.refusal = (status, answer)
    found = tool.run("pr", "merge", PULL)[1]
    assert (found["outcome"], codes(found)) == ("blocked", [code])


@pytest.mark.parametrize(
    ("ends", "outcome", "code"),
    [
        ("act_refused", "failed", ["act_refused"]),
        ("act_unclear", "unclear", ["act_unclear"]),
        ("act_unanswered", "unclear", ["act_unanswered"]),
        ("", "pending", []),
    ],
)
def test_what_came_of_the_act_is_said_as_it_is(
    tool: Tool, page: Page, ends: str, outcome: str, code: list[str]
) -> None:
    page.ends = ends
    found = tool.run("pr", "merge", PULL)[1]
    assert (found["outcome"], codes(found), found["merge_sha"]) == (outcome, code, None)
    assert len(page.asked()) == 1  # never a second time


def test_a_merge_the_hub_does_not_see_yet_is_not_verified(tool: Tool, page: Page) -> None:
    made = page.act

    def unseen(body: Any, req: Any) -> tuple[int, Any]:
        answer = made(body, req)
        page.answer = {**page.answer, "state": "open"}
        return answer

    page.hub.hooks[("POST", f"/v1/orgs/{page.org}/person-acts")] = unseen
    found = tool.run("pr", "merge", PULL)[1]
    assert (found["outcome"], found["verified"]) == ("merged", False)


def test_a_kept_pull_request_goes_past_the_hubs_conditions_only_on_request(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """`--own-account` asks no merge request of the hub. On a release base the hub's page decides, as in the browser.
    Red on the old state: the tool refused it with `release_pull`, although the person could do it in the browser."""
    connected(hub, account)
    scene = Scene(hub, account)
    scene.keep(row())
    page = Page(hub, account, repo="dfxswiss/agent", number=42, kept=True)
    page.answer["acts"] = [offer("merge", "checks_running", "review2_missing")]
    found = tool.run("pr", "merge", f"{REPO}#42", "--own-account")[1]
    assert (found["outcome"], found["passed_over"]) == ("merged", ["checks_running", "review2_missing"])
    assert scene.posted() == []
    page.answer.update(state="open", base="staging", newest=[])
    page.answer["acts"] = [offer("merge", refusal="release_approval_required")]
    assert codes(tool.run("pr", "merge", f"{REPO}#42", "--own-account")[1]) == ["release_approval_required"]
    assert len(page.asked()) == 1
    page.answer["acts"] = [offer("merge", "checks_running")]
    assert tool.run("pr", "merge", f"{REPO}#42", "--own-account")[1]["outcome"] == "merged"
    assert [body["base"] for body in page.asked()] == ["develop", "staging"]
    scene.keep(row(base="staging"))
    found = tool.run("pr", "merge", f"{REPO}#42")[1]  # without the option a release is still never asked for
    assert codes(found) == ["release_pull"]
    assert (len(page.asked()), scene.posted()) == (2, [])


@pytest.mark.parametrize("source", ["operator", None])
def test_a_kept_pull_request_is_refused_before_the_order_without_an_own_account(
    tool: Tool, hub: HubFake, account: User, source: str | None
) -> None:
    """Red on the old state: the hub still held a number (here 42), so the person confirmed an act the executor then
    refused as not connected."""
    if source is not None:
        connected(hub, account, source=source)
    Scene(hub, account).keep(row())
    page = Page(hub, account, repo="dfxswiss/agent", number=42, kept=True)
    page.answer["acts"].append(offer("ready"))
    for command in ("merge", "ready"):
        found = tool.run("pr", command, f"{REPO}#42", "--own-account")[1]
        assert (found["outcome"], codes(found)) == ("blocked", ["account_unknown"])
    assert page.asked() == []
    assert not [request for request in hub.requests if request.path == "/v1/me/github-account"]


def test_the_account_of_the_record_takes_the_place_of_the_one_the_hub_holds(
    tool: Tool, hub: HubFake, account: User
) -> None:
    connected(hub, account, number=43)
    Scene(hub, account).keep(row())
    page = Page(hub, account, repo="dfxswiss/agent", number=42, kept=True)

    def named(body: Any, req: Any) -> tuple[int, Any]:
        page.answer["right"] = {**page.answer["right"], "account_id": json.loads(req.raw)["account_id"]}
        return 200, {}

    hub.hooks[("PUT", "/v1/me/github-account")] = named
    assert tool.run("pr", "merge", f"{REPO}#42", "--own-account")[1]["outcome"] == "merged"
    assert page.asked()[0]["account_id"] == 43


def test_a_hub_that_names_no_outside_shows_what_it_keeps(tool: Tool, hub: HubFake, account: User) -> None:
    """A tool newer than its hub: the page of ADR-3726 has no `outside`."""
    connected(hub, account)
    Scene(hub, account).keep(row())
    page = Page(hub, account, repo="dfxswiss/agent", number=42, kept=True)
    del page.answer["outside"]
    page.refusal = (403, {"error": "forbidden", "detail": {"reason": "human_only"}})
    assert codes(tool.run("pr", "merge", f"{REPO}#42", "--own-account")[1]) == ["human_only"]


def test_the_options_are_of_one_pull_request(tool: Tool, page: Page) -> None:
    every = ("pr", "merge", "--all", "--repo", OTHER)
    assert tool.run(*every, "--own-account")[1]["reason"] == "own_account_one_pull"
    assert tool.run(*every, "--method", "merge")[1]["reason"] == "own_account_one_pull"


def test_a_page_out_of_form_is_refused(tool: Tool, page: Page) -> None:
    wrong: dict[str, Any]
    for wrong in ({"repo": "dfxswiss/another"}, {"right": None}, {"acts": {}}, {"newest": None}, {"outside": 1}):
        whole = page.answer
        page.answer = {**whole, **wrong}
        assert tool.run("pr", "merge", PULL)[1]["reason"] == "response_invalid", wrong
        page.answer = whole
    assert page.asked() == []


# --- approve, close and reopen ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("act", "state", "outcome"),
    [("approve", "open", "approved"), ("close", "open", "closed"), ("reopen", "closed", "reopened")],
)
def test_every_act_on_a_pull_request_has_its_command(
    tool: Tool, page: Page, act: str, state: str, outcome: str
) -> None:
    """Red on the old state: these acts had no command. The hub shows no approval, so none is called verified."""
    page.answer.update(state=state, acts=[offer(act, "frozen")])
    found = tool.run("pr", act, PULL)[1]
    verified = None if act == "approve" else True
    assert (found["outcome"], found["own_account"], found.get("verified")) == (outcome, True, verified)
    body = {"act": act, "repo": OTHERS, "number": 172, "base": "develop", "head_sha": HEAD, "account_id": 42}
    assert unsigned(page.asked()) == [{**body, "passed_over": ["frozen"]}]


def test_an_act_that_is_refused_or_unknown_orders_nothing(tool: Tool, hub: HubFake, page: Page) -> None:
    page.answer["acts"] = [offer("approve", refusal="own_pull"), offer("reopen", refusal="not_closed")]
    for act, code in (("approve", "own_pull"), ("reopen", "not_closed")):
        code_of_exit, found = tool.run("pr", act, PULL)
        assert (code_of_exit, codes(found), found["error"]) == (1, [code], "not_done")
        assert found["blockers"][0]["text"] != personacts.text_of("")  # a sentence of its own
    hub.hooks[("POST", f"/v1/orgs/{page.org}/person-pulls")] = lambda body, req: (404, {"error": "not_found"})
    page.named = False
    assert codes(tool.run("pr", "close", PULL)[1]) == ["not_kept"]
    assert page.asked() == []


# --- who signs the act -----------------------------------------------------------------------------------------------

ORDER = {"act": "merge", "repo": OTHERS, "number": 172, "base": "develop", "head_sha": HEAD, "method": "squash"}


def log_until(count: int = v.ACCESS_COUNT) -> VerifiedLog:
    """Alice's organization after `count` entries: `bot` has full access from the sixth on, `bot8` is a session's from
    the seventh on, `bot2` is another person's."""
    return verify_log(v.access_builder().entries[:count], v.sig_pk("alice"))


class Agent:
    """An agent of alice with an identity of its own, the verified logs it reads, and the orders it sent."""

    def __init__(self, *refusals_of: str, name: str = "bot", logs: list[VerifiedLog] | None = None) -> None:
        self.identity: Identity | None = None
        self.signer, self.agent_id, self.user_id = v.identity(name), v.pid(name), v.pid("alice")
        self.actor = self.agent_id
        self.logs = [log_until()] if logs is None else logs
        self.refusals = list(refusals_of)
        self.sent: list[dict[str, Any]] = []

    def user_logs(self) -> list[VerifiedLog]:
        return self.logs

    def call(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
        with refusals.recorded(method, path, body):
            self.sent.append(body)
            if self.refusals:
                raise PlatformError("hub_refused", hub_error=self.refusals.pop(0), status=400)
            return {"act": {"id": ACT, "state": "waiting"}}

    def order(self, order: dict[str, Any] = ORDER) -> tuple[list[dict[str, Any] | None], dict[str, Any]]:
        """The sealed requests it sent with the order, and the answer of a command that did nothing else."""
        with refusals.running() as ledger:
            personacts._ordered(self, uuid7(), {**order, "account_id": 42}, [])  # type: ignore[arg-type]
            return [body["request"] for body in self.sent], ledger.close({})


@pytest.fixture
def central(monkeypatch: pytest.MonkeyPatch) -> Identity:
    """The central executor that takes the request of an agent with full access."""
    device = Identity.generate()

    def serving(_account: Any, _named: Any, purpose: str, *, feature: str | None = None) -> Any:
        assert (purpose, feature) in (("person_act", PERSON_ACT_AGENT), ("person_act", None))
        return uuid7(), (device.kem_public(), device.sig_public()), [purpose]

    monkeypatch.setattr(devicereq, "serving_device", serving)
    return device


@pytest.mark.parametrize(
    "order",
    [
        ORDER,
        {**ORDER, "node_id": "PR_node1"},
        {"act": "rerun", "repo": OTHERS, "run_id": 99, "failed_only": True},
        {"act": "dispatch", "repo": OTHERS, "workflow": "ci.yml", "branch": "develop"},
    ],
)
def test_an_agent_with_full_access_signs_the_act_itself(central: Identity, order: dict[str, Any]) -> None:
    """Red on the old state: every act waited for the person's browser. The executor reads exactly the act ordered."""
    agent = Agent()
    [envelope], answer = agent.order(order)
    assert answer == {"ok": True}
    assert envelope is not None
    header = verify_request(envelope, agent.signer.sig_public())
    assert (header["user"], header["kind"]) == (agent.agent_id, "github.person_act")
    body: Any = parse_json(open_request(central.kem, envelope, agent.signer.sig_public()))
    act = person_act._formed(body)
    assert {name: value for name, value in act.items() if value is not None} == {
        name: value for name, value in order.items() if name != "node_id"
    }
    assert body["node_id"] == order.get("node_id")


def test_an_agent_that_holds_the_persons_identity_signs_with_it(
    central: Identity, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: it asked for a confirmation, which an account without a passkey never gives. No log has to name it,
    and every executor takes the person's signature, so none is asked for the feature."""
    asked: list[str | None] = []
    serving = devicereq.serving_device

    def named(*args: Any, feature: str | None = None) -> Any:
        asked.append(feature)
        return serving(*args, feature=feature)

    monkeypatch.setattr(devicereq, "serving_device", named)
    holder = Agent(logs=[])
    holder.identity = holder.signer = v.identity("alice")
    holder.actor = holder.user_id
    [envelope], _answer = holder.order()
    assert envelope is not None
    assert verify_request(envelope, v.identity("alice").sig_public())["user"] == holder.user_id
    assert asked == [None]


def test_the_person_confirms_what_an_older_executor_does_not_take(central: Identity) -> None:
    requests, answer = Agent("peer_outdated").order()
    assert requests[0] is not None
    assert requests[1:] == [None]
    assert answer == {"ok": True}  # the same order went through


@pytest.mark.parametrize(
    "agent",
    [
        pytest.param(lambda: Agent(logs=[log_until(5)]), id="no log names its access yet"),
        pytest.param(lambda: Agent(logs=[]), id="no log at all"),
        pytest.param(lambda: Agent(name="bot8"), id="the agent of a session"),
        pytest.param(lambda: Agent(name="bot2"), id="another person's agent"),
    ],
)
def test_an_agent_whose_full_access_no_log_proves_asks_the_person(
    central: Identity, agent: Callable[[], Agent]
) -> None:
    """The executor would not take its signature, so the tool sends none."""
    assert agent().order()[0] == [None]


def test_an_agent_whose_executor_is_of_a_version_from_before_asks_the_person(
    central: Identity, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It takes the person's own signature alone."""
    serving = devicereq.serving_device

    def older(*args: Any, feature: str | None = None) -> Any:
        if feature is not None:
            raise PlatformError("no_device", reason="device_outdated")
        return serving(*args)

    monkeypatch.setattr(devicereq, "serving_device", older)
    assert Agent().order()[0] == [None]


def offline(*_args: Any, **_options: Any) -> Any:
    raise PlatformError("no_device", reason="device_offline")


@pytest.mark.parametrize("holds_identity", [False, True])
def test_without_any_executor_nobody_is_asked(monkeypatch: pytest.MonkeyPatch, *, holds_identity: bool) -> None:
    """Red before: the person was asked in their browser for a signature that reaches no executor either."""
    monkeypatch.setattr(devicereq, "serving_device", offline)
    agent = Agent()
    agent.identity = v.identity("alice") if holds_identity else None
    with pytest.raises(PlatformError) as refused:
        agent.order()
    assert (refused.value.code, agent.sent) == ("no_device", [])


def test_another_failure_while_it_looks_for_an_older_executor_is_passed_on(monkeypatch: pytest.MonkeyPatch) -> None:
    def failing(*_args: Any, feature: str | None = None) -> Any:
        raise PlatformError("hub_unreachable" if feature is None else "no_device")

    monkeypatch.setattr(devicereq, "serving_device", failing)
    agent = Agent()
    with pytest.raises(PlatformError) as refused:
        agent.order()
    assert (refused.value.code, agent.sent) == ("hub_unreachable", [])


def test_every_command_says_that_no_executor_is_there(
    tool: Tool, page: Page, runs: Runs, monkeypatch: pytest.MonkeyPatch
) -> None:
    page.hub.hooks[("POST", f"/v1/orgs/{page.org}/person-acts")] = page.act
    monkeypatch.setattr(devicereq, "serving_device", offline)
    for command in (("pr", "merge", PULL), RUN):
        found = tool.run(*command)[1]
        assert (found["outcome"], codes(found)) == ("blocked", ["no_device"])
    assert page.asked() == []


def test_any_other_refusal_of_the_signed_act_is_no_reason_to_ask_again(central: Identity) -> None:
    agent = Agent("mode_needs_instruction")
    with pytest.raises(PlatformError):
        agent.order()
    assert len(agent.sent) == 1


# --- a re-run and a start --------------------------------------------------------------------------------------------

RUN = ("workflow-run", "rerun", "--repo", OTHER, "--run", "99", "--own-account")


class Runs:
    """The hub's answers to a re-run of the person, in a repository it does not keep or, with `kept`, in one it does."""

    def __init__(self, hub: HubFake, account: User) -> None:
        self.hub, self.org = hub, private_org(hub, account)
        self.refusals: list[tuple[int, Any]] = []
        self.ends: str | None = "done"
        self.keep(OTHERS, kept=False)
        hub.hooks[("PUT", "/v1/me/github-account")] = lambda _body, _req: (200, {})
        hub.hooks[("POST", f"/v1/orgs/{self.org}/person-acts")] = self.ask
        hub.hooks[("GET", f"/v1/orgs/{self.org}/person-acts/{ACT}")] = lambda _body, _req: (200, {"act": self.act()})
        body = {"token": "gho_invented", "login": "octo-user", "user_id": 42, "scopes": [], "created_at": SHOWN}
        seal(hub, account, "github", body)

    def keep(self, repo: str, *, kept: bool) -> None:
        repos = [{"repo": repo, "reader": {"state": "ok"}}] if kept else []
        summary = {"repos": repos, "totals": {}, "blocked": 0, "ignored": 0}
        self.hub.hooks[("GET", f"/v1/orgs/{self.org}/pulls/summary")] = lambda _body, _req: (200, summary)

    def act(self, state: str | None = None) -> dict[str, Any]:
        ended = "waiting" if self.ends is None else "done" if self.ends == "done" else "failed"
        return {"id": ACT, "act": "rerun", "state": state or ended, "outcome": None if state else self.ends}

    def ask(self, body: Any, req: Any) -> tuple[int, Any]:
        return self.refusals.pop(0) if self.refusals else (200, {"act": self.act("waiting")})

    def asked(self) -> list[dict[str, Any]]:
        return [json.loads(r.raw) for r in self.hub.requests if r.method == "POST" and r.path.endswith("/person-acts")]


@pytest.fixture
def runs(hub: HubFake, account: User) -> Runs:
    return Runs(hub, account)


@pytest.mark.parametrize(("argv", "only"), [((), {"failed_only": True}), (("--all",), {})])
def test_a_rerun_with_the_persons_account_where_the_hub_knows_no_run(
    tool: Tool, runs: Runs, argv: tuple[str, ...], only: dict[str, Any]
) -> None:
    found = tool.run(*RUN, *argv)[1]
    assert (found["outcome"], found["run_id"], found["own_account"], found["passed_over"]) == (
        "rerun",
        99,
        True,
        ["run_unread"],
    )
    body = {"act": "rerun", "repo": OTHERS, "run_id": 99, "account_id": 42, **only}
    assert unsigned(runs.asked()) == [{**body, "passed_over": ["run_unread"]}]


def test_in_a_kept_repository_the_hub_names_what_the_person_passes_over(tool: Tool, runs: Runs) -> None:
    runs.keep(OTHERS, kept=True)
    detail = {"reason": "conditions_changed", "open_conditions": ["review1_missing"]}
    runs.refusals = [(409, {"error": "conflict", "detail": detail})]
    assert tool.run(*RUN)[1]["passed_over"] == ["review1_missing"]
    assert [body["passed_over"] for body in runs.asked()] == [[], ["review1_missing"]]


START = ("workflow-run", "start", "--repo", OTHER, "--workflow", "ci.yml", "--branch", "develop", "--own-account")


def test_a_start_with_the_persons_account_passes_over_what_the_hub_names(tool: Tool, runs: Runs) -> None:
    """Red on the old state: a start had no `--own-account`."""
    runs.keep(OTHERS, kept=True)
    detail = {"reason": "conditions_changed", "open_conditions": ["not_permitted"]}
    runs.refusals = [(409, {"error": "conflict", "detail": detail})]
    found = tool.run(*START)[1]
    assert (found["outcome"], found["workflow"], found["branch"]) == ("started", "ci.yml", "develop")
    assert found["passed_over"] == ["not_permitted"]
    body = {"act": "dispatch", "repo": OTHERS, "workflow": "ci.yml", "branch": "develop", "account_id": 42}
    assert unsigned(runs.asked()) == [{**body, "passed_over": over} for over in ([], ["not_permitted"])]
    assert tool.run(*START, "--key", "again-0001")[1]["reason"] == "own_account_no_key"
    runs.refusals = [(403, {"error": "mode_needs_instruction"})]  # the agent of a session
    assert codes(tool.run(*START)[1]) == ["mode_needs_instruction"]


@pytest.mark.parametrize(
    ("ends", "outcome", "code"),
    [
        ("act_no_access", "failed", ["act_no_access"]),
        ("act_unclear", "unclear", ["act_unclear"]),
        (None, "pending", []),
    ],
)
def test_what_github_said_to_the_rerun_is_said_as_it_is(
    tool: Tool, runs: Runs, ends: str | None, outcome: str, code: list[str]
) -> None:
    runs.ends = ends
    found = tool.run(*RUN)[1]
    assert (found["outcome"], codes(found)) == (outcome, code)
    assert len(runs.asked()) == 1


def test_a_rerun_says_that_the_record_does_not_open(tool: Tool, runs: Runs, account: User) -> None:
    """The person confirms the re-run for one account, and no page of the hub names it. Red on the old state:
    `account_unknown`."""
    connected(runs.hub, account, opens=False)
    found = tool.run(*RUN)[1]
    assert (found["outcome"], codes(found)) == ("blocked", ["account_unopened"])
    assert (runs.asked(), _puts(runs.hub)) == ([], [])


def test_a_refused_rerun_and_a_key_order_nothing(tool: Tool, runs: Runs) -> None:
    runs.refusals = [(409, {"error": "conflict", "detail": {"reason": "nothing_failed"}})]
    assert codes(tool.run(*RUN)[1]) == ["nothing_failed"]
    assert tool.run(*RUN, "--key", "again-0001")[1]["reason"] == "own_account_no_key"
    assert len(runs.asked()) == 1
