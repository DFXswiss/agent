"""A device acts on GitHub only for the hub it is enrolled to (ADR-1778, the owner's decisions of 2026-12-19).

The runner decides no access of its own: it acts only on the repositories and with the credentials its hub hands it
under the organization's scope (a `github.*` operation with the record of the task's workgroup, a central build with
the token the hub's order names). What the runner guards is its own configuration: a device whose identity is enrolled
to a hub of one environment while its configuration names a hub of another (`AGENT_HUB_URL` of a production-looking
host on a device enrolled to a DEV hub, or the reverse) is misconfigured, and every GitHub request it would send is
refused before it is sent, whatever the host.

- `bind(enrolled, configured)`: the process takes the environments of both hubs once its configuration is loaded
  (`agent_runner.cli.CommandContext.config`), by the rule of ADR-758 section 1 (`approval_policy.environment_of`).
- `check()`: raises `HubMismatch` while the two differ; a process that loaded no identity (enrolment itself, a tool or
  a test without the device's configuration) is not judged here.

No host, tenant or repository is named here: the decision is the hub's and the organization's.
"""

from __future__ import annotations

from agent_runner.github.approval_policy import environment_of

REFUSED = "hub_mismatch"
"""The code of every refusal of this guard."""
_BOUND: list[tuple[str | None, str | None] | None] = [None]
"""The environments of the enrolled and the configured hub (`bind`); None before."""


class HubMismatch(Exception):
    """A GitHub request of a device whose identity and configuration name hubs of different environments; its text
    names both environments, never a URL."""

    code = REFUSED

    def __init__(self, enrolled: str | None, configured: str | None) -> None:
        super().__init__(
            f"{REFUSED}: the device is enrolled to a {enrolled or 'unknown'} hub but configured for a"
            f" {configured or 'unknown'} hub; it sends nothing to GitHub until that is corrected (ADR-1778)"
        )


def bind(enrolled: str | None, configured: str | None) -> bool:
    """Take the environments of the enrolled and the configured hub's URLs; whether they agree."""
    pair = (environment_of(enrolled), environment_of(configured))
    _BOUND[0] = pair
    return pair[0] == pair[1]


def unbind() -> None:
    """Forget the binding (tests)."""
    _BOUND[0] = None


def check() -> None:
    """Refuse every GitHub request while the device's two hubs disagree (module docstring)."""
    pair = _BOUND[0]
    if pair is not None and pair[0] != pair[1]:
        raise HubMismatch(*pair)
