"""The one GitHub App of DFX Agent on the hub (ADR-1759): the App "DFX Agent", ID 6080269, slug `dfx-agent`.

- `identity`: the versioned identity and the least-privilege operations (`dfx_app.json`).
- `provider`: the shared credential provider, the only holder and user of the hub's key of that App.
- `shared`: the provider of the running hub process and the role views it hands out.
- `jobs`: `dfx_app.verify`, the background verification of the identity binding.
- `credentials`: the settings `AGENT_HUB_DFX_APP_INSTALLATION_ID` and `AGENT_HUB_DFX_APP_KEY`, both or neither; read at
  the hub's start (`agent_hub.config`). The key must be a key of its own: the start refuses a key whose public key
  equals the reader App's (`AGENT_HUB_GITHUB_APP_KEY`), so no key of the reader is repurposed (ADR-1759 section 5).
  Without both the provider does not exist and every user of it stays fail-closed (`not_configured`).
  With both, the core pull reader reads through the provider (`reader_app`), so the reader App's settings
  (`AGENT_HUB_GITHUB_APP_*`) must be gone: the start refuses both at once (no parallel credentials, ADR-1759 section 7).
- `reader_app`: the core pull reader's client over the provider's role `reader`.
"""

from __future__ import annotations

import base64
from collections.abc import Mapping

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.config import (
    CORE_REPOS_ORG,
    DFX_APP_INSTALLATION_ID,
    DFX_APP_KEY,
    GITHUB_APP_ID,
    GITHUB_APP_INSTALLATION_ID,
    GITHUB_APP_KEY,
    ConfigError,
)
from agent_hub.dfx_app.provider import DfxAppCredentials

MIN_KEY_BITS = 2048


def _value(environ: Mapping[str, str], name: str) -> str | None:
    value = environ.get(name)
    return None if value is None or value == "" else value


def _key(name: str, value: str) -> rsa.RSAPrivateKey:
    rule = f"{name} must be the base64 of an RSA private key in PEM, unencrypted, {MIN_KEY_BITS} bits or more"
    try:
        key = serialization.load_pem_private_key(base64.b64decode("".join(value.split()), validate=True), None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise ConfigError(rule) from None
    if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < MIN_KEY_BITS:
        raise ConfigError(rule)
    return key


def _same_key(first: rsa.RSAPrivateKey, second_b64: str | None) -> bool:
    if second_b64 is None:
        return False
    try:
        second = serialization.load_pem_private_key(base64.b64decode("".join(second_b64.split()), validate=True), None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        return False  # the reader's own check names its form
    return isinstance(second, rsa.RSAPrivateKey) and second.public_key().public_numbers() == (
        first.public_key().public_numbers()
    )


def credentials(environ: Mapping[str, str]) -> DfxAppCredentials | None:
    """The hub's credentials of the App from the environment (module docstring); None without both settings. Every
    message names the setting and the rule, never a value."""
    installation, key = _value(environ, DFX_APP_INSTALLATION_ID), _value(environ, DFX_APP_KEY)
    if installation is None and key is None:
        return None
    if installation is None or key is None:
        raise ConfigError(f"{DFX_APP_INSTALLATION_ID} and {DFX_APP_KEY} must be set together")
    if not installation.isdigit() or installation.startswith("0") or len(installation) > 20:
        raise ConfigError(f"{DFX_APP_INSTALLATION_ID} must be a positive decimal number of at most 20 digits")
    if _value(environ, CORE_REPOS_ORG) is None:
        raise ConfigError(f"{DFX_APP_KEY} needs {CORE_REPOS_ORG}, the DFX organization the App acts for")
    parsed = _key(DFX_APP_KEY, key)
    if _same_key(parsed, _value(environ, GITHUB_APP_KEY)):
        raise ConfigError(f"{DFX_APP_KEY} must be a key of its own, never the key of {GITHUB_APP_KEY}")
    if any(_value(environ, name) is not None for name in (GITHUB_APP_ID, GITHUB_APP_INSTALLATION_ID, GITHUB_APP_KEY)):
        raise ConfigError(
            f"{GITHUB_APP_ID}, {GITHUB_APP_INSTALLATION_ID} and {GITHUB_APP_KEY} must be unset with {DFX_APP_KEY}:"
            " the pull reader reads with the one App (no parallel credentials)"
        )
    return DfxAppCredentials(installation_id=int(installation), key=parsed)
