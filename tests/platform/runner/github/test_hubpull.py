"""U-RUN-github (ADR-1417 addendum of 2026-12-21): a brief `github.get_pull_request` of a core pull request the hub
keeps for the operation's session is answered from the hub without a request to GitHub (`agent_runner.github.hubpull`);
an answer `kept` false, a hub out of reach or absent, a malformed answer and a repository without owner or name read
GitHub as before. Against the GitHub double and a real PostgreSQL."""

from __future__ import annotations

from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.crypto.ids import uuid7
from agent_runner.github import hubpull
from agent_runner.github.executors import EXECUTORS
from agent_runner.operations.extensions import OperationContext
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
        HubTransportError("unreachable"),
        HubRefusal(404, "not_found"),  # a hub without the route
        {"kept": True, "pull": {**PULL, "number": 2}},  # another pull request
        {"kept": True, "pull": {**PULL, "head": {"ref": "feature", "sha": "x"}}},
        {"kept": True, "pull": {**PULL, "head": "feature"}},  # no object
        {"kept": True, "pull": {**PULL, "mergeable": None}},  # an open one without its merge state
        {"kept": True, "pull": {**PULL, "as_of": "yesterday"}},
        {"kept": True, "pull": {**PULL, "as_of": "2026-12-21T17:00:00"}},  # a time without its zone
        {"kept": True},
        [],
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
