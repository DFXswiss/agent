"""The unique name of an organization, which links carry in place of its ID (ADR-2813): `/o/dfx/pulls`.

- `hub.org.unique_name` is the current name, null without one; `hub.org_unique_name` (append-only) holds every name an
  organization ever had. A name in it belongs to its organization for ever, so an old link never leads to another one:
  the name is the primary key, and the current name refers to its row together with the organization.
- `normalized(text)`: the name as it is stored. Only A to Z are lowered; anything else that is not in the form
  (`FORM`, never `UUID_FORM`, so a name is never read as an ID) is refused, never repaired.
- `put(connection, org, user, text, now=...)`: `PUT /v1/orgs/{org}/unique-name` in the caller's transaction, after the
  caller checked the admin right. The row lock of the organization orders the changes of one organization; two
  organizations that take the same new name at once meet at the primary key, and one of them is refused. The audit row
  `org.unique_name` with the old and the new name is written in the same transaction and never waits for the global
  audit lock (`agent_hub.audit.readwait.record`, ADR-1191 V51). The caller sends the frame (`announce`) after the
  commit.
- `FORMER`: the former names of an organization in the snapshot of a statement, for `GET /v1/me` and the answer here.
  `GET /v1/me` is the only read that resolves a name, and only for the caller's own organizations: the web client
  looks a name up there, so an unknown name and the name of a foreign organization look alike.
- `readable(connection, orgs, users)`: the names for links the hub sends to persons, only where the receiver can
  resolve them.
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
from agent_hub.errors import HubError
from agent_hub.stream.publish import Audience, publish

Connection = psycopg.Connection[Any]
AUDIT = "org.unique_name"
FRAME = "org"
MAX_NAMES = 20
"""How many different names one organization takes over time: names are never given back, so nobody hoards them."""
FORM = re.compile(r"[a-z0-9][a-z0-9-]{0,38}[a-z0-9]")
"""2 to 40 characters (the check of both columns, migration `20261226101626_org_unique_name`)."""
UUID_FORM = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)
"""A to Z only: `str.lower` would turn other characters into the form as well (the Kelvin sign into `k`)."""

FORMER: LiteralString = (
    "ARRAY(SELECT n.name FROM hub.org_unique_name n WHERE n.org_id = o.id AND n.name IS DISTINCT FROM o.unique_name"
    " ORDER BY n.set_at DESC, n.name)"
)
"""The former names of the organization `o` of the statement, the one first used last first."""
_LOCKED: LiteralString = "SELECT unique_name FROM hub.org WHERE id = %s FOR NO KEY UPDATE"
_OWN: LiteralString = "SELECT name FROM hub.org_unique_name WHERE org_id = %s"
_TAKE: LiteralString = (
    "INSERT INTO hub.org_unique_name (name, org_id, set_by, set_at) VALUES (%s, %s, %s, %s)"
    " ON CONFLICT DO NOTHING RETURNING name"
)
_SET: LiteralString = "UPDATE hub.org SET unique_name = %s WHERE id = %s"
_ANSWER: LiteralString = "SELECT o.unique_name, " + FORMER + " FROM hub.org o WHERE o.id = %s"
_READABLE: LiteralString = (
    "SELECT o.id, m.principal_id, o.unique_name FROM hub.org o JOIN hub.org_member m ON m.org_id = o.id"
    " WHERE o.id = ANY(%s::uuid[]) AND o.unique_name IS NOT NULL"
    " AND m.principal_id = ANY(%s::uuid[]) AND m.kind = 'user' AND m.removed_seq IS NULL"
)


def normalized(text: str) -> str:
    """The name of a request in its stored form; `400 params_invalid` for a text out of form."""
    name = text.translate(_LOWER)
    if FORM.fullmatch(name) is None or UUID_FORM.fullmatch(name) is not None:
        raise HubError("params_invalid", detail={"pointers": ["/unique_name"]})
    return name


def lock(connection: Connection, org_id: UUID) -> str | None:
    """The current name with the row of the organization locked against another change; `404 not_found` without it."""
    row = connection.execute(_LOCKED, (org_id,)).fetchone()
    if row is None:
        raise HubError("not_found")
    name: str | None = row[0]
    return name


def answer(connection: Connection, org_id: UUID) -> dict[str, Any]:
    """The body of `PUT /v1/orgs/{org}/unique-name`: the current name and the former ones."""
    row = connection.execute(_ANSWER, (org_id,)).fetchone()
    assert row is not None  # the caller holds the lock of the row
    return {"org_id": str(org_id), "unique_name": row[0], "former_names": list(row[1])}


def put(
    connection: Connection, org_id: UUID, user: UUID, text: str | None, *, before: str | None, now: datetime
) -> bool:
    """Set the name of the organization, or remove it with None (module docstring); `before` is the current name the
    caller read with `lock`. True when it changed. A name the organization had before is its own and is taken again
    without a new row; `409 conflict` with the reason `names_limit` for one name more than `MAX_NAMES`, decided before
    any name of another organization is looked at, and with `name_taken` for a name another organization has or had."""
    name = None if text is None else normalized(text)
    if name == before:
        unchanged()
        return False
    if name is not None:
        own = {row[0] for row in connection.execute(_OWN, (org_id,))}
        if name not in own:
            if len(own) >= MAX_NAMES:
                raise HubError("conflict", detail={"reason": "names_limit"})
            if connection.execute(_TAKE, (name, org_id, user, now)).fetchone() is None:
                raise HubError("conflict", detail={"reason": "name_taken"})
    connection.execute(_SET, (name, org_id))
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
    to anybody else (a support person, a removed member) carries the ID, because their client cannot resolve a name."""
    wanted = sorted(set(orgs))
    if not wanted:
        return {}
    rows = connection.execute(_READABLE, (wanted, sorted(set(users)))).fetchall()
    return {(org_id, user_id): name for org_id, user_id, name in rows}
