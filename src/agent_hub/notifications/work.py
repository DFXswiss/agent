"""The notification mechanism of work management (ADR-906 section 9; work package WM-16a).

`notify` writes the content-free rows of one registered kind (`agent_hub.notifications.kinds`) about one task, for
the recipients its caller names - the watchers of the task (`agent_hub.watchers.store.watching`), a new assignee, a
mentioned person, or whoever a later package's data concerns. It is the one place that decides who of them gets a
row, so every kind keeps the same rules:

1. the kind is registered and its feature is on in the hub's environment (invariant 10: a switched-off kind is never
   written);
2. never the acting person: `actor` is the person of the request, None for a change no person made (the hub itself,
   an agent's session, a rule), which leaves nobody out;
3. only a recipient who reads the task at this moment, as an active member with access to its workgroup (invariant
   2: a notification never tells of a task to a person who cannot read it; a support person is never a recipient);
4. not a recipient who switched the kind's preference off (`agent_hub.notifications.preferences`);
5. for a kind that collapses, not a recipient who still has an unread row of the kind about the task;
6. once per recipient, kind, task, reference and time, so a repeated call writes nothing twice.

"Nobody is notified twice" against the existing kinds (`task.attention`, `task.reply`, `whiteboard.entry`) is the
caller's part, because it depends on the occasion: the caller leaves out the recipients an existing rule covers
(`agent_hub.watchers.changes`, `agent_hub.watchers.mentions`).

The rows are written in the caller's transaction. A caller inside a request records `announce` in its `Effects`; the
subscriber of the signal (`agent_hub.watchers.signals`) then publishes the rows after the commit
(`rows_at`, `agent_hub.notifications.rules.publish_rows`). A caller that runs after a commit publishes its rows
itself.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.features import Switches
from agent_hub.notifications import kinds, preferences
from agent_hub.notifications.rules import COLUMNS, Notification, _write, new_id, row
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import TaskRow

Connection = psycopg.Connection[Any]
SIGNAL = "work.notified"
"""The signal of rows written inside a request: `task_id` and `at`, the rows' time in microseconds since the epoch."""
REF_SIGNAL = "work.notified_ref"
"""The signal of the rows of one occasion written inside a request (`notify_each`): `kind`, `ref` and `at`."""
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
MICROSECOND = timedelta(microseconds=1)


def readers_of(connection: Connection, wg_ids: Collection[UUID], users: Collection[UUID]) -> set[tuple[UUID, UUID]]:
    """`(workgroup, user)` for each of `users` who reads each of the workgroups as an active member with access to it
    (rule 3), in one query for all of them."""
    rows = connection.execute(
        "SELECT a.wg_id, a.user_id FROM hub.wg_access a JOIN hub.wg w ON w.id = a.wg_id JOIN hub.org_member m"
        " ON m.org_id = w.org_id AND m.principal_id = a.user_id AND m.removed_seq IS NULL"
        " WHERE a.wg_id = ANY(%s) AND a.user_id = ANY(%s) AND a.revoked_seq IS NULL",
        (list(wg_ids), list(users)),
    ).fetchall()
    return {(found[0], found[1]) for found in rows}


def readers(connection: Connection, wg_id: UUID, users: Collection[UUID]) -> set[UUID]:
    """Those of `users` who read the workgroup as active members with access to it (rule 3)."""
    return {user for _wg, user in readers_of(connection, [wg_id], users)}


def _unread(connection: Connection, users: Collection[UUID], kind: str, task_id: UUID) -> set[UUID]:
    rows = connection.execute(
        "SELECT DISTINCT recipient_id FROM hub.notification WHERE recipient_id = ANY(%s) AND kind = %s"
        " AND task_id = %s AND read_at IS NULL",
        (list(users), kind, task_id),
    ).fetchall()
    return {found[0] for found in rows}


def notify(
    connection: Connection,
    switches: Switches,
    kind: str,
    task: TaskRow,
    recipients: Iterable[UUID],
    *,
    actor: UUID | None,
    now: datetime,
    ref: str | None,
) -> list[Notification]:
    """The rows of `kind` about `task` for those of `recipients` the rules of the module docstring leave."""
    entry = kinds.registered().get(kind)
    if entry is None or not switches.enabled(entry.feature):
        return []
    named = set(recipients) - {actor}
    left = readers(connection, task.wg_id, named) if named else set()
    left -= preferences.switched_off(connection, left, entry.preference) if left else set()
    if entry.collapse and left:
        left -= _unread(connection, left, kind, task.id)
    written: list[Notification] = []
    for recipient in sorted(left):
        written += _write(
            connection, recipient, kind, now, org_id=task.org_id, wg_id=task.wg_id, task_id=task.id, ref=ref, once=True
        )
    return written


