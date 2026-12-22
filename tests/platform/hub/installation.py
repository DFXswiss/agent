"""A synthetic organization-owned GitHub installation for the hub's tests (ADR-1778): an invented organization, an App
key generated for the run and never stored, and a configuration that names them as `load_config` would."""

from __future__ import annotations

import functools
from types import SimpleNamespace
from typing import Any

from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.features import Switches
from agent_hub.pulls.github_app import AppCredentials

ORG_A = "0193002d-0000-7000-8000-00000000000a"
"""An invented organization that holds an installation."""
ORG_B = "0193002d-0000-7000-8000-00000000000b"
"""An invented organization without an installation on the hub."""


@functools.cache
def key() -> rsa.RSAPrivateKey:
    """The App key of the synthetic installation, generated once per test process."""
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def credentials(app_id: int = 4242, installation_id: int = 77) -> AppCredentials:
    """The installation's credentials (77: the installation of the pull reader's double, `pulls/github_double.py`)."""
    return AppCredentials(app_id=app_id, installation_id=installation_id, key=key())


def config(features: Switches | None = None, *, org: str | None = ORG_A, **fields: Any) -> SimpleNamespace:
    """A hub configuration with the synthetic installation of `org` (none with `org` None)."""
    return SimpleNamespace(
        features=features if features is not None else Switches("local"),
        github_app=None if org is None else credentials(),
        core_repos_org=org,
        github_api_url=fields.pop("github_api_url", "https://github.invalid"),
        **fields,
    )
