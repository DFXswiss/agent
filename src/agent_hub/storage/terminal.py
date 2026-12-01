"""No terminal recording is kept (rule E-46; HOT-37, ADR-111 section 2).

A session's `session.terminal` events were its live screen. Rule E-46: the platform keeps no terminal recording, and
the stored ones are deleted completely. What a session did is kept elsewhere - its conversation (`session.output`),
every tool call with its result (`session.tool`) and its file changes (`session.file`).

Every stored `session.terminal` event is removed with `hub.prune_terminal` (hub migration 0050), which accounts for it
in `hub.event_pruned`, so every scope stays verifiable; every kept event is the signed original. Only events the audit
job has summarised are removed (`scope_seq` at or below the scope's `event_audit_cover.covered_seq`, ADR-063 section
4; the query here and the function itself both check it), so its `event.append_batch` rows count every event once;
an event the job has not looked at yet goes in the next pass.

`prune_session` works in batches of `batch` events, each in its own short transaction (the live hub keeps writing the
same scope meanwhile). `sessions` names every session that still has terminal events.
"""

from __future__ import annotations

from datetime import datetime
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

_COVERED = (
    "SELECT e.scope_id, e.scope_seq FROM hub.event e WHERE e.session_id = %(session)s AND e.kind = 'session.terminal'"
    " AND e.scope_seq <= COALESCE((SELECT c.covered_seq FROM hub.event_audit_cover c WHERE c.scope_id = e.scope_id), 0)"
    " ORDER BY e.scope_seq LIMIT %(batch)s"
)


def covered(connection: Connection, session_id: UUID, batch: int = BATCH) -> list[tuple[UUID, int]]:
    """`(scope_id, scope_seq)` of the oldest terminal events of the session the audit job has summarised."""
    rows = connection.execute(_COVERED, {"session": session_id, "batch": batch}).fetchall()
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


def prune_session(pool: Pool, session_id: UUID, now: datetime, batch: int = BATCH) -> Pruned:
    """Remove the session's summarised terminal events, batch by batch (module docstring)."""
    total = Pruned()
    while True:
        with transaction(pool) as connection:
            found = covered(connection, session_id, batch)
            total += remove(connection, found, now)
        if len(found) < batch:
            return total


def sessions(connection: Connection) -> list[UUID]:
    """Every session with stored terminal events, in ID order."""
    rows = connection.execute(
        "SELECT s.id FROM hub.session s WHERE EXISTS (SELECT 1 FROM hub.event e WHERE e.session_id = s.id"
        " AND e.kind = 'session.terminal') ORDER BY s.id"
    ).fetchall()
    return [row[0] for row in rows]


def prune_all(pool: Pool, now: datetime, batch: int = BATCH) -> Pruned:
    """One pass over every session with terminal events (the job and the cleanup)."""
    with pool.connection() as connection:
        found = sessions(connection)
    total = Pruned()
    for session_id in found:
        total += prune_session(pool, session_id, now, batch)
    return total
