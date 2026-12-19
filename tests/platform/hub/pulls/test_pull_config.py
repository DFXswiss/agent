"""The App variables are checked at the hub's start (ADR-1137 section 2, `agent_hub.config.load_config`), and loaded
only on the exact hub, for the organization, at the API and with the key their provisioning record names (ADR-1778)."""

from __future__ import annotations

import base64

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub import github_access
from agent_hub.config import ConfigError, load_config
from tests.platform.hub.conftest import TEST_PUBLIC_URL, hub_environ
from tests.platform.hub.installation import ORG_A, ORG_B

LOCAL = "local"
"""The environment of the test hub's public URL (`localhost`)."""
ORIGIN = TEST_PUBLIC_URL.rstrip("/")
"""The test hub's public origin."""
API = "http://127.0.0.1:8790"
"""An invented API origin (a GitHub double on the loopback)."""


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def key_b64(key: rsa.RSAPrivateKey) -> str:
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()
    )
    return base64.b64encode(pem).decode()


def _record(
    key: rsa.RSAPrivateKey, *, origin: str = ORIGIN, org: str = ORG_A, api: str = API, writer: str = "no"
) -> str:
    return f"origin={origin};org={org};key={github_access.key_sha256(key)};api={api};writer={writer}"


def _variables(key_b64: str, **more: str) -> dict[str, str]:
    return {
        "AGENT_HUB_GITHUB_APP_ID": "42",
        "AGENT_HUB_GITHUB_APP_INSTALLATION_ID": "77",
        "AGENT_HUB_GITHUB_APP_KEY": key_b64,
        "AGENT_HUB_CORE_REPOS_ORG": ORG_A,
        "AGENT_HUB_GITHUB_API_URL": API,
        **more,
    }


def test_without_the_app_variables_the_reader_is_not_configured() -> None:
    loaded = load_config(hub_environ())
    assert (loaded.github_app, loaded.github_refused, loaded.github_api_url) == (None, None, None)
    assert github_access.start_line(loaded.github_refused, LOCAL) is None
    assert github_access.installation_of(loaded) is None


@pytest.mark.parametrize("writer", ["no", "yes"])
def test_the_app_variables_give_the_credentials_where_they_were_provisioned(
    key: rsa.RSAPrivateKey, key_b64: str, writer: str
) -> None:
    record = _record(key, writer=writer)
    loaded = load_config(hub_environ(None, **_variables(key_b64, AGENT_HUB_GITHUB_APP_PROVISIONED=record)))
    assert loaded.github_app is not None
    assert (loaded.github_app.app_id, loaded.github_app.installation_id) == (42, 77)
    assert (loaded.github_refused, loaded.github_api_url, loaded.github_writer) == (None, API, writer == "yes")
    assert key_b64[:40] not in repr(loaded)
    installed = github_access.installation_of(loaded)
    assert installed is not None
    assert (installed.org_id, installed.api_url, installed.writer) == (ORG_A, API, writer == "yes")
    assert github_access.installation_for(loaded, ORG_B) is None


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("missing", "provisioning_missing"),
        ("malformed", "provisioning_invalid"),
        ("no-api-field", "provisioning_invalid"),
        ("writer-maybe", "provisioning_invalid"),
        ("prd-record-copied", "other_origin"),
        ("forged-other-origin", "other_origin"),
        ("no-organization", "no_organization"),
        ("other-organization", "other_organization"),
        ("api-unset", "api_missing"),
        ("api-wrong", "other_api"),
        ("other-key", "other_key"),
    ],
)
def test_a_credential_not_provisioned_for_this_hub_is_never_loaded(
    key: rsa.RSAPrivateKey, key_b64: str, case: str, reason: str
) -> None:
    """Misconfiguration fails closed: the hub starts, holds no credential, names the reason once and no value. A
    production record copied to this hub names production's origin (`agent.example.test`, a host without `dev-` or
    `stg-`), a forged record another hub's origin: neither is this hub's origin, so neither loads."""
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    variables = _variables(key_b64)
    record: str | None = {
        "missing": None,
        "malformed": "local:not-a-record",
        "no-api-field": _record(key).replace(f";api={API}", ""),
        "writer-maybe": _record(key, writer="maybe"),
        "prd-record-copied": _record(key, origin="https://agent.example.test"),
        "forged-other-origin": _record(key, origin="https://dev-other.example.test"),
        "other-organization": _record(key, org=ORG_B),
        "other-key": _record(other),
    }.get(case, _record(key))
    if record is not None:
        variables["AGENT_HUB_GITHUB_APP_PROVISIONED"] = record
    if case == "no-organization":
        variables["AGENT_HUB_CORE_REPOS_ORG"] = ""
    if case == "api-unset":
        variables["AGENT_HUB_GITHUB_API_URL"] = ""
    if case == "api-wrong":
        variables["AGENT_HUB_GITHUB_API_URL"] = "https://api.github.com"
    loaded = load_config(hub_environ(None, **variables))
    assert (loaded.github_app, loaded.github_refused, loaded.github_api_url) == (None, reason, None)
    assert github_access.installation_of(loaded) is None
    line = github_access.start_line(loaded.github_refused, LOCAL)
    assert line == f"agent-hub: github.credential_not_loaded environment=local reason={reason}"
    assert key_b64[:40] not in line


def test_an_unknown_host_with_a_production_record_loads_nothing(key: rsa.RSAPrivateKey, key_b64: str) -> None:
    """A host the hub's switches count as `prd` (a DNS name without `dev-` or `stg-`) loads no credential whose record
    names another origin: the environment class never decides it."""
    unknown = "https://agent.unknown-host.test"
    record = _record(key, origin="https://agent.example.test")
    loaded = load_config(
        hub_environ(None, AGENT_HUB_PUBLIC_URL=unknown, **_variables(key_b64, AGENT_HUB_GITHUB_APP_PROVISIONED=record))
    )
    assert loaded.features.environment == "prd"
    assert (loaded.github_app, loaded.github_refused) == (None, "other_origin")
    exact = _record(key, origin=unknown)
    loaded = load_config(
        hub_environ(None, AGENT_HUB_PUBLIC_URL=unknown, **_variables(key_b64, AGENT_HUB_GITHUB_APP_PROVISIONED=exact))
    )
    assert loaded.github_app is not None  # the record names exactly this hub


def test_a_record_of_another_hub_never_reads_the_key(key: rsa.RSAPrivateKey) -> None:
    """The key is not even parsed for a record of another hub: a malformed key does not stop that start."""
    variables = _variables("a2V5", AGENT_HUB_GITHUB_APP_PROVISIONED=_record(key, origin="https://agent.example.test"))
    assert load_config(hub_environ(None, **variables)).github_refused == "other_origin"


def test_the_api_url_is_an_origin_without_default() -> None:
    assert load_config(hub_environ()).github_api_url is None
    for bad in ("ftp://x", "https://api.example/path", "https://user@host", "https://API.example"):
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
    provisioned = {
        "AGENT_HUB_GITHUB_APP_PROVISIONED": _record(key),
        "AGENT_HUB_CORE_REPOS_ORG": ORG_A,
        "AGENT_HUB_GITHUB_API_URL": API,
    }
    with pytest.raises(ConfigError, match=message) as raised:
        load_config(hub_environ(None, **provisioned, **overrides))
    assert "a2V5" not in str(raised.value)
