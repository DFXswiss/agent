"""Hermetic tests of the trusted Codex process primitives (no app-server or provider); carried over from #431 by
joshuakrueger-dfx."""

from __future__ import annotations

import io
import json
import os
import subprocess
from pathlib import Path
from typing import Any, cast

import pytest

from agent_guest import codex_runtime


class FakeChild:
    def __init__(self, stdin: Any, stdout: Any) -> None:
        self.stdin = stdin
        self.stdout = stdout

    def poll(self) -> int | None:
        return None


def test_fixed_configuration_has_no_credential_or_mutable_provider() -> None:
    text = codex_runtime.config_text()
    assert text.startswith('model_provider = "agent-gateway"\n')
    # ADR-1027: the gateway's Responses wire, whose only upstream is the central model relay; the session token alone
    assert 'base_url = "http://127.0.0.1:7700/model/openai/v1"' in text
    assert 'env_key = "PLATFORM_SESSION_TOKEN"' in text
    assert "requires_openai_auth = false" in text
    assert "supports_websockets = false" in text
    assert 'persistence = "none"' in text
    assert "test-" not in text


@pytest.mark.parametrize("content", [None, "{", "[]", "{}", '{"codex_app_server": {}}'])
def test_capability_is_absent_for_every_unattested_manifest(tmp_path: Path, content: str | None) -> None:
    path = tmp_path / "build.json"
    if content is not None:
        path.write_text(content)
    assert codex_runtime.load_capability(str(path)) is None


def test_capability_requires_both_exact_values(tmp_path: Path) -> None:
    path = tmp_path / "build.json"
    entry = {"capability": codex_runtime.CAPABILITY, "sha256": codex_runtime.SHA256}
    path.write_text(json.dumps({codex_runtime.MANIFEST_KEY: entry}))
    assert codex_runtime.load_capability(str(path)) == codex_runtime.Capability()
    for key in entry:
        changed = dict(entry)
        changed[key] = "other"
        path.write_text(json.dumps({codex_runtime.MANIFEST_KEY: changed}))
        assert codex_runtime.load_capability(str(path)) is None


def test_pipe_transport_reads_writes_times_out_and_closes() -> None:
    stdin_read, stdin_write = os.pipe()
    stdout_read, stdout_write = os.pipe()
    stdin = os.fdopen(stdin_write, "wb", buffering=0)
    stdout = os.fdopen(stdout_read, "rb", buffering=0)
    transport = codex_runtime.PipeTransport(cast(subprocess.Popen[bytes], FakeChild(stdin, stdout)))
    try:
        transport.write(b"request\n")
        assert os.read(stdin_read, 8) == b"request\n"
        with pytest.raises(TimeoutError):
            transport.read(8, 0)
        os.write(stdout_write, b"reply\n")
        assert transport.read(8, 1) == b"reply\n"
        transport.close()
        transport.close()
        assert transport.read(8, 1) == b""
        with pytest.raises(OSError, match="transport closed"):
            transport.write(b"again")
    finally:
        os.close(stdin_read)
        os.close(stdout_write)


def test_pipe_transport_requires_both_pipes() -> None:
    with pytest.raises(OSError, match="no stdio pipes"):
        codex_runtime.PipeTransport(cast(subprocess.Popen[bytes], FakeChild(None, io.BytesIO())))


def test_launch_uses_closed_environment_and_no_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []
    fake_child = FakeChild(io.BytesIO(), io.BytesIO())
    fake = cast(subprocess.Popen[bytes], fake_child)

    def popen(argv: list[str], **kwargs: Any) -> subprocess.Popen[bytes]:
        calls.append((argv, kwargs))
        return fake

    monkeypatch.setattr(subprocess, "Popen", popen)
    running = codex_runtime.launch(["systemd-run", "--", codex_runtime.BINARY], {"TOKEN": "value"})
    assert running.child is fake
    argv, kwargs = calls[0]
    assert argv == ["systemd-run", "--", codex_runtime.BINARY]
    assert kwargs["env"] == {
        "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
        "LANG": "C.UTF-8",
        "TOKEN": "value",
    }
    assert kwargs["stdin"] is subprocess.PIPE
    assert kwargs["stdout"] is subprocess.PIPE
    assert kwargs["stderr"] is subprocess.DEVNULL
    assert running.poll() is None
