"""The agent program of a start (``agent_program``, ADR-1027): a session runs exactly its program or fails visibly.

With access kind ``subscription`` (owner point ADR-1027 section 12 b and c), and on a guest whose gateway had no relay
upstream, a start of a relay-only program is ``409 combination_unavailable`` with cause ``relay``; with the relay
(every guest of this release) it is ``device_runtime`` until the session manager drives that program. The second
program is no relay-only program (owner decision of 2026-12-14: its direct form). Nothing is created and the first
program never runs instead (no fallback).
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_guest import relay, sessions
from agent_guest.control import ControlContext
from agent_guest.schema import SchemaSet
from agent_hub.agents import programs
from tests.platform.guest.conftest import ControlClient
from tests.platform.guest.sessions.conftest import SESSION, FakeSystem, request

PROGRAMS = ["codex-app-server", "antigravity-cli"]
RELAY_ONLY = ["antigravity-cli"]
"""The programs that run only through the central relay: the second program has its direct form too (owner decision of
2026-12-14), so its start never depends on the relay."""
PARENT = "01a1ee56-5e00-7001-8f1b-340691d99f01"


def started(program: str, access: str = "api_key") -> dict[str, Any]:
    body = {**request(), "agent_program": program, "tools": programs.state_tools(program)}
    body["model"] = {**body["model"], "access": access, "env": {}}
    return body


@pytest.mark.parametrize("program", PROGRAMS)
def test_a_start_without_the_hubs_tool_lists_is_decision_missing(
    manager: sessions.SessionManager,
    control_client: ControlClient,
    schemas: SchemaSet,
    context: ControlContext,
    program: str,
) -> None:
    """Rule E-76: the tool lists are the hub's (`agent_hub.agents.programs`); the guest chooses none of its own."""
    body = {key: value for key, value in started(program).items() if key != "tools"}
    reply = control_client.request("POST", "/v1/sessions", body)
    assert (reply.status, reply.json()) == (409, {"error": "decision_missing"})
    assert schemas.errors("guest/error.response.json", reply.json()) == []
    assert context.state.session(SESSION) is None


LIMITS = [
    ({"depth": 1, "parent_session_id": PARENT}, "subagents"),
    ({"profile": {"name": "review"}}, "profile"),
    ({"resume_claude_session_id": "c1"}, "restore"),
    ({"restore": {"claude_session_id": "c1", "object_id": "o1"}}, "restore"),
]


@pytest.mark.parametrize(("change", "cause"), LIMITS)
def test_what_the_third_program_does_not_run_yet_is_combination_unavailable(
    manager: sessions.SessionManager,
    context: ControlContext,
    change: dict[str, Any],
    cause: str,
) -> None:
    """ADR-1027 section 13: a subagent, a profile and a resume or restore are refused with the hub's cause - never
    `request_invalid`, so the runner ends such a session `combination_unavailable`, not `sandbox_failed`."""
    program = "antigravity-cli"
    assert sessions.further_limit({**started(program), **change}) == cause
    with pytest.raises(sessions.SessionError) as refused:
        manager._check({**started(program), **change})
    assert (refused.value.code, refused.value.cause) == ("combination_unavailable", cause)
    assert sessions.further_limit(started(program)) is None


@pytest.mark.parametrize("program", ["claude-code", "codex-app-server"])
@pytest.mark.parametrize(("change", "cause"), LIMITS)
def test_the_first_and_the_second_program_run_every_session_kind(
    manager: sessions.SessionManager, program: str, change: dict[str, Any], cause: str
) -> None:
    """The owner's decision of 2026-12-14 (ADR-1027): a subagent, a rights profile, a resume and a restore of the
    second program pass the guest's start check like the first program's (the next check of the second program is the
    golden's attestation of its runtime, `device_runtime`)."""
    assert cause in {"subagents", "profile", "restore"}
    body = {**request(), "agent_program": program} if program == "claude-code" else started(program)
    assert sessions.further_limit({**body, **change}) is None
    assert {"claude-code", "codex-app-server"} == sessions.FULL_PROGRAMS
    if program == "codex-app-server":
        with pytest.raises(sessions.SessionError) as refused:
            manager._further_check({**started(program), **change}, "codex")
        assert (refused.value.code, refused.value.cause) == ("combination_unavailable", "device_runtime")


