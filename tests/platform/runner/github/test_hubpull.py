"""U-RUN-github (ADR-1417 addendum of 2026-12-21): a brief `github.get_pull_request` of a core pull request the hub
keeps for the operation's session is answered from the hub without a request to GitHub (`agent_runner.github.hubpull`);
an answer `kept` false, a hub of before the route and a repository without owner or name read GitHub as before; a hub
out of reach, a refusal and an answer outside the contract fail the read visibly. Against the GitHub double and a real
PostgreSQL."""

from __future__ import annotations

from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.crypto.ids import uuid7
from agent_runner.github import hubpull
from agent_runner.github.executors import EXECUTORS
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.subagents import guest_features
from agent_runner.sync.http import HubRefusal, HubTransportError

from ..credentials.kit import ALICE, RELEASED_WG, Env
from .conftest import REPO, GitHub
from .test_executors import result_ok, with_env

SESSION = "01930005-0000-7000-8000-0000000000d2"
HEAD, BASE = "1" * 40, "2" * 40
NOW = "2026-12-21T17:00:00.000Z"
PULL = {
    "number": 1,
    "title": "01a29973 - Fewer GitHub requests",
    "state": "open",
    "draft": True,
    "head": {"ref": "feature", "sha": HEAD},
    "base": {"ref": "main", "sha": BASE},
    "mergeable": "clean",
    "ci": "pending",
    "as_of": NOW,
}
OPERATION = SimpleNamespace(
    id=uuid7(), type="github.get_pull_request", actor_id=ALICE, owner_id=ALICE, wg_id=RELEASED_WG
)


class Hub:
    """The device's hub client (`sync.runtime(context).client`) with the answer of the core pull request."""

    def __init__(self, answer: Any) -> None:
        self.answer = answer
        self.calls: list[str] = []

    async def request(self, method: str, target: str, _body: Any = None) -> Any:
        self.calls.append(f"{method} {target}")
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def use(monkeypatch: pytest.MonkeyPatch, answer: Any) -> Hub:
    hub = Hub(answer)
    monkeypatch.setattr(hubpull, "runtime", lambda _context: SimpleNamespace(client=hub))
    return hub


def context_for(env: Env, params: Mapping[str, Any]) -> OperationContext:
    return OperationContext(
        context=env.context,
        operation=OPERATION,  # type: ignore[arg-type]
        session=SimpleNamespace(owner_id=ALICE, id=SESSION),  # type: ignore[arg-type]
        params=params,
        data={},
        attempt=1,
        env=None,
    )


async def brief(env: Env, repo: str = REPO) -> dict[str, Any]:
    result: dict[str, Any] = await EXECUTORS["github.get_pull_request"](context_for(env, {"repo": repo, "number": 1}))
    result_ok("github.get_pull_request", result)
    return result


def asked_github(github: GitHub) -> bool:
    return any("graphql" in line or "/pulls/1" in line for line in github.journal())


