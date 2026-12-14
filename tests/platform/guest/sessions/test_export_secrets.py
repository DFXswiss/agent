"""U-GST-contexts, non-leak: a session's model credential never reaches a workspace export or a checkpoint export
(owner decision of 2026-12-14: the second program's key and subscription token get every protection the first
program's credentials have; 05-runner.md section 10.2, ADR-072 sections 2 and 7).

For each owner record of both programs - the first program's `anthropic_api_key` and `claude_subscription`, the second
program's `openai_api_key` and `openai_subscription` (direct form) - the session is provisioned through the real
credential route (`PUT /v1/sessions/{id}/credential`, the control process hands it to the gateway's process), and then
its workspace (`POST .../files/export`) and its checkpoint (`POST .../context/export`) are exported through the real
routes. Every member name and every byte of both archives is scanned: no secret marker and no login account appear.
"""

from __future__ import annotations

import io
import tarfile
from pathlib import Path
from typing import Any

import pytest

from agent_guest import codex_runtime, contexts, sessions
from agent_guest.control import ControlContext
from agent_guest.sandbox import unit
from tests.platform.guest.conftest import ControlClient
from tests.platform.guest.sessions.test_codex_contexts import build_codex_session
from tests.platform.guest.sessions.test_contexts import LIMITS, OLD, RULE, build_session, with_repo

MARKER = "SECRETMARKER"
ACCOUNT = "acct-ACCOUNTMARKER-1"
CREDENTIALS: dict[str, tuple[str | None, dict[str, Any]]] = {
    "anthropic_api_key": (
        None,
        {"auth_header": "x-api-key", "auth_value": f"sk-ant-{MARKER}-0123456789", "access": "api_key"},
    ),
    "claude_subscription": (
        None,
        {"auth_header": "authorization", "auth_value": f"Bearer oat-{MARKER}-0123456789", "access": "subscription"},
    ),
    "openai_api_key": (
        "codex-app-server",
        {
            "auth_header": "authorization",
            "auth_value": f"Bearer sk-{MARKER}-0123456789",
            "access": "api_key",
            "wire": "openai-responses",
        },
    ),
    "openai_subscription": (
        "codex-app-server",
        {
            "auth_header": "authorization",
            "auth_value": f"Bearer access-{MARKER}-0123456789",
            "extra_headers": [{"name": "chatgpt-account-id", "value": ACCOUNT}],
            "access": "subscription",
            "wire": "openai-responses",
        },
    ),
}
"""Per owner record: the program of the session (None: the first) and the provisioning the runner sends for it."""


def body_of(kind: str, model: str) -> dict[str, Any]:
    _program, changes = CREDENTIALS[kind]
    return {
        "upstream_base_url": "https://provider.example",
        "extra_headers": [],
        "models_allowed": [{"model_id": model, "context_window": 400_000}],
        **changes,
    }


def archive_text(raw: bytes) -> str:
    """Every member name, link target and regular file's bytes of an archive (compressed or not), as text."""
    parts: list[str] = []
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:*") as archive:
        for member in archive.getmembers():
            parts += [member.name, member.linkname]
            if member.isreg():
                reader = archive.extractfile(member)
                assert reader is not None
                parts.append(reader.read().decode("utf-8", "replace"))
    return "\n".join(parts)


@pytest.mark.parametrize("kind", sorted(CREDENTIALS))
def test_no_credential_reaches_a_workspace_or_checkpoint_export(
    manager: sessions.SessionManager,
    context: ControlContext,
    control_client: ControlClient,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    program, _changes = CREDENTIALS[kind]
    monkeypatch.setattr(contexts, "SETTLE_SECONDS", 0.0)  # the transcript is written just before the export
    started: list[str] = []
    monkeypatch.setattr(sessions, "credential_provisioned", lambda _context, session_id: started.append(session_id))
    # a session of the program with its conversation (the first program's transcript, the second program's rollout)
    base = build_session(manager, context) if program is None else build_codex_session(manager, context)
    trees = with_repo(base)
    model = "claude-opus-5-5"
    if program is not None:
        model = "gpt-5.2-codex"
        # the program's own configuration, as a start writes it: it names the session token's variable, no credential
        config = base / unit.CODEX_CONFIG_SOURCE
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(codex_runtime.config_text(None, model), encoding="utf-8")
    assert sessions.session_program(context, OLD).name == (program or "claude-code")

    reply = control_client.request("PUT", f"/v1/sessions/{OLD}/credential", body_of(kind, model))
    assert (reply.status, reply.json()) == (200, {}), reply.body
    assert started == [OLD]  # taken: the control process handed it to the gateway's process

    workspace = control_client.request("POST", f"/v1/sessions/{OLD}/files/export", {"dir": ".", "exclude": RULE})
    assert workspace.status == 200, workspace.body
    checkpoint = control_client.request("POST", f"/v1/sessions/{OLD}/context/export", {**LIMITS, "trees": trees})
    assert checkpoint.status == 200, checkpoint.body

    for raw in (workspace.body, checkpoint.body):
        text = archive_text(raw)
        assert text  # the archive holds something to scan
        assert MARKER not in text
        assert "ACCOUNTMARKER" not in text
    assert "alpha" in archive_text(workspace.body)  # the workspace's own content is there
    # and nothing of the session's files on disk holds it either (memory only)
    for path in (*Path(base).rglob("*"), *Path(manager.paths.meta_dir).rglob("*")):
        if path.is_file() and not path.is_symlink():
            content = path.read_bytes()
            assert MARKER.encode() not in content
            assert b"ACCOUNTMARKER" not in content
