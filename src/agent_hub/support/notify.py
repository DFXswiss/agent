"""Notifications of the support release (ADR-096 section 5, ADR-020): content-free rows like every notification.

- `support.release` (`release_notices`, in the append transaction): for every `support_grant`/`support_revoke` of a
  batch to the org's admins and to the releasing user (`ref` = `grant:<access>` or `revoke`, `wg_id` = the
  workgroup); for a grant also to every active support person (they see the new release in their area);
- `support.access` (`first_access`): the first access of a support person under a release, to the org's admins and
  to the user that released it (`ref` = the person);
- `support.people` (`people_notices`, in the platform-log append transaction): a person joined or left support, to
  the admins of every org with an active release, because the set of readers of its released workgroups changed
  (`ref` = `joined:<user>` / `left:<user>`).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.notifications.rules import COLUMNS, Notification, new_id, row

Connection = psycopg.Connection[Any]
RELEASE, ACCESS, PEOPLE = "support.release", "support.access", "support.people"
RELEASE_TYPES = frozenset({"support_grant", "support_revoke"})


def _admins(connection: Connection, org: UUID) -> list[UUID]:
    rows = connection.execute(
        "SELECT principal_id FROM hub.org_member WHERE org_id = %s AND role = 'admin' AND removed_seq IS NULL"
        " ORDER BY principal_id",
        (org,),
    ).fetchall()
    return [UUID(str(found[0])) for found in rows]


def _write(
    connection: Connection, recipients: Iterable[UUID], kind: str, at: datetime, *, org: UUID, wg: UUID | None, ref: str
) -> list[Notification]:
    written: list[Notification] = []
    for recipient in sorted(set(recipients), key=str):
        found = connection.execute(
            "INSERT INTO hub.notification (id, recipient_id, kind, org_id, wg_id, task_id, ref, created_at)"
            f" VALUES (%s, %s, %s, %s, %s, NULL, %s, %s) RETURNING {COLUMNS}",
            (new_id(at), recipient, kind, org, wg, ref, at),
        ).fetchone()
        written.append(row(tuple(found or ())))
    return written


def release_notices(
    connection: Connection, org: UUID, bodies: Iterable[Mapping[str, object]], user: UUID, at: datetime
) -> list[Notification]:
    """`support.release` for the release entries of a batch appended by (the user of) `user`."""
    written: list[Notification] = []
    for body in bodies:
        if body["type"] not in RELEASE_TYPES:
            continue
        wg = UUID(str(body["wg"]))
        grant = body["type"] == "support_grant"
        ref = f"grant:{body['access']}" if grant else "revoke"
        written += _write(connection, [*_admins(connection, org), user], RELEASE, at, org=org, wg=wg, ref=ref)
        if grant:
            people = connection.execute("SELECT user_id FROM hub.support_person WHERE active").fetchall()
            written += _write(connection, [UUID(str(p[0])) for p in people], RELEASE, at, org=org, wg=wg, ref=ref)
    return written


_ID = (
    "encode(set_bit(set_bit(overlay(uuid_send(gen_random_uuid()) PLACING substring(int8send(%(ms)s::bigint) FROM 3)"
    " FROM 1 FOR 6), 52, 1), 53, 1), 'hex')::uuid"
)
"""A UUIDv7 with the milliseconds `%(ms)s`, as `new_id` makes one: the time in the first 48 bits of a random UUID and
its version 4 raised to 7."""
_ACCESS = (
    "WITH w AS MATERIALIZED (SELECT id, org_id FROM hub.wg WHERE id = ANY(%(wgs)s::uuid[])),"
    " admins AS MATERIALIZED (SELECT org_id, principal_id FROM hub.org_member WHERE role = 'admin'"
    " AND removed_seq IS NULL AND org_id IN (SELECT org_id FROM w)),"
    " told AS MATERIALIZED (SELECT w.id, w.org_id, a.principal_id FROM w JOIN admins a ON a.org_id = w.org_id"
    " UNION SELECT w.id, w.org_id, m.principal_id FROM w JOIN hub.support_release r ON r.wg_id = w.id"
    " JOIN hub.membership_entry e ON e.org_id = r.org_id AND e.seq = r.granted_seq"
    " JOIN hub.org_member m ON m.org_id = e.org_id AND m.principal_id = e.by_id AND m.removed_seq IS NULL)"
    " INSERT INTO hub.notification (id, recipient_id, kind, org_id, wg_id, task_id, ref, created_at)"
    f" SELECT {_ID}, t.principal_id, %(kind)s, t.org_id, t.id, NULL, %(person)s, %(at)s FROM told t"
)
"""Told of a first access in a workgroup: the org's admins and the active member that released it, each once."""


def first_access(connection: Connection, wgs: Sequence[UUID], person: UUID, at: datetime) -> int:
    """`support.access` for the first access of `person` under the current release of each of `wgs`, in one statement
    however many they are; the number of notifications."""
    values = {"wgs": list(wgs), "kind": ACCESS, "person": str(person), "at": at, "ms": int(at.timestamp() * 1000)}
    return connection.execute(_ACCESS, values).rowcount


def people_notices(
    connection: Connection, joined: Iterable[str], left: Iterable[str], at: datetime
) -> list[Notification]:
    """`support.people` to the admins of every org with an active release."""
    changes = [f"joined:{user}" for user in joined] + [f"left:{user}" for user in left]
    if not changes:
        return []
    orgs = connection.execute("SELECT DISTINCT org_id FROM hub.support_release ORDER BY org_id").fetchall()
    written: list[Notification] = []
    for found in orgs:
        org = UUID(str(found[0]))
        for ref in changes:
            written += _write(connection, _admins(connection, org), PEOPLE, at, org=org, wg=None, ref=ref)
    return written
