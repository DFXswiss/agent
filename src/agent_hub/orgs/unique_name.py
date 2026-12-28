"""The unique name of an organization, which links carry in place of its ID (ADR-2813): `/o/dfx/pulls`.

- `hub.org_current_name` holds the current name, at most one row per organization and none by default;
  `hub.org_unique_name` (append-only) holds every name an organization ever had. A name in it belongs to its
  organization for ever, so an old link never leads to another one: the name is the primary key, and the current name
  refers to its row together with the organization.
- `normalized(text)`: the name as it is stored. Only A to Z are lowered; anything else that is not in the form
  (`FORM`, never `UUID_FORM`, so a name is never read as an ID) is refused, never repaired.
- `put(connection, org, user, text, now=...)`: `PUT /v1/orgs/{org}/unique-name` in the caller's transaction, after the
  caller checked the admin right, from which the existence of the organization follows. It never waits for the row of
  `hub.org`, which an append to the organization's log holds while it may wait for the global audit lock: it neither
  locks nor changes that row, and no table it writes refers to it. The changes of one organization are ordered by its
  own row; two organizations that take the same new name at once meet at the primary key, and one of them is refused.
  Both waits last as long as another change of a name, whose transaction waits for nothing else: the audit row
  `org.unique_name` with the old and the new name is written in the same transaction without waiting for the audit lock
  (`agent_hub.audit.readwait.record`, ADR-1191 V51). The caller sends the frame (`announce`) after the commit.
  Once the organization's row is locked, `put` reads the admin right again, as `credentials.orgkas` does under its lock:
  the transaction is READ COMMITTED (PostgreSQL's default), so this statement sees a removal or demotion that committed
  while the change waited, and the change is refused with nothing kept. A removal that commits after this read is
  ordered after the change: the row stays locked until the change's commit, so no change another admin made after that
  removal is overwritten, and the name taken is one an admin asked for. Holding the removal off instead would need a
  lock of the membership, whose holder may wait for the audit lock.
- `FORMER`: the former names of an organization in the snapshot of a statement, for `GET /v1/me` and the answer here.
  `GET /v1/me` is a person's only read that resolves a name, and only for the caller's own organizations: the web client
  looks a name up there, so an unknown name and the name of a foreign organization look alike.
- `readable(connection, orgs, users)`: the names for links the hub sends to persons, only where the receiver can
  resolve them.
- `named(connection, orgs)`: the current and the former names for the links a device writes, for the organizations it
  reads (`agent_hub.orgs.device_state`).
"""

from __future__ import annotations

import re
import string
from collections.abc import Iterable
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub.audit import readwait
from agent_hub.audit.chain import AuditRow
from agent_hub.audit.recorder import deferred, unchanged
from agent_hub.db import kept
from agent_hub.db.arrays import uuid_array
from agent_hub.db.kept import Read
from agent_hub.errors import HubError
from agent_hub.orgs import rights
from agent_hub.stream.publish import Audience, publish

Connection = psycopg.Connection[Any]
AUDIT = "org.unique_name"
FRAME = "org"
MAX_NAMES = 20
"""How many different names one organization takes over time: names are never given back, so nobody hoards them."""
FORM = re.compile(r"[a-z0-9][a-z0-9-]{0,38}[a-z0-9]")
"""2 to 40 characters (the check of both columns, migration `20261226234000_org_unique_name`)."""
UUID_FORM = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)
"""A to Z only: `str.lower` would turn other characters into the form as well (the Kelvin sign into `k`)."""

CURRENT: LiteralString = " LEFT JOIN hub.org_current_name c ON c.org_id = o.id"
"""The join of the current name `c.unique_name` to the organization `o` of a statement."""
FORMER: LiteralString = (
    "ARRAY(SELECT n.name FROM hub.org_unique_name n WHERE n.org_id = o.id AND n.name IS DISTINCT FROM c.unique_name"
    " ORDER BY n.set_at DESC, n.name)"
)
"""The former names of the organization `o` of a statement with `CURRENT`, the one first used last first."""
_LOCKED: LiteralString = "SELECT unique_name FROM hub.org_current_name WHERE org_id = %s FOR UPDATE"
"""The organization's row, locked for this change: another change of the same organization waits for its commit."""
_FIRST: LiteralString = (
    "INSERT INTO hub.org_current_name (org_id, unique_name, set_by, set_at) VALUES (%s, NULL, %s, %s)"
    " ON CONFLICT (org_id) DO NOTHING"
)
"""The organization's row before its first name. While no row exists `_LOCKED` locks nothing, so two first changes of
one organization meet here: the second one waits for the first one's commit and inserts nothing."""
_OWN: LiteralString = "SELECT name FROM hub.org_unique_name WHERE org_id = %s"
_TAKE: LiteralString = (
    "INSERT INTO hub.org_unique_name (name, org_id, set_by, set_at) VALUES (%s, %s, %s, %s)"
    " ON CONFLICT DO NOTHING RETURNING name"
)
_SET: LiteralString = "UPDATE hub.org_current_name SET unique_name = %s, set_by = %s, set_at = %s WHERE org_id = %s"
_ANSWER: LiteralString = "SELECT c.unique_name, " + FORMER + " FROM (SELECT %s::uuid AS id) o" + CURRENT
_READABLE: LiteralString = (
    "SELECT c.org_id, m.principal_id, c.unique_name FROM hub.org_current_name c"
    " JOIN hub.org_member m ON m.org_id = c.org_id"
    " WHERE c.org_id = ANY(%s::uuid[]) AND c.unique_name IS NOT NULL"
    " AND m.principal_id = ANY(%s::uuid[]) AND m.kind = 'user' AND m.removed_seq IS NULL"
)
_NAMED: LiteralString = (
    "SELECT o.id, c.unique_name, "
    + FORMER
    + " FROM unnest(%s::uuid[]) AS o(id) JOIN hub.org_current_name c ON c.org_id = o.id ORDER BY o.id"
)
"""An organization without a row of `hub.org_current_name` never had a name: the first change creates it."""


