"""The provider of the running hub process (ADR-1759 section 2).

`build` makes it from the hub's configuration and database: the credentials of `AGENT_HUB_DFX_APP_*`, the identity of
`dfx_app.json`, the organization `AGENT_HUB_CORE_REPOS_ORG` the App acts for and that organization's own binding of the
App (`binding.org_bound`, its company record that holds the App). No repository list enters it: the organization's
installation decides which repositories the App reaches (`provider`, "Scope"). `current` answers the provider the
hub's start or the job `dfx_app.verify` built (None before and without the settings) and `role` the view of one role,
which a component of the hub takes for its own role only; without a provider `role` refuses `not_configured`, so every
user stays fail-closed.
"""

from __future__ import annotations

import threading
from typing import Any

from agent_hub.dfx_app import binding as org_binding
from agent_hub.dfx_app import identity as identity_file
from agent_hub.dfx_app.provider import DfxAppError, DfxAppProvider, RoleView


class _Holder:
    """The provider of the process, behind a lock."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.provider: DfxAppProvider | None = None


_HOLDER = _Holder()


def build(config: Any, pool: Any, **options: Any) -> DfxAppProvider | None:
    """The provider of `config` with the organization binding of `pool`'s database, or None without the App's
    settings; `DfxAppProvider` refuses every hub but the production hub with `environment_refused` before any request
    (the containment of ADR-1759 section 0)."""
    if config.dfx_app is None or config.core_repos_org is None:
        return None
    options.setdefault("binding", org_binding.org_bound(pool))
    return DfxAppProvider(
        config.dfx_app,
        identity_file.load(),
        tenant=config.core_repos_org,
        origin=config.public.origin,
        **options,
    )


def configure(provider: DfxAppProvider | None) -> None:
    """Set the provider of the process (the start or the job at its first pass, and tests); None removes it."""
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
