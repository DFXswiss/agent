"""U-HUB-dfx-app (ADR-1759 section 5): the settings of the hub's own key of the one GitHub App of DFX Agent, the
scope the process builds from them, the verification job, and that no Agent API route reaches the provider."""

from __future__ import annotations

import base64
import logging
import re
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.config import ConfigError, load_config
from agent_hub.dfx_app import jobs, shared
from agent_hub.dfx_app.provider import DfxAppError
from tests.platform.hub.conftest import hub_environ
from tests.platform.hub.dfx_app.support import INSTALLATION, TENANT, GitHub

ROOT = Path(__file__).resolve().parents[4]


def _b64(key: rsa.RSAPrivateKey) -> str:
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    return base64.b64encode(pem).decode()


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def other_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _with(overrides: dict[str, str]) -> dict[str, str]:
    environ = hub_environ()
    environ.update(overrides)
    return environ


def _environ(key: rsa.RSAPrivateKey, **more: str) -> dict[str, str]:
    return _with(
        {
            "AGENT_HUB_DFX_APP_INSTALLATION_ID": str(INSTALLATION),
            "AGENT_HUB_DFX_APP_KEY": _b64(key),
            "AGENT_HUB_CORE_REPOS_ORG": TENANT,
        }
        | more
    )


def test_without_the_settings_there_is_no_provider() -> None:
    loaded = load_config(hub_environ())
    assert loaded.dfx_app is None
    assert shared.build(loaded) is None


def test_the_settings_give_the_credentials_without_showing_the_key(key: rsa.RSAPrivateKey) -> None:
    loaded = load_config(_environ(key))
    assert loaded.dfx_app is not None
    assert loaded.dfx_app.installation_id == INSTALLATION
    assert _b64(key)[60:120] not in repr(loaded)


@pytest.mark.parametrize(
    ("environ", "message"),
    [
        ({"AGENT_HUB_DFX_APP_INSTALLATION_ID": "4242"}, "must be set together"),
        ({"AGENT_HUB_DFX_APP_KEY": "eA=="}, "must be set together"),
        (
            {
                "AGENT_HUB_DFX_APP_INSTALLATION_ID": "0042",
                "AGENT_HUB_DFX_APP_KEY": "eA==",
                "AGENT_HUB_CORE_REPOS_ORG": TENANT,
            },
            "positive decimal number",
        ),
        (
            {"AGENT_HUB_DFX_APP_INSTALLATION_ID": "4242", "AGENT_HUB_DFX_APP_KEY": "eA=="},
            "needs AGENT_HUB_CORE_REPOS_ORG",
        ),
        (
            {
                "AGENT_HUB_DFX_APP_INSTALLATION_ID": "4242",
                "AGENT_HUB_DFX_APP_KEY": "eA==",
                "AGENT_HUB_CORE_REPOS_ORG": TENANT,
            },
            "RSA private key",
        ),
    ],
)
def test_incomplete_or_malformed_settings_stop_the_start_without_a_value(environ: dict[str, str], message: str) -> None:
    with pytest.raises(ConfigError, match=message) as raised:
        load_config(_with(environ))
    assert "eA==" not in str(raised.value)


def test_the_readers_key_is_never_repurposed(key: rsa.RSAPrivateKey, other_key: rsa.RSAPrivateKey) -> None:
    reader = {
        "AGENT_HUB_GITHUB_APP_ID": "42",
        "AGENT_HUB_GITHUB_APP_INSTALLATION_ID": "77",
    }
    with pytest.raises(ConfigError, match="must be a key of its own"):
        load_config(_environ(key, AGENT_HUB_GITHUB_APP_KEY=_b64(key), **reader))


def test_the_reader_app_and_the_one_app_are_never_configured_together(
    key: rsa.RSAPrivateKey, other_key: rsa.RSAPrivateKey
) -> None:
    environ = _environ(
        key,
        AGENT_HUB_GITHUB_APP_ID="42",
        AGENT_HUB_GITHUB_APP_INSTALLATION_ID="77",
        AGENT_HUB_GITHUB_APP_KEY=_b64(other_key),
    )
    with pytest.raises(ConfigError, match="no parallel credentials") as raised:
        load_config(environ)
    assert _b64(other_key)[60:120] not in str(raised.value)


def test_the_scope_is_the_eight_core_repositories_with_their_aliases(key: rsa.RSAPrivateKey) -> None:
    loaded = load_config(
        _environ(key, AGENT_HUB_CORE_REPO_ALIASES="api=DFXswiss/fixture-api,internal=DFXswiss/fixture-internal")
    )
    found = shared.scope(loaded)
    assert len(found) == 8
    assert {"dfxswiss/fixture-api", "dfxswiss/fixture-internal"} <= {repo.lower() for repo in found}
    unmapped = shared.scope(load_config(_environ(key)))
    assert len(unmapped) == 6


def test_the_job_builds_verifies_and_logs_no_secret(key: rsa.RSAPrivateKey, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    github = GitHub()
    loaded = load_config(_environ(key))
    shared.configure(shared.build(loaded, transport=httpx.MockTransport(github.handler), clock=lambda: github.clock[0]))
    try:
        assert jobs.verify(SimpleNamespace(config=loaded)) == 1
        assert "dfx_app.verify ok app_id=6080269" in caplog.text
        assert "key=SHA256:" in caplog.text
        github.app["id"] = 1
        assert jobs.verify(SimpleNamespace(config=loaded)) == 0
        assert "code=identity_mismatch" in caplog.text
        with pytest.raises(DfxAppError) as raised:
            shared.role("writer").client("merge", "DFXswiss/agent", tenant=TENANT)
        assert raised.value.code in {"identity_mismatch", "authorization_missing"}
        assert _b64(key)[60:120] not in caplog.text
    finally:
        shared.configure(None)


def test_without_a_provider_every_role_is_refused_not_configured() -> None:
    shared.configure(None)
    with pytest.raises(DfxAppError) as raised:
        shared.role("writer")
    assert raised.value.code == "not_configured"
    assert jobs.verify(SimpleNamespace(config=load_config(hub_environ()))) == 0


def test_no_agent_api_route_reaches_the_provider() -> None:
    """The provider calls GitHub; it runs in the hub's jobs only, never inside a request (ADR-1191)."""
    pattern = re.compile(r"agent_hub\.dfx_app|from agent_hub import dfx_app")
    offenders = [
        str(path.relative_to(ROOT))
        for path in (ROOT / "src" / "agent_hub").rglob("*.py")
        if ("routes" in path.name or path.parent.name == "routes") and pattern.search(path.read_text())
    ]
    assert offenders == []