def test_a_fresh_core_pull_request_comes_from_the_hub(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = use(monkeypatch, {"kept": True, "pull": PULL})

    async def body(env: Env) -> None:
        result = await brief(env)
        assert result == {
            "number": 1,
            "title": PULL["title"],
            "body": None,
            "state": "open",
            "draft": True,
            "head": PULL["head"],
            "base": PULL["base"],
            "url": f"https://github.com/{REPO}/pull/1",
            "mergeable": True,
            "mergeable_state": "draft",
            "checks": {"state": "pending"},
            "files": [],
            "comments": [],
            "truncated": False,
            "brief": True,
            "hub_read_at": NOW,
        }
        # the operation's session: the hub decides from its task's writes whether its state stands in for GitHub's
        assert hub.calls == [f"GET /v1/device/core-pulls/{REPO}/1?session={SESSION}"]
        assert not asked_github(github)  # no request to GitHub

    with_env(store_dsn, github, body)


@pytest.mark.parametrize(
    ("facts", "expected"),
    [
        ({"mergeable": "conflict"}, ("open", False, "dirty")),
        ({"draft": False, "ci": "failure"}, ("open", True, "unstable")),
        ({"draft": False, "ci": "success"}, ("open", True, "clean")),
        ({"state": "merged", "mergeable": None}, ("closed", None, "unknown")),
        ({"state": "closed", "mergeable": None}, ("closed", None, "unknown")),
    ],
)
def test_the_hub_s_facts_in_github_s_words(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch, facts: dict[str, Any], expected: tuple[Any, ...]
) -> None:
    use(monkeypatch, {"kept": True, "pull": {**PULL, **facts}})
    state, mergeable, word = expected

    async def body(env: Env) -> None:
        result = await brief(env)
        assert (result["state"], result["mergeable"], result["mergeable_state"]) == (state, mergeable, word)

    with_env(store_dsn, github, body)


@pytest.mark.parametrize(
    "answer",
    [
        {"kept": False, "reason": "stale"},
        {"kept": False, "reason": "written"},  # the hub may not have read the task's own push yet
        HubRefusal(404, "not_found"),  # a hub of before the route
    ],
)
def test_what_the_hub_does_not_answer_comes_from_github(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch, answer: Any
) -> None:
    use(monkeypatch, answer)

    async def body(env: Env) -> None:
        result = await brief(env)
        assert "hub_read_at" not in result
        assert asked_github(github)

    with_env(store_dsn, github, body)


RETRIED, BROKEN = ("hub_unreachable", True), ("upstream_error", False)


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (HubTransportError("unreachable"), RETRIED),
        (HubRefusal(503, "unavailable"), RETRIED),
        (HubRefusal(429, "rate_limited"), RETRIED),
        (HubRefusal(403, "forbidden"), BROKEN),
        ({"kept": False, "reason": "unknown"}, BROKEN),  # a reason outside the contract
        ({"kept": True, "pull": {**PULL, "number": 2}}, BROKEN),  # another pull request
        ({"kept": True, "pull": {**PULL, "head": {"ref": "feature", "sha": "x"}}}, BROKEN),
        ({"kept": True, "pull": {**PULL, "head": "feature"}}, BROKEN),  # no object
        ({"kept": True, "pull": {**PULL, "mergeable": None}}, BROKEN),  # open, no merge state
        ({"kept": True, "pull": {**PULL, "as_of": "yesterday"}}, BROKEN),
        ({"kept": True, "pull": {**PULL, "as_of": "2026-12-21T17:00:00"}}, BROKEN),  # no zone
        ({"kept": True}, BROKEN),
        ([], BROKEN),
    ],
)
def test_a_hub_that_cannot_answer_fails_the_read_visibly(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch, answer: Any, expected: tuple[str, bool]
) -> None:
    code, retryable = expected
    """E-76 (ADR-820 section 4): only the hub's `kept` false sends the read to GitHub; a hub out of reach is retried by
    the pipeline, a refusal or an answer outside the contract fails the operation - never a silent read of GitHub."""
    use(monkeypatch, answer)

    async def body(env: Env) -> None:
        with pytest.raises(OperationFailed) as failed:
            await EXECUTORS["github.get_pull_request"](context_for(env, {"repo": REPO, "number": 1}))
        assert (failed.value.code, failed.value.retryable) == (code, retryable)
        assert not asked_github(github)

    with_env(store_dsn, github, body)


def test_an_older_guest_gets_the_answer_without_hub_read_at() -> None:
    """HOT-23: a guest before `HUB_PULL_STATE` validates against contracts without `hub_read_at` and would refuse the
    answer: `answer_for` leaves the field out for it (`without_hub_read_at`), every other answer stays as it is."""
    result = {"number": 1, "brief": True, "hub_read_at": NOW}
    answer = {"operation_id": "o", "status": "succeeded", "result": result}
    assert guest_features.without_hub_read_at(answer) == {**answer, "result": {"number": 1, "brief": True}}
    assert answer["result"] == result  # the answer itself is left as it is
    other = {"operation_id": "o", "status": "succeeded", "result": {"number": 1, "brief": True}}
    assert guest_features.without_hub_read_at(other) == other
    assert guest_features.without_hub_read_at({"status": "pending"}) == {"status": "pending"}
    assert (guest_features.HUB_PULL_STATE, guest_features.without_hub_read_at) in guest_features.older_forms()
    assert guest_features.HUB_PULL_STATE.name == "HUB-PULL-STATE"


def test_without_a_hub_or_a_repository_name_github_answers(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No hub runtime (a device before its first sync) and a repository without owner or name ask no hub."""
    monkeypatch.setattr(hubpull, "runtime", lambda _context: None)

    async def body(env: Env) -> None:
        assert "hub_read_at" not in await brief(env)
        assert await hubpull.brief(context_for(env, {}), "noslash", 1) is None
        hub = use(monkeypatch, {"kept": True, "pull": PULL})
        assert await hubpull.brief(context_for(env, {}), "noslash", 1) is None
        assert await hubpull.brief(context_for(env, {}), "/name", 1) is None
        assert hub.calls == []

    with_env(store_dsn, github, body)
