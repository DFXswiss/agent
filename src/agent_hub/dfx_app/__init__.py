"""The one GitHub App of DFX Agent on the hub (ADR-1759): the App "DFX Agent", ID 6080269, slug `dfx-agent`.

- `identity`: the versioned identity and the least-privilege operations (`dfx_app.json`).
- `provider`: the shared credential provider, the only holder and user of the hub's key of that App.
- `pending`: the hub's record of a refresh of the measuring pull request that is still open, which the provider asks
  before it finishes one.
- `socket_key`: the hub's key from the per-device secrets socket, in memory only.
- `shared`: the provider of the running hub process and the role views it hands out.
- `tokens`: `context.github_tokens`, the merge writer's tokens.
- `jobs`: `dfx_app.verify`, the background delivery of the key and verification of the identity binding.
- `credentials`: the settings `AGENT_HUB_DFX_APP_INSTALLATION_ID` and `AGENT_HUB_DFX_APP_KEY_SOCKET`, both or neither,
  only with `AGENT_HUB_CORE_REPOS_ORG`; read at the hub's start (`agent_hub.config`). Neither is a secret: the key
  itself never comes from the environment or a file, only from the socket (`socket_key`), and the start refuses
  `AGENT_HUB_DFX_APP_KEY` in the environment, so no plaintext copy and no fallback exist (ADR-1759 section 5). Without
  both settings the provider does not exist and every user of it stays fail-closed (`not_configured`). With them, the
  core pull reader reads through the provider (`reader_app`), so the reader App's settings (`AGENT_HUB_GITHUB_APP_*`)
  must be gone: the start refuses both at once (no parallel credentials, ADR-1759 section 7).
- `reader_app`: the core pull reader's client over the provider's role `reader`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from agent_hub.config import (
    CORE_REPOS_ORG,
    DFX_APP_INSTALLATION_ID,
    DFX_APP_KEY,
    DFX_APP_KEY_SOCKET,
    GITHUB_APP_ID,
    GITHUB_APP_INSTALLATION_ID,
    GITHUB_APP_KEY,
    ConfigError,
)


@dataclass(frozen=True)
class DfxAppDelivery:
    """Where the hub's key of the App comes from: the installation's ID and the path of the secrets socket. It holds
    no secret."""

    installation_id: int
    socket: Path


def _value(environ: Mapping[str, str], name: str) -> str | None:
    value = environ.get(name)
    return None if value is None or value == "" else value


def credentials(environ: Mapping[str, str]) -> DfxAppDelivery | None:
    """The delivery of the hub's key of the App from the environment (module docstring); None without both settings.
    Every message names the setting and the rule, never a value."""
    if DFX_APP_KEY in environ:
        raise ConfigError(
            f"{DFX_APP_KEY} must not be set: the key comes only from the secrets socket {DFX_APP_KEY_SOCKET}"
        )
    installation, path = _value(environ, DFX_APP_INSTALLATION_ID), _value(environ, DFX_APP_KEY_SOCKET)
    if installation is None and path is None:
        return None
    if installation is None or path is None:
        raise ConfigError(f"{DFX_APP_INSTALLATION_ID} and {DFX_APP_KEY_SOCKET} must be set together")
    if not installation.isdigit() or installation.startswith("0") or len(installation) > 20:
        raise ConfigError(f"{DFX_APP_INSTALLATION_ID} must be a positive decimal number of at most 20 digits")
    socket_path = Path(path)
    if not socket_path.is_absolute() or ".." in socket_path.parts:
        raise ConfigError(f"{DFX_APP_KEY_SOCKET} must be the absolute path of the secrets socket")
    if _value(environ, CORE_REPOS_ORG) is None:
        raise ConfigError(f"{DFX_APP_KEY_SOCKET} needs {CORE_REPOS_ORG}, the organization the App acts for")
    if any(_value(environ, name) is not None for name in (GITHUB_APP_ID, GITHUB_APP_INSTALLATION_ID, GITHUB_APP_KEY)):
        raise ConfigError(
            f"{GITHUB_APP_ID}, {GITHUB_APP_INSTALLATION_ID} and {GITHUB_APP_KEY} must be unset with"
            f" {DFX_APP_KEY_SOCKET}: the pull reader reads with the one App (no parallel credentials)"
        )
    return DfxAppDelivery(installation_id=int(installation), socket=socket_path)
