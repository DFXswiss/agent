"""``PUT /v1/sessions/{id}/credential`` never takes a plaintext provider key for a relay-only program (ADR-1027,
E-62), and takes a plaintext key of the second program only in that program's own direct form (owner decision of
2026-12-14)."""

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
DIRECT = {
    **BODY,
    "auth_header": "authorization",
    "auth_value": "Bearer sk-not-real-0123456789",
    "wire": "openai-responses",
}
"""The direct form of the second program's family (owner decision of 2026-12-14)."""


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


@pytest.mark.parametrize(
    ("program", "body", "pointer"),
    [
        ("antigravity-cli", BODY, "/auth_value"),  # relay-only: no plaintext key at all
        ("antigravity-cli", DIRECT, "/auth_value"),
        ("codex-app-server", BODY, "/wire"),  # the first program's form: never the second program's route
        ("claude-code", DIRECT, "/wire"),  # the second program's key never reaches the first program's upstream
    ],
)
def test_a_plaintext_key_of_another_form_is_refused_and_never_kept(
    *,
    control_client: ControlClient,
    context: ControlContext,
    session: Session,
    recorded: list[str],
    tmp_path: Path,
    program: str,
    body: dict[str, Any],
    pointer: str,
) -> None:
    meta(tmp_path, {"program": program})
    reply = control_client.request("PUT", f"/v1/sessions/{SESSION_ID}/credential", body)
    assert (reply.status, reply.json()) == (400, {"error": "request_invalid", "detail": {"pointers": [pointer]}})
    assert handoff(context).waiting() == []
    assert recorded == []


def test_the_second_program_takes_its_direct_form(
    control_client: ControlClient, context: ControlContext, session: Session, recorded: list[str], tmp_path: Path
) -> None:
    """Owner decision of 2026-12-14: the direct form of the second program's family is handed to the gateway's API
    process (memory only), as the first program's credential is."""
    meta(tmp_path, {"program": "codex-app-server"})
    reply = control_client.request("PUT", f"/v1/sessions/{SESSION_ID}/credential", DIRECT)
    assert (reply.status, reply.json()) == (200, {})
    assert recorded == [SESSION_ID]
    assert handoff(context).waiting() == [SESSION_ID]
    secret = "sk-not-real-0123456789"  # the key of `DIRECT`
    written = [path for path in tmp_path.rglob("*") if path.is_file() and secret in path.read_text(errors="replace")]
    assert written == []  # memory only: no file of the session holds the key


def test_the_programs_own_configuration_names_no_credential_and_no_provider() -> None:
    """The program reaches its model only through the gateway with its session token, in either form of the
    provisioning: its configuration takes no credential at all and names no provider address (``codex_runtime``)."""
    import inspect  # noqa: PLC0415

    from agent_guest import codex_runtime  # noqa: PLC0415

    # its inputs are the catalog, the model and the hub's decided profile - never a credential
    assert list(inspect.signature(codex_runtime.config_text).parameters) == [
        "catalog",
        "model_id",
        "profile",
        "orchestrator",
    ]
    text = codex_runtime.config_text(None, "gpt-6-codex")
    assert 'base_url = "http://127.0.0.1:7700/model/openai/v1"' in text
    assert 'env_key = "PLATFORM_SESSION_TOKEN"' in text
    assert "requires_openai_auth = false" in text
    for provider in ("api.openai.com", "chatgpt.com", "auth.openai.com", "auth.json"):
        assert provider not in text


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
    # memory only, the same proof as for the second program's direct form above
    files = [path for path in tmp_path.rglob("*") if path.is_file()]
    assert [path for path in files if "sk-not-real" in path.read_text(errors="replace")] == []
