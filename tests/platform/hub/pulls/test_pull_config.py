"""The App variables are checked at the hub's start (ADR-1137 section 2, `agent_hub.config.load_config`), and loaded
only on the hub, the environment and the organization their provisioning record names (ADR-1778)."""

from __future__ import annotations

import base64

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub import github_access
from agent_hub.config import ConfigError, load_config
from tests.platform.hub.conftest import hub_environ
from tests.platform.hub.installation import ORG_A, ORG_B

LOCAL = "local"
"""The environment of the test hub's public URL (`localhost`)."""


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def key_b64(key: rsa.RSAPrivateKey) -> str:
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()
    )
    return base64.b64encode(pem).decode()


def _record(key: rsa.RSAPrivateKey, environment: str = LOCAL, org: str = ORG_A) -> str:
    return f"{environment}:{org}:{github_access.key_sha256(key)}"


def _variables(key_b64: str, **more: str) -> dict[str, str]:
    return {
        "AGENT_HUB_GITHUB_APP_ID": "42",
        "AGENT_HUB_GITHUB_APP_INSTALLATION_ID": "77",
        "AGENT_HUB_GITHUB_APP_KEY": key_b64,
        "AGENT_HUB_CORE_REPOS_ORG": ORG_A,
        **more,
    }


def test_without_the_app_variables_the_reader_is_not_configured() -> None:
    loaded = load_config(hub_environ())
    assert (loaded.github_app, loaded.github_refused) == (None, None)
    assert github_access.start_line(loaded.github_refused, LOCAL) is None


def test_the_app_variables_give_the_credentials_where_they_were_provisioned(
    key: rsa.RSAPrivateKey, key_b64: str
) -> None:
    loaded = load_config(hub_environ(None, **_variables(key_b64, AGENT_HUB_GITHUB_APP_PROVISIONED=_record(key))))
    assert loaded.github_app is not None
    assert (loaded.github_app.app_id, loaded.github_app.installation_id) == (42, 77)
    assert loaded.github_refused is None
    assert loaded.github_api_url == "https://api.github.com"
    assert key_b64[:40] not in repr(loaded)
    installed = github_access.installation_of(loaded)
    assert installed is not None
    assert installed.org_id == ORG_A
    assert github_access.installation_for(loaded, ORG_B) is None


@pytest.mark.parametrize(
    ("record", "org", "reason"),
    [
        (None, ORG_A, "provisioning_missing"),
        ("local:not-a-record", ORG_A, "provisioning_invalid"),
        ("stg", ORG_A, "other_environment"),
        ("prd", ORG_A, "other_environment"),
        ("local", None, "no_organization"),
        ("local-other-org", ORG_A, "other_organization"),
        ("local-other-key", ORG_A, "other_key"),
    ],
)
def test_a_credential_not_provisioned_for_this_hub_and_organization_is_never_loaded(
    key: rsa.RSAPrivateKey,
    key_b64: str,
    record: str | None,
    org: str | None,
    reason: str,
) -> None:
    """Misconfiguration fails closed: the hub starts, holds no credential, names the reason once and no value."""
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    records = {
        "stg": _record(key, "stg"),
        "prd": _record(key, "prd"),
        "local": _record(key),
        "local-other-org": _record(key, org=ORG_B),
        "local-other-key": _record(other),
    }
    variables = _variables(key_b64)
    if record is not None:
        variables["AGENT_HUB_GITHUB_APP_PROVISIONED"] = records.get(record, record)
    if org is None:
        variables["AGENT_HUB_CORE_REPOS_ORG"] = ""
    loaded = load_config(hub_environ(None, **variables))
    assert (loaded.github_app, loaded.github_refused) == (None, reason)
    assert github_access.installation_of(loaded) is None
    line = github_access.start_line(loaded.github_refused, LOCAL)
    assert line == f"agent-hub: github.credential_not_loaded environment=local reason={reason}"
    assert key_b64[:40] not in line


def test_a_record_of_another_environment_never_reads_the_key(key: rsa.RSAPrivateKey) -> None:
    """The key is not even parsed for a record of another environment: a malformed key does not stop that start."""
    variables = _variables("a2V5", AGENT_HUB_GITHUB_APP_PROVISIONED=_record(key, "prd"))
    assert load_config(hub_environ(None, **variables)).github_refused == "other_environment"


def test_the_api_url_names_the_organization_s_endpoint() -> None:
    assert load_config(hub_environ(AGENT_HUB_GITHUB_API_URL="http://127.0.0.1:9")).github_api_url == (
        "http://127.0.0.1:9"
    )
    for bad in ("ftp://x", "https://api.example/path", "https://user@host"):
        with pytest.raises(ConfigError, match="AGENT_HUB_GITHUB_API_URL"):
            load_config(hub_environ(AGENT_HUB_GITHUB_API_URL=bad))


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
def test_a_partial_or_malformed_set_of_a_matching_record_refuses_the_start(
    key: rsa.RSAPrivateKey, overrides: dict[str, str], message: str
) -> None:
    provisioned = {"AGENT_HUB_GITHUB_APP_PROVISIONED": _record(key), "AGENT_HUB_CORE_REPOS_ORG": ORG_A}
    with pytest.raises(ConfigError, match=message) as raised:
        load_config(hub_environ(None, **provisioned, **overrides))
    assert "a2V5" not in str(raised.value)
