"""The terminal recording lives only as long as it is watched (HOT-37, ADR-111 section 2).

A session's `session.terminal` events are its live screen: a browser that watches the session gets each one as a
frame when it is stored, and the Claude Code view reloads the newest ones when it opens (a bounded replay of at most
2 Mi characters, `web/src/core/terminal/chunks.ts`). What a session did is kept elsewhere - its conversation
(`session.output`), every tool call with its result (`session.tool`) and its file changes (`session.file`) - so the
recording is a second copy of the same work, as screen bytes. The hub therefore keeps:

- while the session lives: a **window** of its newest events, at most `LIVE.bytes` sealed bytes and `LIVE.events`
  events (more than the view replays);
- from `ENDED_GRACE` after the session ended (`stopped` or `failed`): nothing.

Everything else is removed with `hub.prune_terminal` (hub migration 0050), which accounts for it in
`hub.event_pruned`, so every scope stays verifiable; every kept event is the signed original. Only events the audit job
has summarised are removed (`scope_seq` at or below the scope's `event_audit_cover.covered_seq`, ADR-063 section 4;
the query here and the function itself both check it), so its
`event.append_batch` rows count every event once.

`prune_session` works in batches of `batch` events, each in its own short transaction (the live hub keeps writing the
same scope meanwhile). `sessions` names every session that still has terminal events, with the window it is due.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.db.pool import transaction
from agent_hub.storage.counts import Pruned

Connection = psycopg.Connection[Any]
Pool = ConnectionPool[psycopg.Connection[Any]]
KIND = "session.terminal"
BATCH = 2000
"""Events removed per transaction."""
ENDED_GRACE = timedelta(hours=1)
"""How long the recording of an ended session stays (a viewer of the last minutes still sees them)."""


@dataclass(frozen=True)
class Window:
    """What a session keeps: at most `bytes` sealed bytes and at most `events` events of its newest output."""

    bytes: int
    events: int


LIVE = Window(bytes=4 * 1024 * 1024, events=4000)
ENDED = Window(bytes=0, events=0)

_OUTSIDE = (
    "SELECT w.scope_id, w.scope_seq FROM (SELECT e.scope_id, e.scope_seq,"
    " sum(e.size) OVER newest AS newer_bytes, row_number() OVER newest AS newer_events"
    " FROM hub.event e WHERE e.session_id = %(session)s AND e.kind = 'session.terminal'"
    " WINDOW newest AS (ORDER BY e.scope_seq DESC)) w"
    " WHERE (w.newer_bytes > %(bytes)s OR w.newer_events > %(events)s)"
    " AND w.scope_seq <= COALESCE((SELECT c.covered_seq FROM hub.event_audit_cover c WHERE c.scope_id = w.scope_id), 0)"
    " ORDER BY w.scope_seq LIMIT %(batch)s"
)


def outside(connection: Connection, session_id: UUID, window: Window, batch: int = BATCH) -> list[tuple[UUID, int]]:
    """`(scope_id, scope_seq)` of the oldest terminal events of the session outside its window, at most `batch`."""
    rows = connection.execute(
        _OUTSIDE, {"session": session_id, "bytes": window.bytes, "events": window.events, "batch": batch}
    ).fetchall()
    return [(row[0], int(row[1])) for row in rows]


def remove(connection: Connection, events: list[tuple[UUID, int]], now: datetime) -> Pruned:
    """Remove the named terminal events through `hub.prune_terminal`, one call per scope."""
    scopes: dict[UUID, list[int]] = {}
    for scope_id, seq in events:
        scopes.setdefault(scope_id, []).append(seq)
    total = Pruned()
    for scope_id, seqs in sorted(scopes.items()):
        row = connection.execute(
            "SELECT pruned_events, pruned_bytes FROM hub.prune_terminal(%s, %s::bigint[], %s)", (scope_id, seqs, now)
        ).fetchone()
        assert row is not None  # the function always returns one row
        total += Pruned(int(row[0]), int(row[1]))
    return total


def prune_session(pool: Pool, session_id: UUID, window: Window, now: datetime, batch: int = BATCH) -> Pruned:
    """Bring one session within its window, batch by batch (module docstring)."""
    total = Pruned()
    while True:
        with transaction(pool) as connection:
            found = outside(connection, session_id, window, batch)
            total += remove(connection, found, now)
        if len(found) < batch:
            return total


def sessions(connection: Connection, now: datetime) -> list[tuple[UUID, Window]]:
    """Every session with stored terminal events and the window it is due (module docstring), in ID order."""
    rows = connection.execute(
        "SELECT s.id, s.ended_at IS NOT NULL AND s.state IN ('stopped', 'failed') AND s.ended_at < %s"
        " FROM hub.session s WHERE EXISTS (SELECT 1 FROM hub.event e WHERE e.session_id = s.id"
        " AND e.kind = 'session.terminal') ORDER BY s.id",
        (now - ENDED_GRACE,),
    ).fetchall()
    return [(row[0], ENDED if row[1] else LIVE) for row in rows]


def prune_all(pool: Pool, now: datetime, batch: int = BATCH) -> Pruned:
    """One pass over every session with terminal events (the job and the cleanup)."""
    with pool.connection() as connection:
        found = sessions(connection, now)
    total = Pruned()
    for session_id, window in found:
        total += prune_session(pool, session_id, window, now, batch)
    return total
