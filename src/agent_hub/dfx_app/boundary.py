"""Real DFX access only on the production hub (ADR-1759 section 0, the owner's rule of 2026-12-19).

DEV and STG are development environments: they have no real access to DFX repositories at all - no read, sync, clone,
build, status, CI, approval or write - and neither has a local hub. The real App "DFX Agent" (6080269) and every other
real DFX credential belong to the production hub alone; non-production hubs work with isolated synthetic fixtures only.

- `production(origin)`: the hub is the production hub only when its public origin is exactly `production_origin` of
  `dfx_app.json` (`https://agent.dfx.swiss`) and the environment the hub derives from it (`features.environment_of`)
  is `prd`. Both must hold: `environment_of` names every host it does not know `prd`, so an unknown or mistyped host
  never counts as production here.
- `require(environ, origin)`: the hub's start (`agent_hub.config.load_config`) refuses every setting of real DFX access
  (`REAL_ACCESS`: the one App's settings, its secrets socket and the reader App's `AGENT_HUB_GITHUB_APP_*`) on any
  other hub, before any of them is parsed, so no key or socket is read there and there is no fallback to the reader
  App outside production. The message names the setting and the rule, never a value.
- The provider refuses to exist outside production as well (`provider.DfxAppProvider`, `environment_refused`), a second
  guard for a provider built without the start's check.
"""

from __future__ import annotations

from collections.abc import Mapping

from agent_hub import features
from agent_hub.config import (
    DFX_APP_INSTALLATION_ID,
    DFX_APP_KEY,
    DFX_APP_KEY_SOCKET,
    GITHUB_APP_ID,
    GITHUB_APP_INSTALLATION_ID,
    GITHUB_APP_KEY,
    ConfigError,
)
from agent_hub.dfx_app import identity as identity_file

REAL_ACCESS = (
    DFX_APP_INSTALLATION_ID,
    DFX_APP_KEY,
    DFX_APP_KEY_SOCKET,
    GITHUB_APP_ID,
    GITHUB_APP_INSTALLATION_ID,
    GITHUB_APP_KEY,
)
"""The settings that would give a hub real access to DFX repositories."""


def production(origin: str, found: identity_file.Identity | None = None) -> bool:
    """Whether the hub with public origin `origin` is the production hub (module docstring)."""
    pinned = (found or identity_file.load()).production_origin
    return bool(pinned) and origin == pinned and features.environment_of(origin) == "prd"


def require(environ: Mapping[str, str], origin: str) -> None:
    """Refuse the hub's start when a setting of real DFX access is set on a hub that is not the production hub."""
    named = [name for name in REAL_ACCESS if environ.get(name)]
    if named and not production(origin):
        pinned = identity_file.load().production_origin
        raise ConfigError(
            f"{named[0]} must not be set: only the production hub {pinned} holds real DFX access;"
            " DEV, STG and local hubs use synthetic fixtures only"
        )
