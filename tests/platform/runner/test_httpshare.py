"""HOT-63: the runner's HTTP clients share one TLS context and a guest socket's transport; httpcore finds sniffio."""

from __future__ import annotations

import importlib.util
import tomllib
from collections import OrderedDict
from pathlib import Path

import certifi
import pytest

from agent_runner import httpshare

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


def test_sniffio_is_installed_with_the_runner() -> None:
    """httpcore imports sniffio on every request; without it the import is attempted again each time (HOT-63)."""
    assert importlib.util.find_spec("sniffio") is not None
    extras = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["optional-dependencies"]
    assert any(item.startswith("sniffio") for item in extras["platform"])
    package = ROOT / "scripts" / "macos-package"
    assert "sniffio>=1.3" in (package / "requirements.in").read_text(encoding="utf-8").splitlines()
    assert "sniffio==" in (package / "requirements.lock").read_text(encoding="utf-8")
