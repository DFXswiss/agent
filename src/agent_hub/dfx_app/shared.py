"""The provider of the running hub process (ADR-1759 sections 2 and 5).

`build` makes it from the hub's configuration: the hub's key of the App from the per-device secrets socket
(`socket_key.fetch`, `AGENT_HUB_DFX_APP_KEY_SOCKET`), the installation of `AGENT_HUB_DFX_APP_INSTALLATION_ID`, the
identity of `dfx_app.json`, the tenant `AGENT_HUB_CORE_REPOS_ORG` and the core repositories (`core_repos.json` with the
aliases of `AGENT_HUB_CORE_REPO_ALIASES`; an alias without a mapping is no repository of the scope). It runs only in the
job `dfx_app.verify`, never in a request or in the hub's start, because it waits for the socket. A key whose public key
is the reader App's (`AGENT_HUB_GITHUB_APP_KEY`) is refused (`key_reused`): no key of the reader is repurposed.

`current` answers the provider the job built (None before, without the settings and while the delivery fails), `refusal`
why the last build failed, and `role` the view of one role, which a component of the hub takes for its own role only;
without a provider `role` refuses with that reason (`not_configured` before any attempt), so every user stays
fail-closed.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.dfx_app import boundary, socket_key
from agent_hub.dfx_app import identity as identity_file
from agent_hub.dfx_app.provider import DfxAppCredentials, DfxAppError, DfxAppProvider, RoleView
from agent_hub.pulls import core_repos

Fetch = Callable[[Path], rsa.RSAPrivateKey]


class _Holder:
    """The provider of the process and the reason of the last failed build, behind a lock."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.provider: DfxAppProvider | None = None
        self.refusal: str | None = None


_HOLDER = _Holder()


def scope(config: Any) -> list[str]:
    """The core repositories as `owner/name` (module docstring)."""
    aliases = config.core_repo_aliases
    found: list[str] = []
    for entry in core_repos.load():
        if entry.repo is not None:
            found.append(entry.repo)
        elif entry.alias is not None and entry.alias in aliases:
            found.append(aliases[entry.alias])
    return found


def _reader_key(config: Any) -> rsa.RSAPrivateKey | None:
    reader = getattr(config, "github_app", None)
    return None if reader is None else reader.key


def build(config: Any, *, fetch: Fetch = socket_key.fetch, **options: Any) -> DfxAppProvider | None:
    """The provider of `config` (module docstring), or None without the App's settings; `DfxAppError` with the
    delivery's code when the socket does not hand over a valid key, `key_reused`, or `environment_refused` before
    any read on a hub that is not the production hub (ADR-1759 section 0)."""
    delivery = config.dfx_app
    if delivery is None or config.core_repos_org is None:
        return None
    if not boundary.production(config.public.origin):
        # real DFX access only on the production hub (ADR-1759 section 0): no socket is read anywhere else
        raise DfxAppError("environment_refused")
    key = fetch(delivery.socket)
    reader = _reader_key(config)
    if reader is not None and reader.public_key().public_numbers() == key.public_key().public_numbers():
        raise DfxAppError("key_reused")
    return DfxAppProvider(
        DfxAppCredentials(delivery.installation_id, key),
        identity_file.load(),
        repos=scope(config),
        tenant=config.core_repos_org,
        origin=config.public.origin,
        **options,
    )


def configure(provider: DfxAppProvider | None, refusal: str | None = None) -> None:
    """Set the provider of the process (the job, and tests); None removes it, with the reason of a failed build."""
    with _HOLDER.lock:
        _HOLDER.provider = provider
        _HOLDER.refusal = None if provider is not None else refusal


def current() -> DfxAppProvider | None:
    with _HOLDER.lock:
        return _HOLDER.provider


def refusal() -> str:
    """Why there is no provider: the code of the last failed build, else `not_configured`."""
    with _HOLDER.lock:
        return _HOLDER.refusal or "not_configured"


def role(name: str) -> RoleView:
    """The view of role `name` of the process's provider; the reason of `refusal` without one."""
    provider = current()
    if provider is None:
        raise DfxAppError(refusal())
    return provider.role(name)
