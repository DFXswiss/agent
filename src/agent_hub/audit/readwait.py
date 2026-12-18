"""The reads that wait for their place in the audit chain (ADR-063 section 3, amendment of 2026-12-18; ADR-1191).

The first read of a read-log key is recorded before its answer leaves the hub (`agent_hub.http.readlog`). It is
appended to the chain at once when the global audit lock is free (`agent_hub.audit.chain.try_append_audits`). While
another transaction holds that lock - a writer of the chain may hold it until its commit, in production up to 3.6 s
on 2026-12-18 - the read does not wait for it: its prepared row (`chain.prepare`, the acting agent and the placement
already filled in) is stored in `hub.audit_read_wait` in the read's own transaction, which commits before the answer
leaves. So no read leaves without a committed record, and no read waits for a writer of the chain.

`chain` appends the waiting rows to the chain, in the order of their `id`, under the audit lock and without waiting
for it, and sets each row's `chained_seq` (set once; the hub never deletes a row of the table, E-66). The read log's
sweeper runs it every `agent_hub.http.readlog.SWEEP_SECONDS` in every hub process; it takes the lock only when a row
waits (`waiting`, a read of the partial index) and only with `pg_try_advisory_xact_lock`, so neither the sweeper nor
any request waits for the lock here. Because the rows are read after the lock is held, two processes never append the
same row. A row stored by a process that stopped is appended by the sweeper of any other or of the next process.

A chained row is the very row the read would have appended at once (`at` the time of the read, the same IDs and
detail); only its place in the chain is later, after rows of writers that committed meanwhile.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, LiteralString

import psycopg
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from agent_hub.audit.chain import AUDIT_LOCK, AuditRow, append_audits
from agent_hub.db.pool import transaction

Connection = psycopg.Connection[Any]
BATCH = 200
"""Rows appended per pass at most, so the pass's statements stay short (ADR-1191); the rest follow in the next."""

_COLUMNS: LiteralString = (
    "at, actor_id, actor_kind, action, result, org_id, wg_id, task_id, session_id, device_id, target_kind,"
    " target_id, detail, event_id, agent_id, on_behalf_of"
)
_STORE: LiteralString = (
    f"INSERT INTO hub.audit_read_wait ({_COLUMNS}) VALUES"
    " (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id"
)
_WAITING: LiteralString = "SELECT EXISTS (SELECT 1 FROM hub.audit_read_wait WHERE chained_seq IS NULL)"
_OPEN: LiteralString = f"SELECT id, {_COLUMNS} FROM hub.audit_read_wait WHERE chained_seq IS NULL ORDER BY id LIMIT %s"
_CHAINED: LiteralString = (
    "UPDATE hub.audit_read_wait w SET chained_seq = c.seq FROM unnest(%s::bigint[], %s::bigint[]) AS c(id, seq)"
    " WHERE w.id = c.id AND w.chained_seq IS NULL"
)
_FOUND: LiteralString = (
    "SELECT id, chained_seq FROM hub.audit_read_wait WHERE id = ANY(%s::bigint[]) AND chained_seq IS NOT NULL"
)


def store(connection: Connection, row: AuditRow) -> int:
    """Store a prepared row (`agent_hub.audit.chain.prepare`) in the caller's transaction; its `id`."""
    found = connection.execute(
        _STORE,
        (
            row.at,
            row.actor_id,
            row.actor_kind,
            row.action,
            row.result,
            row.org_id,
            row.wg_id,
            row.task_id,
            row.session_id,
            row.device_id,
            row.target_kind,
            row.target_id,
            Jsonb(dict(row.detail)),
            row.event_id,
            row.agent_id,
            row.on_behalf_of,
        ),
    ).fetchone()
    assert found is not None
    return int(found[0])


def _row(record: Sequence[Any]) -> AuditRow:
    return AuditRow(
        at=record[1],
        actor_id=record[2],
        actor_kind=record[3],
        action=record[4],
        result=record[5],
        org_id=record[6],
        wg_id=record[7],
        task_id=record[8],
        session_id=record[9],
        device_id=record[10],
        target_kind=record[11],
        target_id=record[12],
        detail=record[13],
        event_id=record[14],
        agent_id=record[15],
        on_behalf_of=record[16],
    )


def chain(pool: ConnectionPool[Connection], *, batch: int = BATCH) -> dict[int, int]:
    """One pass (module docstring): the `id` and chain `seq` of every row it appended; empty when no row waits or
    another transaction holds the audit lock (the rows wait for the next pass)."""
    with transaction(pool) as connection:
        waiting = connection.execute(_WAITING).fetchone()
        if waiting is None or not waiting[0]:
            return {}
        taken = connection.execute("SELECT pg_catalog.pg_try_advisory_xact_lock(%s)", (AUDIT_LOCK,)).fetchone()
        if taken is None or taken[0] is not True:
            return {}
        # read after the lock is held: a row another process appended meanwhile is no longer open
        records = connection.execute(_OPEN, (batch,)).fetchall()
        if not records:
            return {}
        stored = append_audits(connection, [_row(record) for record in records])  # the lock is held: no wait
        ids = [int(record[0]) for record in records]
        seqs = [item.seq for item in stored]
        connection.execute(_CHAINED, (ids, seqs))
        return dict(zip(ids, seqs, strict=True))


def chained(pool: ConnectionPool[Connection], ids: Sequence[int]) -> dict[int, int]:
    """The chain `seq` of those of `ids` that some pass appended (any process)."""
    if not ids:
        return {}
    with transaction(pool) as connection:
        return {int(row[0]): int(row[1]) for row in connection.execute(_FOUND, (list(ids),)).fetchall()}
