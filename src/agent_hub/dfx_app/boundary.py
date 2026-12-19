"""The containment of real credentials outside the production hub (ADR-1759 section 0, the owner's rules of
2026-12-19 and their corrections).

This is no authorization decision. Which organization the App acts for and with which installation is decided by the
organization (its company record that holds the App and names its chosen installation, `binding`), and which
repositories it reaches by that installation's selection on GitHub, checked in the trusted hub for every token
(`provider`, ADR-1759 section 1). This module only keeps a fail-closed protection in
place until the isolation of DEV and STG is verified: DEV and STG never receive real DFX access or real credentials,
they are isolated through their own organization configuration, their own identities and authorized test fixtures, and
a configuration mistake must not reach a real repository meanwhile. It never stops a hub or a feature: a DEV, STG or
local hub starts with every feature as before and only leaves the settings of real credentials unread, so its GitHub
paths stay fail-closed or work on isolated synthetic fixtures. Lifting or narrowing it is a reviewed change of its own
once the isolation is verified, coordinated with the feature switches.

- `production(origin)`: the hub counts as the production hub only when its public origin is exactly
  `PRODUCTION_ORIGIN` and the environment the hub derives from it (`features.environment_of`) is `prd`. Both must hold:
  `environment_of` names every host it does not know `prd`, so an unknown or mistyped host never counts here.
- `ignored(environ, origin)`: the names of the settings of real credentials (`REAL_ACCESS`: the one App's settings, its
  secrets socket and the reader App's `AGENT_HUB_GITHUB_APP_*`) set on another hub. The hub's start
  (`agent_hub.config.load_config`) never reads or parses them there - so no key or socket is read and there is no
  fallback to the reader App - and names them once (`start_line`), never a value.
- The socket is not read outside the production hub (`shared.build`, `environment_refused`), and the provider refuses
  to exist there as well (`provider.DfxAppProvider`), second guards for a build without the start's check.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from agent_hub import features
from agent_hub.config import (
    DFX_APP_INSTALLATION_ID,
    DFX_APP_KEY,
    DFX_APP_KEY_SOCKET,
    GITHUB_APP_ID,
    GITHUB_APP_INSTALLATION_ID,
    GITHUB_APP_KEY,
)

PRODUCTION_ORIGIN = "https://agent.dfx.swiss"
"""The public origin of the production hub, the only hub that reads real credentials while the containment holds."""
REAL_ACCESS = (
    DFX_APP_INSTALLATION_ID,
    DFX_APP_KEY,
    DFX_APP_KEY_SOCKET,
    GITHUB_APP_ID,
    GITHUB_APP_INSTALLATION_ID,
    GITHUB_APP_KEY,
)
"""The settings of real credentials: left unread outside the production hub."""


def production(origin: str) -> bool:
    """Whether the hub with public origin `origin` is the production hub (module docstring)."""
    return origin == PRODUCTION_ORIGIN and features.environment_of(origin) == "prd"


def ignored(environ: Mapping[str, str], origin: str) -> tuple[str, ...]:
    """The names of the settings of real credentials set on a hub that is not the production hub; empty on the
    production hub, where they are read as usual (module docstring). Their values are never looked at."""
    if production(origin):
        return ()
    return tuple(name for name in REAL_ACCESS if environ.get(name))


def start_line(origin: str, names: Iterable[str]) -> str | None:
    """The one line of the hub's start on a hub that is not the production hub (`agent_hub.cli`): that real
    credentials are contained and the names of the settings left unread, never a value; None on the production hub."""
    if production(origin):
        return None
    listed = ",".join(sorted(names)) or "none"
    return f"agent-hub: dfx_app.disabled reason=not_production ignored={listed}"
