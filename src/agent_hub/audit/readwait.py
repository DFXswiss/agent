"""The reads that wait for their place in the audit chain (ADR-063 section 3, amendment of 2026-12-18; ADR-1191).

The first read of a read-log key is recorded before its answer leaves the hub (`agent_hub.http.readlog`). It is
appended to the chain at once when the global audit lock is free (`agent_hub.audit.chain.try_append_audits`). While
another transaction holds that lock - a writer of the chain may hold it until its commit, in production up to 3.6 s
on 2026-12-18 - the read does not wait for it: its prepared row (`chain.prepare`, the acting agent and the placement
already filled in) is stored in `hub.audit_read_wait` in the read's own transaction, which commits before the answer
leaves. So no read leaves without a committed record, and no read waits for a writer of the chain.

`chain` appends the waiting rows to the chain under the audit lock, oldest `id` first, and sets each row's
`chained_seq` once (the hub never deletes a row of the table, E-66). The read log's sweeper runs it every
`agent_hub.http.readlog.SWEEP_SECONDS` in every hub process; it takes the lock only when a row waits (`_WAITING`, a read
of the partial index) and then only with `pg_try_advisory_xact_lock`, so neither the sweeper nor any request waits
for the lock here. Only the read log's final flush at a stop and a backlog above the read log's bound of windows pass
`wait=True` and wait for the lock: background work, never a request (`agent_hub.http.readlog`). Because the rows are
read after the lock is held, two processes never append the same row. A row stored by a process that stopped is
appended by the sweeper of any other or of the next process.

A row is checked again before it is appended (`validate_row`, the check of every append). One whose form the chain no
longer accepts - an action a later release removed - is not appended: it gets `refused_at` once, is logged and leaves
the open rows, so it never holds up the rows after it; it stays in the table as the read's record.

A chained row is the very row the read would have appended at once (`at` the time of the read, the same IDs and
detail); only its place in the chain is later, after rows of writers that committed meanwhile.

`status` is what `GET /v1/orgs/{org}/audit/verify` tells of these rows (`agent_hub.audit.verification`): how many wait,
since when, and how many the chain refused.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import datetime
from typing import Any, LiteralString

import psycopg
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from agent_hub.audit.chain import AUDIT_LOCK, AuditRow, AuditRowInvalid, append_audits, validate_row
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction

LOG = logging.getLogger("agent_hub.readlog")
Connection = psycopg.Connection[Any]
BATCH = 200
"""Rows appended per pass at most, so the pass's statements stay short (ADR-1191); the rest follow in the next."""
REFUSED: None = None
"""The place `chain` and `chained` give a row the chain refused (`refused_at`): it has no `seq`."""

_COLUMNS: LiteralString = (
    "at, actor_id, actor_kind, action, result, org_id, wg_id, task_id, session_id, device_id, target_kind,"
    " target_id, detail, event_id, agent_id, on_behalf_of"
)
_STORE: LiteralString = (
    f"INSERT INTO hub.audit_read_wait ({_COLUMNS}) VALUES"
    " (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id"
)
_OPEN_ROWS: LiteralString = "chained_seq IS NULL AND refused_at IS NULL"
_WAITING: LiteralString = f"SELECT EXISTS (SELECT 1 FROM hub.audit_read_wait WHERE {_OPEN_ROWS})"
_OPEN: LiteralString = f"SELECT id, {_COLUMNS} FROM hub.audit_read_wait WHERE {_OPEN_ROWS} ORDER BY id LIMIT %s"
_CHAINED: LiteralString = (
    "UPDATE hub.audit_read_wait w SET chained_seq = c.seq FROM unnest(%s::bigint[], %s::bigint[]) AS c(id, seq)"
    " WHERE w.id = c.id AND w.chained_seq IS NULL AND w.refused_at IS NULL"
)
_REFUSE: LiteralString = f"UPDATE hub.audit_read_wait SET refused_at = %s WHERE id = ANY(%s::bigint[]) AND {_OPEN_ROWS}"
_FOUND: LiteralString = (
    "SELECT id, chained_seq FROM hub.audit_read_wait WHERE id = ANY(%s::bigint[])"
    " AND (chained_seq IS NOT NULL OR refused_at IS NOT NULL)"
)
_STATUS: LiteralString = (
    f"SELECT (SELECT count(*) FROM hub.audit_read_wait WHERE {_OPEN_ROWS}),"
    f" (SELECT min(at) FROM hub.audit_read_wait WHERE {_OPEN_ROWS}),"
    " (SELECT count(*) FROM hub.audit_read_wait WHERE refused_at IS NOT NULL)"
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


def _accepted(record: Sequence[Any]) -> AuditRow | None:
    """The row of a record, or None when the chain refuses its form (`validate_row`)."""
    row = _row(record)
    try:
        validate_row(row)
    except AuditRowInvalid as exc:
        LOG.error("read log: the waiting first row %d is refused by the chain (%s); kept unchained", record[0], exc)
        return None
    return row


def chain(
    pool: ConnectionPool[Connection], now: datetime, *, wait: bool = False, batch: int = BATCH
) -> dict[int, int | None]:
    """One pass (module docstring): the `id` of every row it appended with its chain `seq`, and of every row it
    refused with `REFUSED`; empty when no row waits, or, without `wait`, while another transaction holds the audit
    lock (the rows wait for the next pass)."""
    with transaction(pool) as connection:
        waiting = connection.execute(_WAITING).fetchone()
        if waiting is None or not waiting[0]:
            return {}
        if wait:
            connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        else:
            taken = connection.execute("SELECT pg_catalog.pg_try_advisory_xact_lock(%s)", (AUDIT_LOCK,)).fetchone()
            if taken is None or taken[0] is not True:
                return {}
        # read after the lock is held: a row another process appended meanwhile is no longer open
        rows = [(int(record[0]), _accepted(record)) for record in connection.execute(_OPEN, (batch,)).fetchall()]
        appended = [(ident, row) for ident, row in rows if row is not None]
        refused = [ident for ident, row in rows if row is None]
        found: dict[int, int | None] = dict.fromkeys(refused, REFUSED)
        if refused:
            connection.execute(_REFUSE, (now, refused))
        if appended:
            stored = append_audits(connection, [row for _ident, row in appended])  # the lock is held: no wait
            ids, seqs = [ident for ident, _row in appended], [item.seq for item in stored]
            connection.execute(_CHAINED, (ids, seqs))
            found.update(zip(ids, seqs, strict=True))
        return found


def chained(pool: ConnectionPool[Connection], ids: Sequence[int]) -> dict[int, int | None]:
    """The chain `seq` of those of `ids` that some pass appended (any process), and `REFUSED` for those it refused."""
    if not ids:
        return {}
    with transaction(pool) as connection:
        return {
            int(row[0]): None if row[1] is None else int(row[1])
            for row in connection.execute(_FOUND, (list(ids),)).fetchall()
        }


def status(connection: Connection) -> dict[str, Any]:
    """`{waiting, oldest_at, refused}`: the rows that wait for their place now, the time of the oldest of them (null
    when none waits) and the rows the chain refused (module docstring); in the caller's transaction."""
    found = connection.execute(_STATUS).fetchone()
    assert found is not None
    return {
        "waiting": int(found[0]),
        "oldest_at": None if found[1] is None else format_time(found[1]),
        "refused": int(found[2]),
    }