def normalized(text: str) -> str:
    """The name of a request in its stored form; `400 params_invalid` for a text out of form."""
    name = text.translate(_LOWER)
    if FORM.fullmatch(name) is None or UUID_FORM.fullmatch(name) is not None:
        raise HubError("params_invalid", detail={"pointers": ["/unique_name"]})
    return name


def answer(connection: Connection, org_id: UUID) -> dict[str, Any]:
    """The body of `PUT /v1/orgs/{org}/unique-name`: the current name and the former ones."""
    row = connection.execute(_ANSWER, (org_id,)).fetchone()
    assert row is not None  # one row for any organization, with or without a name
    return {"org_id": str(org_id), "unique_name": row[0], "former_names": list(row[1])}


def put(connection: Connection, org_id: UUID, user: UUID, text: str | None, *, now: datetime) -> bool:
    """Set the name of the organization, or remove it with None (module docstring); True when it changed. A user who is
    no active admin any more once the organization's row is locked is refused with `403 forbidden`. A name the
    organization had before is its own and is taken again without a new row; `409 conflict` with the reason
    `names_limit` for one name more than `MAX_NAMES`, decided before any name of another organization is looked at, and
    with `name_taken` for a name another organization has or had."""
    name = None if text is None else normalized(text)
    row = connection.execute(_LOCKED, (org_id,)).fetchone()
    if row is None and name is not None:
        # the own row before the name: two first changes to one name are then in order, and none meets its own name
        connection.execute(_FIRST, (org_id, user, now))
        row = connection.execute(_LOCKED, (org_id,)).fetchone()
        assert row is not None
    # after the last wait for this row: a caller who lost the right meanwhile changes nothing (module docstring)
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org_id, write=True)
    before: str | None = None if row is None else row[0]
    if name == before:
        unchanged()
        return False
    if name is not None:
        own = {found for (found,) in connection.execute(_OWN, (org_id,)).fetchall()}
        if name not in own:
            if len(own) >= MAX_NAMES:
                raise HubError("conflict", detail={"reason": "names_limit"})
            if connection.execute(_TAKE, (name, org_id, user, now)).fetchone() is None:
                raise HubError("conflict", detail={"reason": "name_taken"})
    connection.execute(_SET, (name, user, now, org_id))
    waiting = readwait.record(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=AUDIT,
            result="ok",
            org_id=org_id,
            target_kind="org",
            target_id=str(org_id),
            detail={"before": before, "after": name},
        ),
    )
    if waiting is not None:
        deferred()  # the row is committed with the change and waits for its place (`readwait`)
    return True


def announce(org_id: UUID) -> None:
    """The frame of a changed name to the organization's browsers, after the commit: they read `GET /v1/me` again."""
    publish(Audience("org", org_id), FRAME, {"org_id": str(org_id)})


def readable(connection: Connection, orgs: Iterable[UUID], users: Iterable[UUID]) -> dict[tuple[UUID, UUID], str]:
    """The current names by organization and person, for the persons whose `GET /v1/me` names the organization: a link
    to anybody else (a support person, a removed member) carries the ID and leads to "not found", because the web client
    opens pages below `/o/` only for members; support people use the pages below `/support/`."""
    wanted = sorted(set(orgs))
    if not wanted:
        return {}
    rows = connection.execute(_READABLE, (wanted, sorted(set(users)))).fetchall()
    return {(org_id, user_id): name for org_id, user_id, name in rows}


def named_read(orgs: Iterable[UUID]) -> Read:
    """The read of `named`."""
    return Read(_NAMED, (uuid_array(sorted(set(orgs))),))


def named(connection: Connection, orgs: Iterable[UUID]) -> list[dict[str, Any]]:
    """`{org_id, unique_name, former_names}` of those of `orgs` that have or had a name, by ID; the caller names only
    organizations the receiver reads. Without organizations no statement."""
    wanted = list(orgs)
    if not wanted:
        return []
    return [
        {"org_id": str(org_id), "unique_name": name, "former_names": list(former)}
        for org_id, name, former in kept.rows(connection, named_read(wanted))
    ]
