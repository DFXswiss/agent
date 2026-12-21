"""U-RUN-github (ADR-1417 addendum of 2026-12-21): a brief `github.get_pull_request` of a core pull request the hub
keeps fresh is answered from the hub without a request to GitHub (`agent_runner.github.hubpull`); a pull request the
hub does not keep, a hub out of reach, a malformed answer and a write of the task since the hub's state read GitHub as
before. Against the GitHub double and a real PostgreSQL."""

from __future__ import annotations

import json
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.crypto.ids import uuid7
from agent_runner.github import hubpull
from agent_runner.github.executors import EXECUTORS
from agent_runner.operations.extensions import OperationContext
from agent_runner.orgs.db import session
from agent_runner.sync.http import HubTransportError

from ..credentials.kit import ALICE, RELEASED_WG, Env
from .conftest import REPO, GitHub
from .test_executors import result_ok, with_env

TASK = "01930005-0000-7000-8000-0000000000d1"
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


OPERATION = SimpleNamespace(
    id=uuid7(), type="github.get_pull_request", actor_id=ALICE, owner_id=ALICE, wg_id=RELEASED_WG
)


def context_for(env: Env, params: Mapping[str, Any]) -> OperationContext:
    return OperationContext(
        context=env.context,
        operation=OPERATION,  # type: ignore[arg-type]
        session=SimpleNamespace(owner_id=ALICE, task_id=TASK),  # type: ignore[arg-type]
        params=params,
        data={},
        attempt=1,
        env=None,
    )


async def brief(env: Env) -> dict[str, Any]:
    result: dict[str, Any] = await EXECUTORS["github.get_pull_request"](context_for(env, {"repo": REPO, "number": 1}))
    result_ok("github.get_pull_request", result)
    return result


def asked_github(github: GitHub) -> bool:
    return any("graphql" in line or "/pulls/1" in line for line in github.journal())


async def write(
    env: Env, op_type: str, state: str, *, repo: str = REPO, age_s: float = 0, result: dict[str, Any] | None = None
) -> None:
    """An operation of the task, ended `age_s` seconds ago (`updated_at`)."""
    async with session(env.context.pool) as conn:
        await conn.execute(
            "INSERT INTO runner.operation (id, session_id, task_id, wg_id, type, state, params, result, updated_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now() - make_interval(secs => %s))",
            (
                uuid7(),
                uuid7(),
                TASK,
                RELEASED_WG,
                op_type,
                state,
                json.dumps({"repo": repo}),
                None if result is None else json.dumps(result),
                age_s,
            ),
        )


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
        assert hub.calls == [f"GET /v1/device/core-pulls/{REPO}/1"]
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
        HubTransportError("unreachable"),
        {"kept": True, "pull": {**PULL, "number": 2}},  # another pull request
        {"kept": True, "pull": {**PULL, "head": {"ref": "feature", "sha": "x"}}},
        {"kept": True, "pull": {**PULL, "mergeable": None}},  # an open one without its merge state
        {"kept": True, "pull": {**PULL, "as_of": "yesterday"}},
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


def test_a_write_of_the_task_since_the_hub_s_state_reads_github(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub may not have seen the task's own push or change yet: GitHub answers until the hub's state is newer."""
    use(monkeypatch, {"kept": True, "pull": {**PULL, "as_of": "2999-01-01T00:00:00.000Z"}})

    async def body(env: Env) -> None:
        await write(env, "github.comment", "succeeded")  # changes nothing a brief answer names
        await write(env, "github.push", "succeeded", repo="octo-org/other")  # another repository
        assert "hub_read_at" in await brief(env)
        await write(env, "github.push", "executing", age_s=7200)  # still running
        assert "hub_read_at" not in await brief(env)

    with_env(store_dsn, github, body)


def test_a_finished_write_after_the_hub_s_state_reads_github(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    use(monkeypatch, {"kept": True, "pull": {**PULL, "as_of": "2026-01-01T00:00:00.000Z"}})

    async def body(env: Env) -> None:
        assert "hub_read_at" in await brief(env)
        await write(env, "github.update_pull_request", "succeeded")  # just now: after the hub's state
        assert "hub_read_at" not in await brief(env)

    with_env(store_dsn, github, body)


def test_a_push_the_hub_has_seen_reads_the_hub(store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch) -> None:
    """The review after a push: the hub's head is the pushed one, so the hub answers although the push is newer than its
    state; a push of another head, or a rebase to another one, still reads GitHub."""
    use(monkeypatch, {"kept": True, "pull": {**PULL, "as_of": "2026-01-01T00:00:00.000Z"}})

    async def body(env: Env) -> None:
        await write(env, "github.merge_base", "succeeded")  # prepares a merge in the workspace, writes nothing yet
        await write(env, "github.push", "succeeded", result={"sha": HEAD})
        await write(env, "github.rebase", "succeeded", result={"new_sha": HEAD})
        assert "hub_read_at" in await brief(env)
        await write(env, "github.push", "succeeded", result={"sha": "3" * 40})
        assert "hub_read_at" not in await brief(env)

    with_env(store_dsn, github, body)
