"""The provider of the running hub process (ADR-1759 section 2).

`build` makes it from the hub's configuration: the credentials of `AGENT_HUB_DFX_APP_*`, the identity of
`dfx_app.json`, the tenant `AGENT_HUB_CORE_REPOS_ORG` and the core repositories (`core_repos.json` with the aliases of
`AGENT_HUB_CORE_REPO_ALIASES`; an alias without a mapping is no repository of the scope). `current` answers the
provider the job `dfx_app.verify` built (None before and without the settings) and `role` the view of one role, which
a component of the hub takes for its own role only; without a provider `role` refuses `not_configured`, so every user
stays fail-closed.
"""

from __future__ import annotations

import threading
from typing import Any

from agent_hub.dfx_app import identity as identity_file
from agent_hub.dfx_app.provider import DfxAppError, DfxAppProvider, RoleView
from agent_hub.pulls import core_repos


class _Holder:
    """The provider of the process, behind a lock."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.provider: DfxAppProvider | None = None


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


def build(config: Any, **options: Any) -> DfxAppProvider | None:
    """The provider of `config`, or None without the App's settings; only on the production hub (ADR-1759 section 0:
    `DfxAppProvider` refuses every other origin with `environment_refused` before any request)."""
    if config.dfx_app is None or config.core_repos_org is None:
        return None
    return DfxAppProvider(
        config.dfx_app,
        identity_file.load(),
        repos=scope(config),
        tenant=config.core_repos_org,
        origin=config.public.origin,
        **options,
    )


def configure(provider: DfxAppProvider | None) -> None:
    """Set the provider of the process (the job at its first pass, and tests); None removes it."""
    with _HOLDER.lock:
        _HOLDER.provider = provider


def current() -> DfxAppProvider | None:
    with _HOLDER.lock:
        return _HOLDER.provider


def role(name: str) -> RoleView:
    """The view of role `name` of the process's provider; `not_configured` without one."""
    provider = current()
    if provider is None:
        raise DfxAppError("not_configured")
    return provider.role(name)
