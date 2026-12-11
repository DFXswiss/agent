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

from collections.abc import Collection, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.features import Switches
from agent_hub.notifications import kinds, preferences
from agent_hub.notifications.rules import COLUMNS, Notification, _write, row
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import TaskRow

Connection = psycopg.Connection[Any]
SIGNAL = "work.notified"
"""The signal of rows written inside a request: `task_id` and `at`, the rows' time in microseconds since the epoch."""
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
MICROSECOND = timedelta(microseconds=1)


def readers(connection: Connection, wg_id: UUID, users: Collection[UUID]) -> set[UUID]:
    """Those of `users` who read the workgroup as active members with access to it (rule 3)."""
    rows = connection.execute(
        "SELECT a.user_id FROM hub.wg_access a JOIN hub.wg w ON w.id = a.wg_id JOIN hub.org_member m"
        " ON m.org_id = w.org_id AND m.principal_id = a.user_id AND m.removed_seq IS NULL"
        " WHERE a.wg_id = %s AND a.user_id = ANY(%s) AND a.revoked_seq IS NULL",
        (wg_id, list(users)),
    ).fetchall()
    return {found[0] for found in rows}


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
