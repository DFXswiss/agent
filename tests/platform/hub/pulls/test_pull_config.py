"""The App variables are checked at the hub's start (ADR-1137 section 2, `agent_hub.config.load_config`)."""

from __future__ import annotations

import base64

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.config import ConfigError, load_config
from tests.platform.hub.conftest import hub_environ

PRD_URL = "https://agent.example.com"
"""A hub in `prd`, the only environment that reads the App variables (ADR-1778)."""


@pytest.fixture(scope="module")
def key_b64() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()
    )
    return base64.b64encode(pem).decode()


def test_without_the_app_variables_the_reader_is_not_configured() -> None:
    assert load_config(hub_environ()).github_app is None


def test_the_app_variables_give_the_credentials(key_b64: str) -> None:
    loaded = load_config(
        hub_environ(
            AGENT_HUB_PUBLIC_URL=PRD_URL,
            AGENT_HUB_GITHUB_APP_ID="42",
            AGENT_HUB_GITHUB_APP_INSTALLATION_ID="77",
            AGENT_HUB_GITHUB_APP_KEY=key_b64,
        )
    )
    assert loaded.github_app is not None
    assert (loaded.github_app.app_id, loaded.github_app.installation_id) == (42, 77)
    assert key_b64[:40] not in repr(loaded)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"AGENT_HUB_GITHUB_APP_ID": "42"}, "must be set together"),
        (
            {
                "AGENT_HUB_GITHUB_APP_ID": "x",
                "AGENT_HUB_GITHUB_APP_INSTALLATION_ID": "77",
                "AGENT_HUB_GITHUB_APP_KEY": "k",
            },
            "AGENT_HUB_GITHUB_APP_ID must be a positive decimal number",
        ),
        (
            {
                "AGENT_HUB_GITHUB_APP_ID": "42",
                "AGENT_HUB_GITHUB_APP_INSTALLATION_ID": "77",
                "AGENT_HUB_GITHUB_APP_KEY": "a2V5",
            },
            "AGENT_HUB_GITHUB_APP_KEY must be the base64 of an RSA private key",
        ),
    ],
)
def test_a_partial_or_malformed_set_refuses_the_start(overrides: dict[str, str], message: str) -> None:
    with pytest.raises(ConfigError, match=message) as raised:
        load_config(hub_environ(None, AGENT_HUB_PUBLIC_URL=PRD_URL, **overrides))
    assert "a2V5" not in str(raised.value)
