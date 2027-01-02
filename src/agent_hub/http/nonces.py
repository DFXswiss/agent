"""The nonce replay store of the signature gate (03-api.md section 1, 02-data-model.md section 2.1 `request_nonce`).

A nonce is accepted once per key ID within the replay window of 600 s (the time window of 120 s refuses anything
older). Rows older than the window are deleted by the purge job (`http/jobs.py`, every 60 s), without a copy: nothing
reads a nonce outside the window (owner's decision B of 2026-12-14, migration `20261214164822_narrow_archives` dropped
the copy trigger); `hub.request_nonce_removed` keeps the nonces archived before, which the replay check never reads.
A key that uses a nonce again after the window, before the job removed its row, replaces that row (`INSERT`), so the
answer is the same as when the row is gone.

**One round trip.** The nonce is recorded by one statement in a transaction of its own (`INSERT`, autocommit): no
`BEGIN`, no `COMMIT` and no deletion of other keys' expired rows beside every request (ADR-1191 section 4). Before,
each signed request sent `BEGIN`, a `DELETE` of every row past the window, the insert and `COMMIT`: four round trips
and a write that the purge job does anyway.

**No wait for the disk.** The nonce's transaction commits with `synchronous_commit` off for that one transaction
(`insert_nonce`, ADR-1191 section 4): it is visible to every other transaction at once, so the replay check is the
same, but its commit does not wait until PostgreSQL has flushed it to the disk. A synchronous commit made every signed
request - every read included - wait for one flush of the write-ahead log before its work began; on a slow disk that
one wait was the request's longest part, and a stall of the disk put single requests far over 100 ms (single
`COMMIT`s of 157 and 215 ms in a timing run on GitHub's runners). A request that stores anything loses nothing by it:
its own transaction commits synchronously after the nonce's, and PostgreSQL flushes the log up to that later commit,
so the nonce is on the disk before that answer leaves. The nonce of a request that stores nothing (a read, a refused
or unchanged write) reaches the disk with the next flush of the log writer, at most three times `wal_writer_delay`
later (600 ms by default). Only a crash of the database inside that span forgets it; the request's time window of 120
s (`agent_hub.auth.gate.TIME_WINDOW_SECONDS`) still bounds a replay of such a request, and a replay needs the signed
request itself, which only the hub and its TLS reverse proxy received.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.db.pool import single, transaction

NONCE_WINDOW_SECONDS = 600


def _cutoff(now: datetime) -> datetime:
    return now - timedelta(seconds=NONCE_WINDOW_SECONDS)


_ROW = (
    "INSERT INTO hub.request_nonce (key_id, nonce, seen_at) SELECT %s, %s, %s"
    " FROM (SELECT pg_catalog.set_config('synchronous_commit', 'off', true) OFFSET 0) s"
)
_ONCE = (
    " ON CONFLICT (key_id, nonce) DO UPDATE SET seen_at = EXCLUDED.seen_at"
    " WHERE hub.request_nonce.seen_at < %s RETURNING 1"
)
INSERT = _ROW + _ONCE
"""The nonce, and in the same statement `synchronous_commit` off for its transaction only (`set_config` with
`is_local`; the subquery is evaluated before the row is inserted, and the setting is read at the commit; in autocommit
the statement is its transaction): no round trip of its own (module docstring, "No wait for the disk"). A row of the
same key and nonce inside the window answers no row (a replay); one past the window (the last parameter, the cutoff)
is replaced, as if the purge job had removed it already."""
INSERT_FOR_DEVICE = f"{_ROW} WHERE EXISTS (SELECT 1 FROM device){_ONCE}"
"""`INSERT` as a part of a statement that names the key's holder `device` (`agent_hub.device.keys.RESOLVE_AND_RECORD`):
without that row no nonce is recorded."""


def parameters(key_id: str, nonce: str, now: datetime) -> tuple[str, str, datetime, datetime]:
    """The parameters of `INSERT` and `INSERT_FOR_DEVICE`."""
    return (key_id, nonce, now, _cutoff(now))


def insert_nonce(pool: ConnectionPool[psycopg.Connection[Any]], key_id: str, nonce: str, now: datetime) -> bool:
    """Record a nonce; False when the key ID used it within the window (a replay). One statement in autocommit whose
    commit does not wait for the disk (module docstring); the pooled connection is handed back as it was lent."""
    with single(pool) as connection:
        inserted = connection.execute(INSERT, parameters(key_id, nonce, now)).fetchone()
    return inserted is not None


def purge_nonces(pool: ConnectionPool[psycopg.Connection[Any]], now: datetime) -> int:
    """Delete the rows older than the window; the number of deleted rows."""
    with transaction(pool) as connection:
        return connection.execute("DELETE FROM hub.request_nonce WHERE seen_at < %s", (_cutoff(now),)).rowcount
