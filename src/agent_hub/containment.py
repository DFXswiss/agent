"""DEV and STG never reach a real DFX repository (ADR-1778, the owner rule of 2026-12-19).

DEV and STG are development environments: they read, write, fetch and build nothing of a real DFX repository, and the
real `dfx-agent` App (6080269) and every real DFX credential belong to PRD only. Non-production hubs work with isolated
synthetic fixtures; nothing is shared across environments.

This module is the one guard every GitHub path of the hub passes:

- `real_github_allowed(environment)`: True only for `prd`. The environment is the one the hub's feature switches use
  (`agent_hub.features.environment_of` of the public URL, `HubConfig.features.environment`), so a hub has exactly one
  environment for both; `local` (development and the test suites) is not `prd`, so a test reaches GitHub only through a
  fake transport on a host that is no real GitHub host.
- `allowed(context)`: the same for a job's or a request's context (`context.config.features.environment`); a context
  without an environment is refused (fail closed).
- `real_host(url)`: whether a URL names a host of the real GitHub (`REAL_HOSTS`, every name below `github.com` and
  `githubusercontent.com`).
- `check(environment, url)`: the defence in depth of the hub's own HTTP clients (`agent_hub.pulls.github_app.GitHubApp`,
  `agent_hub.merging.github_writer.AppWriter`): outside `prd` a request to a real GitHub host is refused before it is
  built, with `RealGitHubRefused` (code `REFUSED`).
- `start_line(environment, ignored)`: the one line the hub's start writes outside `prd` (`agent_hub.cli`): the
  environment, that GitHub access is disabled and the names of the GitHub credential variables it ignored - never a
  value.

Every check is a comparison of constants already in memory: no statement, no request and no cost on the request path
(ADR-1191).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit

PRD = "prd"
"""The only environment that may reach the real GitHub (ADR-758 section 1: a DNS host without `dev-` or `stg-`)."""
REFUSED = "real_github_refused"
"""The code of every refusal of this guard."""
REAL_HOSTS = frozenset(
    {
        "github.com",
        "api.github.com",
        "codeload.github.com",
        "uploads.github.com",
        "objects.githubusercontent.com",
        "raw.githubusercontent.com",
    }
)
"""The hosts of the real GitHub the hub or a device could reach; `real_host` also takes every name below them."""
_REAL_SUFFIXES = (".github.com", ".githubusercontent.com")


class RealGitHubRefused(Exception):
    """A call to the real GitHub outside `prd` (module docstring); its text names the environment, never a URL."""

    code = REFUSED

    def __init__(self, environment: str | None) -> None:
        super().__init__(f"{REFUSED}: the {environment or 'unknown'} environment never reaches GitHub (ADR-1778)")
        self.environment = environment


def real_github_allowed(environment: str | None) -> bool:
    """Whether a hub of `environment` may reach the real GitHub: only `prd` (module docstring)."""
    return environment == PRD


def environment_of(context: Any) -> str | None:
    """The environment of a context's hub (`context.config.features.environment`), None when it names none."""
    features = getattr(getattr(context, "config", None), "features", None)
    found = getattr(features, "environment", None)
    return found if isinstance(found, str) else None


def allowed(context: Any) -> bool:
    """`real_github_allowed` of a context's hub; a context without an environment is refused (fail closed)."""
    return real_github_allowed(environment_of(context))


def real_host(url: str) -> bool:
    """Whether `url` names a host of the real GitHub (`REAL_HOSTS` and every name below them)."""
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    return host in REAL_HOSTS or host.endswith(_REAL_SUFFIXES)


def check(environment: str | None, url: str) -> None:
    """Refuse a request to the real GitHub outside `prd` (`RealGitHubRefused`); any other request passes."""
    if real_host(url) and not real_github_allowed(environment):
        raise RealGitHubRefused(environment)


def start_line(environment: str, ignored: Iterable[str]) -> str | None:
    """The start's line outside `prd` (module docstring), None in `prd`; `ignored` are variable names, never values."""
    if real_github_allowed(environment):
        return None
    names = ",".join(sorted(ignored)) or "none"
    return f"agent-hub: github.disabled environment={environment} reason=adr_1778 ignored={names}"
