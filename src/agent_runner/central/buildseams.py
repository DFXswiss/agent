"""The inputs of the executor's image builds that other pull requests build (ADR-538 section 4c points 1 and 9).

Each is read here and nowhere else, so the steps are complete and tested while they are missing, and wiring one is a
change of this module only:

- `verify` - the check of a rule's item against the platform root (04-crypto.md section 4.15i,
  `agent_runner.crypto.centralsecrets.buildrule.verify` of pull request #1397). Until it is merged every item is
  refused, so no rule is carried out.
- `record` - the newest opened body of a central record of the kinds `registry_token` and `github_app` sealed to this
  executor (`agent_runner.relay.secrets.CentralSecrets`, kinds of #1397); until then none exists.
- `channel_ready` - the archive channel of this executor is set up (ADR-538 section 4b point 3, pull request #1384);
  until then the executor announces no `central.builds` (`agent_runner.central.buildrun.configured`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class Missing(Exception):
    """An input that is not built yet."""


def verify(item: Mapping[str, Any]) -> Mapping[str, Any]:
    """The verified rule (module docstring); refused before #1397."""
    del item
    raise Missing("build_rules")


def record(context: Any, kind: str, name: str) -> Mapping[str, Any]:
    """The opened body of a record (module docstring); none before #1397."""
    del context, kind, name
    raise Missing("records")


def channel_ready(context: Any) -> bool:
    """The archive channel is set up (module docstring); never before #1384."""
    del context
    return False
