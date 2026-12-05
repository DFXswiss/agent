"""HOT-63: the runner's HTTP clients share one TLS context and a guest socket's transport; httpcore finds sniffio."""

from __future__ import annotations

import asyncio
import importlib.util
import time
import tomllib
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import certifi
import httpx
import pytest

from agent_runner import httpshare
from agent_runner.dfxdebug import client as dfxdebug_client
from agent_runner.dfxdebug.access import SignIn
from agent_runner.github.client import GitHubClient, RateGate
from agent_runner.orchestrator.journal import Relay, forward
from agent_runner.quota import reader

ROOT = Path(__file__).resolve().parents[3]


def test_one_tls_context_per_trust_setting_and_certificate_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(httpshare, "_contexts", {})
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    plain, trusted = httpshare.tls_context(trust_env=False), httpshare.tls_context()
    assert plain is httpshare.tls_context(trust_env=False)
    assert trusted is httpshare.tls_context()
    assert plain is not trusted
    monkeypatch.setenv("SSL_CERT_FILE", certifi.where())
    other = httpshare.tls_context()
    assert other is not trusted
    assert other is httpshare.tls_context()
    assert httpshare.tls_context(trust_env=False) is plain  # without trust_env the variables do not count
    assert len(httpshare._contexts) == 3


def test_guest_transports_are_shared_per_socket_and_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(httpshare, "_guests", OrderedDict())
    monkeypatch.setattr(httpshare, "GUEST_TRANSPORTS", 2)
    a = httpshare.guest_transport("/run/a.sock")
    b = httpshare.guest_transport("/run/b.sock")
    assert a is not httpshare.guest_transport("/run/a.sock")  # a fresh wrapper ...
    assert a.inner is httpshare.guest_transport("/run/a.sock").inner  # ... around the one transport; a is newest
    httpshare.guest_transport("/run/c.sock")  # the least recently used (b) goes
    assert list(httpshare._guests) == ["/run/a.sock", "/run/c.sock"]
    assert httpshare.guest_transport("/run/b.sock").inner is not b.inner


def test_the_clients_made_per_call_pass_the_shared_context(monkeypatch: pytest.MonkeyPatch) -> None:
    """A client per call that leaves out `verify=` builds a TLS context with the CA bundle again (HOT-63): every such
    client of the runner hands httpx the process's context."""
    seen: list[object] = []
    real = httpx.AsyncClient.__init__

    def init(self: httpx.AsyncClient, *args: Any, **kwargs: Any) -> None:
        seen.append(kwargs.get("verify"))
        real(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", init)
    refused = httpx.MockTransport(lambda _request: httpx.Response(403, stream=httpx.ByteStream(b"{}")))
    monkeypatch.setattr(dfxdebug_client, "transport", refused)
    env: Any = SimpleNamespace(transport=refused, timeout=5.0, hub_url="https://hub.example", line=lambda _text: None)
    relay = Relay(pending_id="p1", method="GET", target="/v1/health", headers={}, body=b"")
    sign_in = SignIn(record_id="r", owner_id="o", api_url="https://api.example", address="a", signature="s")

    async def body() -> None:
        await reader.default_client().aclose()
        await GitHubClient(
            api_url="https://api.example", web_url="https://example", token=None, wall=time.time, sleep=asyncio.sleep,
            gate=RateGate(),
        ).aclose()  # fmt: skip
        assert (await forward(env, relay))["status"] == 403
        with pytest.raises(dfxdebug_client.Refused):
            await dfxdebug_client.query(sign_in, {})

    asyncio.run(body())
    plain, trusted = httpshare.tls_context(trust_env=False), httpshare.tls_context()
    assert seen == [plain, plain, plain, trusted]


def test_sniffio_is_installed_with_the_runner() -> None:
    """httpcore imports sniffio on every request; without it the import is attempted again each time (HOT-63)."""
    assert importlib.util.find_spec("sniffio") is not None
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert any(item.startswith("sniffio") for item in project["dependencies"])  # every install of the runner
    package = ROOT / "scripts" / "macos-package"
    assert "sniffio>=1.3" in (package / "requirements.in").read_text(encoding="utf-8").splitlines()
    assert "sniffio==" in (package / "requirements.lock").read_text(encoding="utf-8")
