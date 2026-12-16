"""The two inputs of the build loop that other pull requests build (ADR-538 section 4c points 1 and 9).

Each is read here and nowhere else, so the loop is complete and tested while they are missing, and wiring one is a
change of this module only:

- `rules` - the newest version of every build rule as the root signed it (removed ones included: a running build of a
  removed rule ends as it runs), the items of `GET /v1/platform/build-rules` (`agent_hub.central.build_rules.listing`,
  pull request #1397). Until a later pull request wires this module to that listing there is no rule, so the hub reads
  no head and orders nothing.
- `item` - one version of a rule, for a build that runs on a version the rule replaced since (#1397 as well).
- `channel` - the address of a central executor's archive channel as the executor reported it (outbox item
  `central_channel`, ADR-538 section 4b point 3, pull request #1384); None while it reported none. The hub orders no
  build step and places no build without it (section 4c point 9): until #1384 is merged every executor answers None.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

Connection = psycopg.Connection[Any]


def rules(connection: Connection) -> list[dict[str, Any]]:
    """The newest version of every build rule (module docstring); none until the wiring pull request."""
    del connection
    return []


def item(connection: Connection, rule_id: str, version: int) -> dict[str, Any] | None:
    """The signed item of one version of a rule (`hub.build_rule`, #1397), for a build that runs on a version the rule
    replaced since; None until the wiring pull request."""
    del connection, rule_id, version
    return None


def channel(connection: Connection, executor: UUID) -> str | None:
    """The archive channel the executor reported (module docstring); None before #1384."""
    del connection, executor
    return None
