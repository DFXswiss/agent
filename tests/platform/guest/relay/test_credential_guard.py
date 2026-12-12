"""``PUT /v1/sessions/{id}/credential`` never takes a plaintext provider key for a relay-only program (ADR-1027,
E-62)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_guest import relay, sessions
from agent_guest.control import ControlContext
from agent_guest.control_routes.credential import handoff
from agent_guest.state import Session
from tests.platform.guest.conftest import SESSION_ID, ControlClient

BODY = {
    "upstream_base_url": "https://api.example.test",
    "auth_header": "x-api-key",
    "auth_value": "sk-not-real-0123456789",
    "extra_headers": [],
    "access": "api_key",
    "models_allowed": [{"model_id": "gpt-6-codex", "context_window": 1000}],
}


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    calls: list[str] = []

    def record(context: ControlContext, session_id: str) -> bool:
        calls.append(session_id)
        return True

    monkeypatch.setattr(sessions, "credential_provisioned", record)
    monkeypatch.setattr(sessions, "paths_of", lambda context: sessions.Paths(meta_dir=str(tmp_path)))
    return calls


def meta(tmp_path: Path, value: Any) -> None:
    (tmp_path / f"{SESSION_ID}.json").write_text(json.dumps(value), encoding="utf-8")


@pytest.mark.parametrize("program", ["codex-app-server", "antigravity-cli"])
def test_a_plaintext_key_for_a_relay_only_program_is_refused_and_never_kept(
    *,
    control_client: ControlClient,
    context: ControlContext,
    session: Session,
    recorded: list[str],
    tmp_path: Path,
    program: str,
) -> None:
    meta(tmp_path, {"program": program})
    reply = control_client.request("PUT", f"/v1/sessions/{SESSION_ID}/credential", BODY)
    assert (reply.status, reply.json()) == (400, {"error": "request_invalid", "detail": {"pointers": ["/auth_value"]}})
    assert handoff(context).waiting() == []
    assert recorded == []


def test_an_unknown_recorded_program_is_refused_too(
    control_client: ControlClient, session: Session, recorded: list[str], tmp_path: Path
) -> None:
    meta(tmp_path, {"program": "other"})
    reply = control_client.request("PUT", f"/v1/sessions/{SESSION_ID}/credential", BODY)
    assert reply.status == 400
    assert recorded == []


@pytest.mark.parametrize("value", [{"program": "claude-code"}, {}, [1], None])
def test_the_first_program_keeps_its_provisioning(
    *,
    control_client: ControlClient,
    context: ControlContext,
    session: Session,
    recorded: list[str],
    tmp_path: Path,
    value: Any,
) -> None:
    if value is not None:
        meta(tmp_path, value)
    reply = control_client.request("PUT", f"/v1/sessions/{SESSION_ID}/credential", BODY)
    assert (reply.status, reply.json()) == (200, {})
    assert recorded == [SESSION_ID]
    assert sessions.session_program(context, SESSION_ID).name == relay.CLAUDE_CODE
