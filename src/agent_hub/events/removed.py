"""The placeholders of removed events (owner decision of 2026-12-15; ADR-111 addendum 2026-12-15 on event contents).

The cleanup class `event-contents-2026-12` (`agent_hub.storage.contents`) removes stored event contents of before
2026-12-14 and leaves for each a row of `hub.event_removed` (migration `20261215135002_event_contents_cleanup`): the
event's scope and seq, its ID and the plaintext header facts the hub stored beside the sealed content anyway - task,
session, author, kind, `ts` - with its size, its times and the reason `cleanup-2026-12`. No content, no signature.

`removed_of_task` reads them for `GET /v1/scopes/{scope_id}/removed-events` (`agent_hub.events.routes`), newest first
along `event_removed_task (task_id, scope_seq)`, so the web's chat shows „Eintrag entfernt (Aufräumen 2026-12)“ where
the event stood instead of a silent gap. The placeholder is the hub's statement, not a signed event: the web shows it
as such and never as the removed content.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time

Connection = psycopg.Connection[Any]
REMOVED_MAX = 1000
"""Placeholders of one answer at most (the default and the largest `limit`)."""
_ABOVE_EVERY_SEQ = 10**16
"""`before` of the newest page: above every `scope_seq` (the contract's `q_seq` has up to 16 digits)."""


@dataclass(frozen=True)
class Placeholder:
    """One removed event as the web shows it: where it stood and what the hub knew of it beside its content."""

    scope_seq: int
    kind: str
    ts: datetime
    task: UUID | None
    session: UUID | None
    author: UUID
    received_at: datetime
    removed_at: datetime
    reason: str

    def to_json(self) -> dict[str, Any]:
        return {
            "scope_seq": self.scope_seq,
            "kind": self.kind,
            "ts": format_time(self.ts),
            "task": None if self.task is None else str(self.task),
            "session": None if self.session is None else str(self.session),
            "author": str(self.author),
            "received_at": format_time(self.received_at),
            "removed_at": format_time(self.removed_at),
            "reason": self.reason,
        }


def removed_of_task(
    connection: Connection, scope_id: UUID, task: UUID, *, before: int | None = None, limit: int = REMOVED_MAX
) -> tuple[list[Placeholder], int | None]:
    """The placeholders of a task in a scope, newest first below `before` (from the newest when None), at most `limit`,
    and the `before` of the next older page (None when nothing older is left)."""
    rows = connection.execute(
        "SELECT scope_seq, kind, ts, task_id, session_id, author_id, received_at, removed_at, reason"
        " FROM hub.event_removed WHERE task_id = %s AND scope_id = %s AND scope_seq < %s"
        " ORDER BY scope_seq DESC LIMIT %s",
        (task, scope_id, _ABOVE_EVERY_SEQ if before is None else before, limit + 1),
    ).fetchall()
    found = [
        Placeholder(int(row[0]), str(row[1]), row[2], row[3], row[4], row[5], row[6], row[7], str(row[8]))
        for row in rows[:limit]
    ]
    return found, (found[-1].scope_seq if len(rows) > limit else None)
