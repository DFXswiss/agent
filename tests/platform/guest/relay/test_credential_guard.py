"""``PUT /v1/sessions/{id}/credential`` never takes a plaintext provider key for a relay-only program (ADR-1027,
E-62), and takes a plaintext key of the second program only in that program's own direct form (owner decision of
2026-12-14). In the relay form of the second program (its own records under ``CK``, opened and injected by the central
relay, ADR-538 section 3a row ``openai``) the guest holds the session grant only, never the key or login."""

from __future__ import annotations

import base64
import json
import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hpke
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_guest import bootkey, relay, sessions
from agent_guest.control import ControlContext
from agent_guest.control_routes.credential import handoff
from agent_guest.state import Session
from agent_runner.relay import grants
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


def second_program_relay_form(context: ControlContext, access: str) -> tuple[dict[str, Any], str]:
    """The relay form of a second-program session as the runner puts it (`agent_runner.model.relay.form`): the policy
    and the grant the central executor sealed to this start's boot key; and the grant token, as text."""
    boot = bootkey.BootKey(hpke, X25519PrivateKey.generate(), InvalidTag)
    vars(context)["boot_key"] = boot
    token = secrets.token_bytes(32)
    issued = grants.issue(
        session_id=SESSION_ID,
        device_id="01a269d0-0000-7000-8000-000000000003",
        executor="01a269d0-0000-7000-8000-000000000004",
        boot_key=boot.public_text,
        family="openai",
        wire="openai-responses",
        relay="https://relay.example/relay/v1",
        now=datetime.now(UTC),
        token=token,
    )
    body = {
        "relay": {"grant_id": issued.grant_id, "sealed": issued.sealed},
        "access": access,
        "models_allowed": [{"model_id": "gpt-6-codex", "context_window": 1000}],
    }
    return body, base64.urlsafe_b64encode(token).rstrip(b"=").decode()


@pytest.mark.parametrize("access", ["api_key", "subscription"])
def test_the_second_program_takes_the_relay_form_of_its_own_records(
    *,
    control_client: ControlClient,
    context: ControlContext,
    session: Session,
    recorded: list[str],
    tmp_path: Path,
    access: str,
) -> None:
    """Both own records of the second program run through the relay like the first program's: the guest opens the
    grant and hands the gateway the grant only - no key, no login and no account reaches the VM (the relay injects
    them, `agent_runner.relay.program_families`)."""
    meta(tmp_path, {"program": "codex-app-server"})
    body, token = second_program_relay_form(context, access)
    carried = json.dumps(body)
    assert token not in carried  # the runner carries ciphertext only
    reply = control_client.request("PUT", f"/v1/sessions/{SESSION_ID}/credential", body)
    assert reply.status == 200, reply.body
    assert reply.json()["grant"] == "opened"
    assert recorded == [SESSION_ID]
    waiting = handoff(context).take(SESSION_ID, {SESSION_ID})
    assert waiting is not None
    assert waiting["auth_value"] == f"Bearer {token}"
    assert waiting["upstream_base_url"] == "https://relay.example/relay/v1/openai-responses"
    assert (waiting["extra_headers"], waiting["relay"], waiting["access"]) == ([], True, access)
    assert "chatgpt-account-id" not in json.dumps(waiting)
    written = [path for path in tmp_path.rglob("*") if path.is_file() and token in path.read_text(errors="replace")]
    assert written == []  # memory only


@pytest.mark.parametrize("field", sorted(relay.PLAINTEXT_FIELDS))
@pytest.mark.parametrize("access", ["api_key", "subscription"])
def test_the_relay_form_of_the_second_program_carrying_a_secret_is_refused(
    *,
    control_client: ControlClient,
    context: ControlContext,
    session: Session,
    recorded: list[str],
    tmp_path: Path,
    field: str,
    access: str,
) -> None:
    """A relay form that also carries any field of a plaintext credential (a key, a login, an account header) is
    refused and never kept, for the second program as for every family."""
    meta(tmp_path, {"program": "codex-app-server"})
    body, _token = second_program_relay_form(context, access)
    values = {
        "upstream_base_url": "https://api.example.test",
        "auth_header": "authorization",
        "auth_value": "Bearer sk-not-real-0123456789",
        "extra_headers": [{"name": "chatgpt-account-id", "value": "acct-1"}],
        "wire": "openai-responses",
    }
    reply = control_client.request("PUT", f"/v1/sessions/{SESSION_ID}/credential", {**body, field: values[field]})
    assert reply.status == 400
    assert handoff(context).waiting() == []
    assert recorded == []


def test_the_programs_own_configuration_names_no_credential_and_no_provider() -> None:
    """The program reaches its model only through the gateway with its session token, in either form of the
    provisioning: its configuration takes no credential at all and names no provider address (``codex_runtime``)."""
    import inspect  # noqa: PLC0415

    from agent_guest import codex_runtime  # noqa: PLC0415

    # its inputs are the catalog, the model, the hub's decided profile and its compaction - never a credential
    assert list(inspect.signature(codex_runtime.config_text).parameters) == [
        "catalog",
        "model_id",
        "profile",
        "orchestrator",
        "compact_tokens",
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
