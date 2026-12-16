"""The inputs of the build loop from the records of other features (ADR-538 section 4c points 1 and 9).

Each is read here and nowhere else:

- `rules` - the newest version of every build rule as the root signed it (removed ones included: a running build of a
  removed rule ends as it runs), the items of `GET /v1/platform/build-rules` (`agent_hub.central.build_rules`). The hub
  stored only versions whose root signature verified, so the loop reads heads and orders builds only for rules the root
  signed; without a rule it reads no head and orders nothing.
- `items` - stored versions of rules (`hub.build_rule`), for builds that run on a version their rule replaced since,
  all of a device's state in one read; a version the hub does not hold is left out.
- `channel` - the address of a central executor's archive channel as the executor reported it last (outbox item
  `central_channel`, ADR-538 section 4b point 3, `agent_hub.central.channel`); None while it reported none. The hub
  orders no build step and places no build without it (section 4c point 9).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.central import build_rules
from agent_hub.central import channel as channels

Connection = psycopg.Connection[Any]
VERSIONS = (
    "SELECT b.id, b.version, b.label, b.removed, b.rule, b.created_at, b.sig FROM hub.build_rule b"
    " JOIN unnest(%s::uuid[], %s::int[]) AS w(id, version) ON b.id = w.id AND b.version = w.version"
)
"""The stored versions named by `(id, version)`, each a probe of the primary key of `hub.build_rule`."""


def rules(connection: Connection) -> list[dict[str, Any]]:
    """The newest version of every build rule as its signed item (module docstring), by label."""
    listed: list[dict[str, Any]] = build_rules.listing(connection)["rules"]
    return listed


def items(connection: Connection, wanted: Iterable[tuple[str, int]]) -> dict[tuple[str, int], dict[str, Any]]:
    """The signed items of the stored versions `(rule_id, version)` (module docstring), in one read; a
    version the hub does not hold is left out."""
    pairs = sorted(set(wanted))
    if not pairs:
        return {}
    rows = connection.execute(VERSIONS, ([pair[0] for pair in pairs], [pair[1] for pair in pairs])).fetchall()
    return {(str(row[0]), int(row[1])): build_rules.signed_item(row) for row in rows}


def channel(connection: Connection, executor: UUID) -> str | None:
    """The archive channel the executor reported last (module docstring); None while it reported none."""
    return channels.newest(connection, executor)
