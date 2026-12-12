"""The agent program of a start (``agent_program``, ADR-1027): a session runs exactly its program or fails visibly.

With access kind ``subscription`` (owner point ADR-1027 section 12 b and c), and on a guest whose gateway had no relay
upstream, a start of a relay-only program is ``409 combination_unavailable`` with cause ``relay``; with the relay
(every guest of this release) it is ``device_runtime`` until the session manager drives that program. Nothing is
created and the first program never runs instead (no fallback).
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_guest import relay, sessions
from agent_guest.control import ControlContext
from agent_guest.schema import SchemaSet
from tests.platform.guest.conftest import ControlClient
from tests.platform.guest.sessions.conftest import SESSION, FakeSystem, request

PROGRAMS = ["codex-app-server", "antigravity-cli"]


def started(program: str, access: str = "api_key") -> dict[str, Any]:
    body = {**request(), "agent_program": program}
    body["model"] = {**body["model"], "access": access, "env": {}}
    return body


@pytest.mark.parametrize("program", PROGRAMS)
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


@pytest.mark.parametrize("program", PROGRAMS)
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
