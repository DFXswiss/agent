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
- `adopt(connection)`: at the hub's start what the previous hub code kept by owner since the last start that did this
  (`hub.subscription_records_adopted`, `hub.subscription_adoption`); each row is looked at once.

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
SERVES_OWNER = (
    "EXISTS (SELECT 1 FROM hub.subscription_use su WHERE su.credential_id = {c}.id AND su.orgs ? {c}.owner_id::text)"
)
"""SQL over a record `{c}` an organization owns: its use (`hub.subscription_use`) names that organization, as the rule
of the releases reads it (`agent_hub.subscriptions.shared.released_in`); one probe of that table's primary key."""
OWN_RECORDS = (
    "SELECT o.credential_id FROM hub.subscription_own_use o JOIN hub.credential c ON c.id = o.credential_id"
    " WHERE o.owner_id = %s AND o.kind = %s AND (c.owner_kind = 'user' OR " + SERVES_OWNER.format(c="c") + ")"
    " ORDER BY o.since, o.credential_id"
)
"""The rule's order, read from the index `subscription_own_use_owner`; of an organization only the records whose use
names it."""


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
    """What the previous hub code wrote by owner since the last adoption, by record; before the first one since the
    migration was applied. The rows written. In the caller's transaction, one start after the other.

    A start after which that code never ran again finds nothing: every row it could copy is older than the mark, so a
    reading or a limit the hub ended or replaced meanwhile does not come back, and none reaches another record after a
    change of the own use (that also `hub.subscription_meant` sees to, for a row written after the mark). A restored
    hub holds no mark and starts from its own migration, which is newer than every restored row."""
    connection.execute(
        "INSERT INTO hub.subscription_adoption (id, at) SELECT 1, applied_at FROM hub.schema_version WHERE version = %s"
        " ON CONFLICT (id) DO NOTHING",
        (MIGRATION,),
    )
    last = connection.execute("SELECT at FROM hub.subscription_adoption WHERE id = 1 FOR UPDATE").fetchone()
    if last is None:
        return 0
    row = connection.execute("SELECT hub.subscription_records_adopted(%s)", (last[0],)).fetchone()
    connection.execute("UPDATE hub.subscription_adoption SET at = GREATEST(at, now()) WHERE id = 1")
    return 0 if row is None else int(row[0])
