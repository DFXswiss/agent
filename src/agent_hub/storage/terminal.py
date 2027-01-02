"""The stored terminal recordings are deleted (rule E-46; HOT-37, ADR-111 section 2).

A session's `session.terminal` events were its live screen. Rule E-46: the platform keeps no terminal recording, the
hub refuses the kind (`kind_not_allowed`), and the stored ones are deleted completely. What a session did is kept
elsewhere - its conversation (`session.output`), its file changes (`session.file`) and, for 14 days (ADR-3022), the
facts of every tool call (`session.tool`: no result text since the owner's decision of 2026-12-12, ADR-025 addendum).

Every stored event of a pruned kind is removed with its database function (`FUNCTIONS`, hub migration 0051), which
accounts for it in `hub.event_pruned`, so every scope stays verifiable by the restore; every kept event is the signed
original. Nothing else decides whether an event may go: since E-46 the audit job no longer summarises
`session.terminal` (`agent_hub.audit.eventbatch.BATCHED_KINDS`), so its cover is no condition - every stored terminal
event is deletable, whatever the audit job has looked at.

`prune_all` is one pass (`agent-hub storage-cleanup --apply --class terminal`; `--phase terminal` alone is a dry run
that only counts): first session by session along the index
`event_session_kind (session_id, kind, scope_seq)` (`sessions`, `of_session`), then whatever is left - events without
a session or of a session the hub does not know (`rest`). It works in batches of `batch` events, each in its own short
transaction (the live hub keeps writing the same scopes meanwhile), and calls `pause` after every full batch.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from functools import partial
from types import MappingProxyType
from typing import Any
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg_pool import ConnectionPool

from agent_hub.db.pool import transaction
from agent_hub.storage.counts import Pruned

Connection = psycopg.Connection[Any]
Pool = ConnectionPool[psycopg.Connection[Any]]
Events = list[tuple[UUID, int]]
KIND = "session.terminal"
BROWSER = "browser.action"
"""The platform browser's record (ADR-085), with a JPEG of the page per action before 2026-12-12 and text only since
(the hub stores no pictures): removed only when the owner applies the cleanup class `browser-pictures`
(`storage-cleanup --apply --class browser-pictures`; it removes the text record too, rule E-66). The former phase
`browser`, which removed at once, ran on production on 2026-12-12 (19,155 events, 1.13 GB); for DEV and STG no run is
recorded."""
FUNCTIONS: Mapping[str, str] = MappingProxyType({KIND: "prune_terminal", BROWSER: "prune_browser"})
"""The kinds that may leave `hub.event` and the function of the schema `hub` that removes each (migration 0051)."""
BATCH = 2000
"""Events removed per transaction."""


def _events(rows: list[tuple[Any, ...]]) -> Events:
    return [(row[0], int(row[1])) for row in rows]


def of_session(connection: Connection, session_id: UUID, batch: int = BATCH, kind: str = KIND) -> Events:
    """`(scope_id, scope_seq)` of the session's oldest stored events of `kind`, at most `batch`."""
    rows = connection.execute(
        "SELECT scope_id, scope_seq FROM hub.event WHERE session_id = %s AND kind = %s ORDER BY scope_seq LIMIT %s",
        (session_id, kind, batch),
    ).fetchall()
    return _events(rows)


def rest(connection: Connection, batch: int = BATCH, kind: str = KIND) -> Events:
    """`(scope_id, scope_seq)` of at most `batch` stored events of `kind`, whatever their session (none, or one the hub
    does not know). No order: the query may use the index `event_kind_ref (kind, ref)` and reads only what is left."""
    rows = connection.execute(
        "SELECT scope_id, scope_seq FROM hub.event WHERE kind = %s LIMIT %s", (kind, batch)
    ).fetchall()
    return _events(rows)


def remove(connection: Connection, events: Events, now: datetime, kind: str = KIND) -> Pruned:
    """Remove the named events through the kind's function, one call per scope."""
    query = sql.SQL("SELECT pruned_events, pruned_bytes FROM {}(%s, %s::bigint[], %s)").format(
        sql.Identifier("hub", FUNCTIONS[kind])
    )
    scopes: dict[UUID, list[int]] = {}
    for scope_id, seq in events:
        scopes.setdefault(scope_id, []).append(seq)
    total = Pruned()
    for scope_id, seqs in sorted(scopes.items()):
        row = connection.execute(query, (scope_id, seqs, now)).fetchone()
        assert row is not None  # the function always returns one row
        total += Pruned(int(row[0]), int(row[1]))
    return total


def drain(
    pool: Pool,
    find: Callable[[Connection], Events],
    now: datetime,
    *,
    batch: int = BATCH,
    kind: str = KIND,
    pause: Callable[[], None] = lambda: None,
) -> Pruned:
    """Remove what `find` names, batch by batch, each batch its own transaction, until a batch is not full."""
    total = Pruned()
    while True:
        with transaction(pool) as connection:
            found = find(connection)
            total += remove(connection, found, now, kind)
        if len(found) < batch:
            return total
        pause()


def prune_session(pool: Pool, session_id: UUID, now: datetime, batch: int = BATCH, kind: str = KIND) -> Pruned:
    """Remove every stored event of `kind` of the session (module docstring)."""
    return drain(pool, partial(of_session, session_id=session_id, batch=batch, kind=kind), now, batch=batch, kind=kind)


def sessions(connection: Connection, kind: str = KIND) -> list[UUID]:
    """Every session of the hub with stored events of `kind`, in ID order."""
    rows = connection.execute(
        "SELECT s.id FROM hub.session s WHERE EXISTS (SELECT 1 FROM hub.event e WHERE e.session_id = s.id"
        " AND e.kind = %s) ORDER BY s.id",
        (kind,),
    ).fetchall()
    return [row[0] for row in rows]


def prune_all(
    pool: Pool, now: datetime, batch: int = BATCH, kind: str = KIND, pause: Callable[[], None] = lambda: None
) -> Pruned:
    """One pass over every stored event of `kind` (module docstring)."""
    with pool.connection() as connection:
        found = sessions(connection, kind)
    total = Pruned()
    for session_id in found:
        find = partial(of_session, session_id=session_id, batch=batch, kind=kind)
        total += drain(pool, find, now, batch=batch, kind=kind, pause=pause)
    return total + drain(pool, partial(rest, batch=batch, kind=kind), now, batch=batch, kind=kind, pause=pause)
