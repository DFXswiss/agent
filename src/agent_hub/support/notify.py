"""Notifications of the support release (ADR-096 section 5, ADR-020): content-free rows like every notification.

- `support.release` (`release_notices`, in the append transaction): for every `support_grant`/`support_revoke` of a
  batch to the org's admins and to the releasing user (`ref` = `grant:<access>` or `revoke`, `wg_id` = the
  workgroup); for a grant also to every active support person (they see the new release in their area);
- `support.access` (`first_access`): the first access of a support person under a release, to the org's admins and
  to the user that released it (`ref` = the person); the job `support.tell_access` writes it from what the request
  recorded (`tell_due`, `agent_hub.support.jobs`);
- `support.people` (`people_notices`): a person joined or left support, to the admins of every org with an active
  release, because the set of readers of its released workgroups changed (`ref` = `joined:<user>` / `left:<user>`);
  the job `support.tell_people` writes it, many orgs at a time, right after the platform-log append that changed the
  roster (`agent_hub.support.people`).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.db.arrays import uuid_array
from agent_hub.notifications.rules import COLUMNS, Notification, new_id, row

Connection = psycopg.Connection[Any]
RELEASE, ACCESS, PEOPLE = "support.release", "support.access", "support.people"
RELEASE_TYPES = frozenset({"support_grant", "support_revoke"})


def _admins(connection: Connection, org: UUID) -> list[UUID]:
    return _admins_of(connection, [org])[org]


def _admins_of(connection: Connection, orgs: Sequence[UUID]) -> dict[UUID, list[UUID]]:
    """The admins of each of the orgs, sorted, in one statement."""
    found: dict[UUID, list[UUID]] = {org: [] for org in orgs}
    rows = connection.execute(
        "SELECT org_id, principal_id FROM hub.org_member WHERE org_id = ANY(%s::uuid[]) AND role = 'admin'"
        " AND removed_seq IS NULL ORDER BY org_id, principal_id",
        (uuid_array(found),),
    ).fetchall()
    for org, admin in rows:
        found[org].append(admin)
    return found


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
    "WITH w AS MATERIALIZED (SELECT a.wg_id, a.granted_seq FROM hub.support_access a"
    " WHERE a.wg_id = ANY(%(wgs)s::uuid[]) AND a.user_id = %(user)s AND a.first_at = %(at)s),"
    " told AS MATERIALIZED (SELECT w.wg_id, m.principal_id FROM w CROSS JOIN hub.org_member m"
    " WHERE m.org_id = %(org)s AND m.role = 'admin' AND m.removed_seq IS NULL"
    " UNION SELECT w.wg_id, m.principal_id FROM w"
    " JOIN hub.membership_entry e ON e.org_id = %(org)s AND e.seq = w.granted_seq"
    " JOIN hub.org_member m ON m.org_id = e.org_id AND m.principal_id = e.by_id AND m.removed_seq IS NULL)"
    " INSERT INTO hub.notification (id, recipient_id, kind, org_id, wg_id, task_id, ref, created_at)"
    f" SELECT {_ID}, t.principal_id, %(kind)s, %(org)s, t.wg_id, NULL, %(person)s, %(at)s FROM told t"
)
"""Told of a first access in a workgroup: the org's admins and the active member that gave the release the access was
recorded under (`support_access.granted_seq`, so also when that release ended meanwhile), each once."""
STEP_WORKGROUPS = 200
"""How many workgroups one step of the job tells of: at three admins 600 rows, some 10 ms."""
PASS_ROWS = 100
"""How many waiting rows one pass of the job takes, the oldest first; the next pass takes the others."""


def first_access(connection: Connection, org: UUID, wgs: Sequence[UUID], person: UUID, at: datetime) -> int:
    """`support.access` for the first access of `person` recorded at `at` in each of `wgs` of the org, in one statement
    however many they are; the number of notifications."""
    values = {"org": org, "wgs": list(wgs), "user": person, "person": str(person), "kind": ACCESS, "at": at}
    return connection.execute(_ACCESS, {**values, "ms": int(at.timestamp() * 1000)}).rowcount


def access_due(connection: Connection) -> list[UUID]:
    """The rows of `support_access_due` one pass tells of."""
    rows = connection.execute("SELECT id FROM hub.support_access_due ORDER BY at, id LIMIT %s", (PASS_ROWS,)).fetchall()
    return [UUID(str(found[0])) for found in rows]


def tell_due(connection: Connection, due: UUID) -> int | None:
    """One step of a waiting row: the notifications of its first `STEP_WORKGROUPS` workgroups, which leave the row in
    this transaction, the last ones with the row; the number of notifications, None when nothing of it waits (told, or
    held by another process)."""
    found = connection.execute(
        "SELECT org_id, user_id, at, wg_ids[1:%(step)s], cardinality(wg_ids) > %(step)s FROM hub.support_access_due"
        " WHERE id = %(id)s FOR UPDATE SKIP LOCKED",
        {"id": due, "step": STEP_WORKGROUPS},
    ).fetchone()
    if found is None:
        return None
    org, person, at, wgs, more = found
    written = first_access(connection, org, wgs, person, at)
    if more:
        connection.execute(
            "UPDATE hub.support_access_due SET wg_ids = wg_ids[%s:] WHERE id = %s", (STEP_WORKGROUPS + 1, due)
        )
    else:
        connection.execute("DELETE FROM hub.support_access_due WHERE id = %s", (due,))
    return written


INSERT_ROWS = 600
"""How many notifications `people_notices` writes with one statement: some 10 ms."""


def people_notices(
    connection: Connection, orgs: Sequence[UUID], changes: Sequence[tuple[str, str]], at: datetime
) -> list[Notification]:
    """`support.people` of each change (`joined` or `left`, the user) to the admins of each org, in the order of the
    orgs, the changes and the admins: one read of the admins and one insert per `INSERT_ROWS` rows (ADR-1191)."""
    admins = _admins_of(connection, orgs)
    told = [(org, f"{change}:{user}", admin) for org in orgs for change, user in changes for admin in admins[org]]
    written: list[Notification] = []
    for start in range(0, len(told), INSERT_ROWS):
        part = told[start : start + INSERT_ROWS]
        rows = connection.execute(
            "INSERT INTO hub.notification (id, recipient_id, kind, org_id, wg_id, task_id, ref, created_at)"
            " SELECT k.id, k.recipient, %s, k.org, NULL, NULL, k.ref, %s"
            " FROM unnest(%s::uuid[], %s::uuid[], %s::uuid[], %b::text[]) WITH ORDINALITY"
            f" AS k(id, org, recipient, ref, n) ORDER BY k.n RETURNING {COLUMNS}",
            (
                PEOPLE,
                at,
                uuid_array(new_id(at) for _ in part),
                uuid_array(org for org, _ref, _admin in part),
                uuid_array(admin for _org, _ref, admin in part),
                [ref for _org, ref, _admin in part],
            ),
        ).fetchall()
        written += [row(tuple(found)) for found in rows]
    return written
