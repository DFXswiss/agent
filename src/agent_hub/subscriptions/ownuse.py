"""The use of a subscription for its owner's own sessions (`hub.subscription_own_use`, ADR-1882).

No subscription is a primary one: every record of either agent program, of a person or of an organization, is an equal
record named by its own ID. A row of `hub.subscription_own_use` says that the record serves its owner's own sessions;
several records of one owner may have it.

- `own_records(connection, owner, kind)`: the records of `kind` with that use, in the order of the rule: the use held
  longest first, then the lowest ID;
- `unnamed(connection, owner, kind)`: the first of them, the one record a form that names an owner and no record means
  (`hub.subscription_unnamed`, the one place of the rule in SQL): the credential routes by owner, a quota item without
  `subscription_id`, an access order of the source `own` without a key, the lists of an older client;
- `serves(connection, record)`: whether the record has the use;
- `give`, `take`: the use begins and ends. A record that has it keeps the time it holds it since;
- `adopt(connection)`: once at the hub's start what the previous hub code kept by owner after the migration was applied
  (`hub.subscription_records_adopted`).

This module imports nothing of the subscriptions area, so `agent_hub.models` reads the use through it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

Connection = psycopg.Connection[Any]
MIGRATION = 20261227182400
"""The version of the migration `20261227182400_subscription_own_use` in `hub.schema_version`."""
UNNAMED = "SELECT hub.subscription_unnamed(%s, %s)"
OWN_RECORDS = (
    "SELECT credential_id FROM hub.subscription_own_use WHERE owner_id = %s AND kind = %s ORDER BY since, credential_id"
)
"""The rule's order, read from the index `subscription_own_use_owner`."""


def unnamed(connection: Connection, owner: UUID | str, kind: str) -> UUID | None:
    """The record a form without an ID means (module docstring); None while the owner has no record with the use."""
    row = connection.execute(UNNAMED, (owner, kind)).fetchone()
    return None if row is None or row[0] is None else UUID(str(row[0]))


def own_records(connection: Connection, owner: UUID | str, kind: str) -> list[UUID]:
    """The owner's records of `kind` that serve the owner's own sessions, in the order of the rule."""
    return [UUID(str(row[0])) for row in connection.execute(OWN_RECORDS, (owner, kind)).fetchall()]


def serves(connection: Connection, record: UUID | str) -> bool:
    """Whether the record serves its owner's own sessions."""
    found = connection.execute("SELECT 1 FROM hub.subscription_own_use WHERE credential_id = %s", (record,)).fetchone()
    return found is not None


def give(connection: Connection, record: UUID | str, now: datetime) -> None:
    """The record serves its owner's own sessions from `now` on; one that does already keeps its time."""
    connection.execute(
        "INSERT INTO hub.subscription_own_use (credential_id, owner_id, kind, since)"
        " SELECT id, owner_id, kind, %s FROM hub.credential WHERE id = %s ON CONFLICT (credential_id) DO NOTHING",
        (now, record),
    )


def take(connection: Connection, record: UUID | str) -> None:
    """The record serves its owner's own sessions no longer; before a move to another owner as well, so that the use
    never outlives the ownership it was given under."""
    connection.execute("DELETE FROM hub.subscription_own_use WHERE credential_id = %s", (record,))


def adopt(connection: Connection) -> int:
    """What the previous hub code wrote by owner since the migration was applied, by record (module docstring); the
    rows written. A repeat changes nothing."""
    row = connection.execute(
        "SELECT hub.subscription_records_adopted(applied_at) FROM hub.schema_version WHERE version = %s", (MIGRATION,)
    ).fetchone()
    return 0 if row is None else int(row[0])