def notify_each(
    connection: Connection,
    switches: Switches,
    kind: str,
    pairs: Sequence[tuple[TaskRow, UUID]],
    *,
    actor: UUID | None,
    now: datetime,
    ref: str,
) -> list[Notification]:
    """`notify` for many `(task, recipient)` pairs of one occasion at once - each pair kept or left by the rules of the
    module docstring as `notify` decides it for that task and recipient -, in a fixed number of statements whatever
    the number of pairs (ADR-1191: one statement per recipient grew with the recipients). A pair named twice is
    written once. The rows share `ref` and `now`, so `announce_ref` publishes them with one signal."""
    entry = kinds.registered().get(kind)
    if entry is None or not switches.enabled(entry.feature):
        return []
    if entry.collapse:
        raise ValueError(f"{kind} collapses: its rows are written one task at a time (`notify`)")
    named = list({(task.id, recipient): (task, recipient) for task, recipient in pairs if recipient != actor}.values())
    if not named:
        return []
    reading = readers_of(connection, {task.wg_id for task, _ in named}, {recipient for _, recipient in named})
    left = [(task, recipient) for task, recipient in named if (task.wg_id, recipient) in reading]
    off = (
        preferences.switched_off(connection, {recipient for _, recipient in left}, entry.preference) if left else set()
    )
    left = [(task, recipient) for task, recipient in left if recipient not in off]
    if not left:
        return []
    found = connection.execute(
        "INSERT INTO hub.notification (id, recipient_id, kind, org_id, wg_id, task_id, ref, created_at)"
        " SELECT n.id, n.recipient, %(kind)s, n.org, n.wg, n.task, %(ref)s, %(at)s FROM unnest(%(ids)s::uuid[],"
        " %(recipients)s::uuid[], %(orgs)s::uuid[], %(wgs)s::uuid[], %(tasks)s::uuid[])"
        " AS n(id, recipient, org, wg, task)"
        " WHERE NOT EXISTS (SELECT 1 FROM hub.notification x WHERE x.recipient_id = n.recipient AND x.kind = %(kind)s"
        " AND x.org_id = n.org AND x.task_id IS NOT DISTINCT FROM n.task AND x.ref IS NOT DISTINCT FROM %(ref)s"
        f" AND x.created_at = %(at)s) RETURNING {COLUMNS}",
        {
            "kind": kind,
            "ref": ref,
            "at": now,
            "ids": [new_id(now) for _ in left],
            "recipients": [recipient for _, recipient in left],
            "orgs": [task.org_id for task, _ in left],
            "wgs": [task.wg_id for task, _ in left],
            "tasks": [task.id for task, _ in left],
        },
    ).fetchall()
    return sorted((row(item) for item in found), key=lambda written: (written.recipient_id, written.id))


def announce_ref(effects: Effects, kind: str, ref: str, now: datetime) -> None:
    """Record the one signal that publishes, after the commit, the rows of `kind` written with `ref` at `now`
    (`notify_each`)."""
    effects.signal(REF_SIGNAL, kind=kind, ref=ref, at=(now - EPOCH) // MICROSECOND)


def rows_of_ref(connection: Connection, kind: str, ref: str, at: int) -> list[Notification]:
    """The rows of `kind` written with `ref` at `at` (`announce_ref`), by recipient: one probe of the index
    `notification_kind_ref`."""
    found = connection.execute(
        f"SELECT {COLUMNS} FROM hub.notification WHERE kind = %s AND ref = %s AND created_at = %s"
        " ORDER BY recipient_id, id",
        (kind, ref, EPOCH + at * MICROSECOND),
    ).fetchall()
    return [row(item) for item in found]


def announce(effects: Effects, task_id: UUID, now: datetime) -> None:
    """Record the signal that publishes the rows written about the task at `now` after the commit."""
    effects.signal(SIGNAL, task_id=task_id, at=(now - EPOCH) // MICROSECOND)


def rows_at(connection: Connection, task_id: UUID, at: int) -> list[Notification]:
    """The rows of the registered kinds about the task written at `at` (`announce`), by recipient."""
    found = connection.execute(
        f"SELECT {COLUMNS} FROM hub.notification WHERE task_id = %s AND kind = ANY(%s) AND created_at = %s"
        " ORDER BY recipient_id, id",
        (task_id, sorted(kinds.registered()), EPOCH + at * MICROSECOND),
    ).fetchall()
    return [row(item) for item in found]
