"""A device enrolled to a DEV or STG hub never reaches a real DFX repository (ADR-1778, the owner rule of 2026-12-19).

The runner's twin of `agent_hub.containment`, which the runner cannot import: whatever a device does on its hub's
order - a `github.*` operation, a bundle's Git fetch, a central build's head read and tarball, an external rule's
`git fetch`, the CI controller's reads, statuses and check runs, the approval and release gates - reaches the real
GitHub only while the hub it is enrolled to is `prd`.

- `enroll(hub_url)`: the process takes the environment of its hub once its configuration is loaded
  (`agent_runner.cli.CommandContext.config`), by the rule of ADR-758 section 1 (`approval_policy.environment_of`:
  `dev-<service>.<zone>` is `dev`, `stg-<service>.<zone>` is `stg`, any other DNS name is `prd`, a host that is no DNS
  name with a zone none).
- `real_github_allowed()`: for a process enrolled to a hub, True only while that hub is `prd`; a hub without a URL or
  one outside the three environments is refused (fail closed). Every runner command that loads the device's
  configuration enrols (`CommandContext.config`), the daemon included, so everything done on a hub's order is judged.
  A process that took no hub at all acts on no hub's order and is not judged here: a tool or test without the device's
  configuration, and the CI controller `agent-ci`, which has its own configuration and no hub (ADR-1778 names it and
  its operator step).
- `check(url)`: refuses a request to a real GitHub host (`REAL_HOSTS` and every name below `github.com` and
  `githubusercontent.com`) with `RealGitHubRefused` outside `prd`; a fixture's own host (a double) passes. Every GitHub
  client of the runner calls it for every request it sends (`agent_runner.github.client.GitHubClient`, an httpx request
  hook, so redirects, downloads and Git's smart HTTP fetch too), and the external build's Git runner before `git fetch`.

The check compares constants in memory: no request and no file read.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from agent_runner.github.approval_policy import environment_of

PRD = "prd"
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
_REAL_SUFFIXES = (".github.com", ".githubusercontent.com")
UNENROLLED = "unenrolled"
"""The state of a process that took no hub (module docstring): it acts on no hub's order."""
_ENROLLED: list[str | None] = [UNENROLLED]
"""The environment of the hub this process is enrolled to (None: a hub outside the three, refused); `UNENROLLED` before
`enroll`."""


class RealGitHubRefused(Exception):
    """A request to the real GitHub from a device whose hub is not `prd` (module docstring); no URL in its text."""

    code = REFUSED

    def __init__(self, environment: str | None) -> None:
        named = environment or "unknown"
        super().__init__(f"{REFUSED}: a device of the {named} hub never reaches GitHub (ADR-1778)")
        self.environment = environment


def enroll(hub_url: str | None) -> str | None:
    """Take the environment of the hub of `hub_url` for this process (module docstring); the environment."""
    _ENROLLED[0] = environment_of(hub_url)
    return _ENROLLED[0]


def environment() -> str | None:
    """The environment of the hub this process is enrolled to: `UNENROLLED` before `enroll`, None for a hub outside
    the three."""
    return _ENROLLED[0]


def real_github_allowed() -> bool:
    """Whether a request may reach the real GitHub: a process enrolled to a hub only while that hub is `prd` - a hub
    without URL or outside the three is refused (fail closed); a process that took no hub acts on no hub's order
    (module docstring)."""
    return _ENROLLED[0] in (PRD, UNENROLLED)


def real_host(url: str) -> bool:
    """Whether `url` names a host of the real GitHub."""
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    return host in REAL_HOSTS or host.endswith(_REAL_SUFFIXES)


def check(url: str) -> None:
    """Refuse a request to the real GitHub outside `prd` (`RealGitHubRefused`); any other request passes."""
    if real_host(url) and not real_github_allowed():
        raise RealGitHubRefused(_ENROLLED[0])
