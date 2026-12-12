"""The agent program of a start (``agent_program``, ADR-1027): a session runs exactly its program or fails visibly.

Every guest of this stand lacks the boot key of P3, so a start of a relay-only program is ``409
combination_unavailable`` with cause ``relay``; with an opener in place it is still ``device_runtime`` until the session
manager drives that program. Nothing is created and the first program never runs instead (no fallback).
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from agent_guest import relay, sessions
from agent_guest.control import ControlContext
from agent_guest.schema import SchemaSet
from tests.platform.guest.conftest import ControlClient
from tests.platform.guest.sessions.conftest import SESSION, FakeSystem, request


class Opener:
    def open(self, sealed: str, session_id: str) -> str:
        return "grant-token-for-tests-0123456789"


@pytest.fixture(autouse=True)
def no_opener() -> Iterator[None]:
    relay.install_opener(None)
    yield
    relay.install_opener(None)


@pytest.mark.parametrize("program", ["codex-app-server", "antigravity-cli"])
def test_a_relay_only_program_without_the_boot_key_is_combination_unavailable_relay(
    *,
    manager: sessions.SessionManager,
    control_client: ControlClient,
    schemas: SchemaSet,
    context: ControlContext,
    fake_system: FakeSystem,
    program: str,
) -> None:
    body = {**request(), "agent_program": program}
    assert schemas.errors("guest/sessions-create.request.json", body) == []
    reply = control_client.request("POST", "/v1/sessions", body)
    assert reply.status == 409
    assert reply.json() == {"error": "combination_unavailable", "detail": {"cause": "relay"}}
    assert schemas.errors("guest/error.response.json", reply.json()) == []
    assert context.state.session(SESSION) is None  # nothing created, nothing else started
    assert fake_system.stopped == []


@pytest.mark.parametrize("program", ["codex-app-server", "antigravity-cli"])
def test_with_an_opener_the_program_still_needs_its_runtime(
    manager: sessions.SessionManager, control_client: ControlClient, program: str
) -> None:
    relay.install_opener(Opener())
    reply = control_client.request("POST", "/v1/sessions", {**request(), "agent_program": program})
    assert (reply.status, reply.json()) == (409, {"error": "combination_unavailable", "detail": {"cause": "device_runtime"}})


def test_the_first_program_runs_named_or_absent(manager: sessions.SessionManager, control_client: ControlClient) -> None:
    named = control_client.request("POST", "/v1/sessions", {**request(), "agent_program": "claude-code"})
    assert (named.status, named.json()) == (200, {"state": "sandbox_ready"})
    assert sessions.program_check(request()).name == "claude-code"


@pytest.mark.parametrize("program", ["codex", "gemini", "Claude-Code"])
def test_an_unknown_program_is_refused(
    manager: sessions.SessionManager, control_client: ControlClient, schemas: SchemaSet, program: str
) -> None:
    reply = control_client.request("POST", "/v1/sessions", {**request(), "agent_program": program})
    assert (reply.status, reply.json()["error"]) == (400, "request_invalid")
    with pytest.raises(sessions.SessionError) as error:
        sessions.program_check({"agent_program": program})
    assert (error.value.code, error.value.cause) == ("request_invalid", None)