@pytest.mark.parametrize("program", RELAY_ONLY)
def test_a_relay_only_program_without_the_relay_is_combination_unavailable_relay(
    *,
    manager: sessions.SessionManager,
    control_client: ControlClient,
    schemas: SchemaSet,
    context: ControlContext,
    fake_system: FakeSystem,
    monkeypatch: pytest.MonkeyPatch,
    program: str,
) -> None:
    monkeypatch.setattr(relay, "relay_upstream", lambda: False)  # a guest whose gateway had no relay upstream
    body = started(program)
    assert schemas.errors("guest/sessions-create.request.json", body) == []
    reply = control_client.request("POST", "/v1/sessions", body)
    assert reply.status == 409
    assert reply.json() == {"error": "combination_unavailable", "detail": {"cause": "relay"}}
    assert schemas.errors("guest/error.response.json", reply.json()) == []
    assert context.state.session(SESSION) is None  # nothing created, nothing else started
    assert fake_system.stopped == []


@pytest.mark.parametrize("program", RELAY_ONLY)
def test_with_the_relay_a_subscription_stays_relay_and_a_key_needs_the_runtime(
    manager: sessions.SessionManager,
    control_client: ControlClient,
    program: str,
) -> None:
    assert relay.relay_upstream()  # the relay of ADR-538 section 3a is this guest's gateway upstream
    login = control_client.request("POST", "/v1/sessions", started(program, "subscription"))
    assert (login.status, login.json()) == (409, {"error": "combination_unavailable", "detail": {"cause": "relay"}})
    key = control_client.request("POST", "/v1/sessions", started(program))
    assert (key.status, key.json()) == (
        409,
        {"error": "combination_unavailable", "detail": {"cause": "device_runtime"}},
    )


@pytest.mark.parametrize("upstream", [True, False])
@pytest.mark.parametrize("access", ["api_key", "subscription"])
def test_the_second_program_needs_no_relay_for_either_access(
    manager: sessions.SessionManager,
    control_client: ControlClient,
    monkeypatch: pytest.MonkeyPatch,
    upstream: bool,
    access: str,
) -> None:
    """Owner decision of 2026-12-14: the second program runs on its direct form as well, with its key and with its
    subscription login, so neither a missing relay upstream nor the subscription is a cause `relay`; its next check is
    the golden's attestation of its runtime (`device_runtime`)."""
    monkeypatch.setattr(relay, "relay_upstream", lambda: upstream)
    reply = control_client.request("POST", "/v1/sessions", started("codex-app-server", access))
    assert (reply.status, reply.json()) == (
        409,
        {"error": "combination_unavailable", "detail": {"cause": "device_runtime"}},
    )


def test_the_first_program_runs_named_or_absent(
    manager: sessions.SessionManager, control_client: ControlClient
) -> None:
    named = control_client.request("POST", "/v1/sessions", {**request(), "agent_program": "claude-code"})
    assert (named.status, named.json()["state"]) == (200, "sandbox_ready")  # with the guest's boot key (ADR-538 P3)
    assert sessions.program_check(request()).name == "claude-code"


@pytest.mark.parametrize("program", ["codex", "gemini", "Claude-Code"])
def test_an_unknown_program_is_refused(
    manager: sessions.SessionManager, control_client: ControlClient, program: str
) -> None:
    reply = control_client.request("POST", "/v1/sessions", {**request(), "agent_program": program})
    assert (reply.status, reply.json()["error"]) == (400, "request_invalid")
    with pytest.raises(sessions.SessionError) as error:
        sessions.program_check({**request(), "agent_program": program})
    assert (error.value.code, error.value.cause) == ("request_invalid", None)
