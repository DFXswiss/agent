"""The person's own act on GitHub from the command line (ADR-3726, "Every repository" and "The command line",
`agent_platform.personacts`) against hub doubles: for a repository the hub does not keep `pr merge`, `pr ready`,
`merge target` and `merge request` use it, for every other one `--own-account` does; the tool names the pull request
and waits for the hub's read, names the person's account by its number, asks for exactly the base, the head and the
open conditions of the page with no request of its own, and says what came of it.

Red on the old state: every one of these commands answered `not_kept`. Nothing here talks to GitHub."""

from __future__ import annotations

import json
from typing import Any

import pytest

from agent_platform import personacts
from agent_runner.crypto.ids import uuid7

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
        read = {"outcome": "read", "waiting": False, "asked_at": SHOWN, "read_at": SHOWN}
        self.answer: dict[str, Any] = {
            "repo": repo,
            "number": number,
            "state": "open",
            "draft": False,
            "base": "develop",
            "head": "feature/example",
            "head_sha": HEAD,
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
            changed = {"state": "merged"} if act == "merge" else {"draft": False}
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


@pytest.fixture
def page(hub: HubFake, account: User) -> Page:
    return Page(hub, account)


def codes(found: dict[str, Any]) -> list[str]:
    return [item["code"] for item in found["blockers"] or []]


def test_a_merge_in_a_repository_the_hub_does_not_keep_is_the_persons_own(tool: Tool, page: Page) -> None:
    found = tool.run("pr", "merge", PULL)[1]
    assert (found["outcome"], found["own_account"], found["verified"]) == ("merged", True, True)
    assert (found["act_id"], found["head_sha"], found["passed_over"]) == (ACT, HEAD, ["github_blocked"])
    assert found["lines"][-1] == "  - passed over: github_blocked"
    assert page.asked("/person-pulls") == [{"repo": OTHERS, "number": 172}]
    assert page.asked() == [
        {
            "act": "merge",
            "repo": OTHERS,
            "number": 172,
            "base": "develop",
            "head_sha": HEAD,
            "method": "squash",
            "passed_over": ["github_blocked"],
            "request": None,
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
    target = tool.run("merge", "target", PULL, "--wg", page.wg)[1]
    assert (target["base"], target["head_sha"], target["kept"], target["release"]) == ("develop", HEAD, False, False)
    request = ("merge", "request", PULL, "--wg", page.wg, "--base", "develop", "--head")
    assert tool.run(*request, "b" * 40)[1]["reason"] == "stale_head"
    assert page.asked() == []
    found = tool.run(*request, HEAD)[1]
    assert (found["wg_id"], found["outcome"], found["own_account"]) == (page.wg, "merged", True)
    assert [body["head_sha"] for body in page.asked()] == [HEAD]


def test_what_github_does_not_show_and_a_release_base_name_the_way(tool: Tool, page: Page) -> None:
    facts = dict.fromkeys(("state", "draft", "base", "head", "head_sha"))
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


def test_the_account_is_named_by_its_number_alone(tool: Tool, hub: HubFake, account: User, page: Page) -> None:
    known = page.answer["right"]
    page.answer["right"] = {"account_id": None, "role": None, "read_at": None, "reason": "account_unknown"}
    page.answer["acts"] = [offer("merge", refusal="account_unknown")]
    assert codes(tool.run("pr", "merge", PULL)[1]) == ["account_unknown"]  # no connected account
    body = {"token": "gho_invented", "login": "octo-user", "user_id": 42, "scopes": [], "created_at": SHOWN}
    seal(hub, account, "github", body)
    sent: list[Any] = []

    def named(body: Any, req: Any) -> tuple[int, Any]:
        sent.append(json.loads(req.raw))
        page.answer.update(right=known, acts=[offer("merge")])
        return 200, {}

    hub.hooks[("PUT", "/v1/me/github-account")] = named
    assert tool.run("pr", "merge", PULL)[1]["outcome"] == "merged"
    assert sent == [{"account_id": 42}]
    assert not any(b"gho_invented" in request.raw for request in hub.requests)


@pytest.mark.parametrize(
    ("status", "answer", "code"),
    [
        (409, {"error": "conflict", "detail": {"reason": "stale_head"}}, "stale_head"),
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
    """`--own-account` asks no merge request of the hub; a release base stays closed to it."""
    scene = Scene(hub, account)
    scene.keep(row())
    page = Page(hub, account, repo="dfxswiss/agent", number=42, kept=True)
    page.answer["acts"] = [offer("merge", "checks_running", "review2_missing")]
    found = tool.run("pr", "merge", f"{REPO}#42", "--own-account")[1]
    assert (found["outcome"], found["passed_over"]) == ("merged", ["checks_running", "review2_missing"])
    assert scene.posted() == []
    page.answer.update(state="open", base="staging", newest=[])
    assert codes(tool.run("pr", "merge", f"{REPO}#42", "--own-account")[1]) == ["release_pull"]
    assert len(page.asked()) == 1


def test_the_options_are_of_one_pull_request(tool: Tool, page: Page) -> None:
    every = ("pr", "merge", "--all", "--repo", OTHER)
    assert tool.run(*every, "--own-account")[1]["reason"] == "own_account_one_pull"
    assert tool.run(*every, "--method", "merge")[1]["reason"] == "own_account_one_pull"


def test_a_page_out_of_form_is_refused(tool: Tool, page: Page) -> None:
    for wrong in ({"repo": "dfxswiss/another"}, {"right": None}, {"acts": {}}, {"newest": None}, {"outside": 1}):
        whole = page.answer
        page.answer = {**whole, **wrong}
        assert tool.run("pr", "merge", PULL)[1]["reason"] == "response_invalid", wrong
        page.answer = whole
    assert page.asked() == []
