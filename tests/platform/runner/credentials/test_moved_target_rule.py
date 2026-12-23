"""U-RUN-rules: the runner carries the hub's moved-target rule to its guests (ADR-1316 P9b, decision D-5;
`agent_runner.rules.moved_target`).

The device state names the rule's version; the runner fetches the rule once per version and hands it to every main
session of a guest that applies it. It holds no rule of its own: a rule it cannot fetch or use is not held, and a hub
that names no version (before P9b) leaves the sessions without one.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.movedtarget import rule as hub_rule
from agent_runner.rules import moved_target, session_request
from agent_runner.sessions.extensions import request_amenders
from agent_runner.sessions.records import LocalSession
from agent_runner.sync.http import HubTransportError

RULE = json.loads(json.dumps(hub_rule.RULE))


class Client:
    """The hub client of the sync runtime: answers `GET /v1/device/moved-target-rule` with `answer` (or raises it)."""

    def __init__(self, answer: Any) -> None:
        self.answer = answer
        self.calls: list[tuple[str, str]] = []

    async def request(self, method: str, target: str) -> Any:
        self.calls.append((method, target))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class Log:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def write(self, text: str) -> None:
        self.lines.append(text)

    def flush(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _no_rule() -> Any:
    moved_target.forget()
    yield
    moved_target.forget()


def context(monkeypatch: pytest.MonkeyPatch, answer: Any) -> tuple[Any, Client]:
    client = Client(answer)
    monkeypatch.setattr(moved_target, "runtime", lambda _context: SimpleNamespace(client=client))
    return SimpleNamespace(log=Log(), pool=None), client


def session(depth: int = 0) -> LocalSession:
    return LocalSession(
        id="0193000b-0000-7000-8000-000000000001",
        task_id="0193000b-0000-7000-8000-000000000002",
        org_id="0193000b-0000-7000-8000-000000000003",
        wg_id="0193000b-0000-7000-8000-000000000005",
        vm_id="vm-00000001",
        parent_id=None if depth == 0 else "0193000b-0000-7000-8000-000000000009",
        depth=depth,
        state="sandbox_ready",
        claude_session_id=None,
        model_access="platform",
        model_id=None,
        owner_id=None,
        created_at=datetime(2026, 12, 21, tzinfo=UTC),
        ready_at=None,
        ended_at=None,
    )


def test_the_rule_is_fetched_once_per_version(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, client = context(monkeypatch, RULE)
    desired = {moved_target.FIELD: hub_rule.VERSION}
    asyncio.run(moved_target.take(ctx, desired))
    asyncio.run(moved_target.take(ctx, desired))
    assert client.calls == [("GET", moved_target.TARGET)]
    assert moved_target.held() == RULE
    assert ctx.log.lines == [f"runner.rules moved_target_rule version={hub_rule.VERSION}\n"]
    # a new version is fetched again
    client.answer = {**RULE, "version": hub_rule.VERSION + 1}
    asyncio.run(moved_target.take(ctx, {moved_target.FIELD: hub_rule.VERSION + 1}))
    assert len(client.calls) == 2
    assert moved_target.held() == client.answer


@pytest.mark.parametrize(
    "answer",
    [
        HubTransportError("down"),
        {"version": hub_rule.VERSION},  # no patterns
        {**RULE, "version": hub_rule.VERSION + 1},  # another version than the device state names
        [RULE],
    ],
)
def test_a_rule_that_cannot_be_fetched_or_used_is_not_held(monkeypatch: pytest.MonkeyPatch, answer: Any) -> None:
    ctx, _client = context(monkeypatch, answer)
    asyncio.run(moved_target.take(ctx, {moved_target.FIELD: hub_rule.VERSION}))
    assert moved_target.held() is None
    assert ctx.log.lines[-1].startswith("runner.rules moved_target_unusable")


def test_without_a_hub_connection_nothing_is_fetched_and_the_held_rule_stays(monkeypatch: pytest.MonkeyPatch) -> None:
    """A device state names another version while the daemon has no sync runtime (`runtime(context)` is None): the
    runner fetches nothing and keeps the rule it holds until a runtime is there."""
    ctx, client = context(monkeypatch, RULE)
    asyncio.run(moved_target.take(ctx, {moved_target.FIELD: hub_rule.VERSION}))
    assert moved_target.held() == RULE
    monkeypatch.setattr(moved_target, "runtime", lambda _context: None)
    asyncio.run(moved_target.take(ctx, {moved_target.FIELD: hub_rule.VERSION + 1}))
    assert client.calls == [("GET", moved_target.TARGET)]
    assert moved_target.held() == RULE
    assert len(ctx.log.lines) == 1


def test_a_hub_that_names_no_version_leaves_the_sessions_without_a_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, client = context(monkeypatch, RULE)
    asyncio.run(moved_target.take(ctx, {moved_target.FIELD: hub_rule.VERSION}))
    asyncio.run(moved_target.take(ctx, {}))
    asyncio.run(moved_target.take(ctx, None))  # no device state: nothing changes
    assert moved_target.held() is None
    assert len(client.calls) == 1


@pytest.mark.parametrize(("depth", "applies", "expected"), [(0, True, True), (1, True, False), (0, False, False)])
def test_the_rule_goes_with_a_main_session_of_a_guest_that_applies_it(
    monkeypatch: pytest.MonkeyPatch, depth: int, applies: bool, expected: bool
) -> None:
    ctx, _client = context(monkeypatch, RULE)
    asyncio.run(moved_target.take(ctx, {moved_target.FIELD: hub_rule.VERSION}))

    async def current_guest(_pool: Any, _vm: str | None, feature: Any) -> bool:
        assert feature.name == "MOVED-TARGET-RULE"
        return applies

    monkeypatch.setattr(moved_target, "current_guest", current_guest)
    request: dict[str, Any] = {}
    asyncio.run(moved_target.amend(ctx, session(depth), request))
    assert ("moved_target_rule" in request) is expected
    if expected:
        assert request["moved_target_rule"] == RULE


def test_no_rule_held_adds_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    request: dict[str, Any] = {}
    asyncio.run(moved_target.amend(SimpleNamespace(pool=None), session(), request))
    assert request == {}


def test_the_amender_is_registered_also_for_a_resumed_session() -> None:
    found = {item.name: item for item in request_amenders()}
    assert found["rules.moved_target"].amend is moved_target.amend
    assert found["rules.moved_target"].on_resume
    assert session_request.AMENDERS[-1].name == "rules.moved_target"
