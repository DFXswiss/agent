"""The nonce replay store of the signature gate (03-api.md section 1, 02-data-model.md section 2.1 `request_nonce`).

A nonce is accepted once per key ID within the replay window of 600 s (the time window of 120 s refuses anything
older). Rows older than the window are deleted on every insert (legacy rule) and by the purge job (`http/jobs.py`),
without a copy: nothing reads a nonce outside the window (owner's decision B of 2026-12-14, migration
`20261214164822_narrow_archives` dropped the copy trigger); `hub.request_nonce_removed` keeps the nonces archived
before, which the replay check never reads.

The transaction of a nonce commits without waiting for the flush of its WAL record (`unflushed`, ADR-1191: the flush
was the one wait on the disk of a signed read that writes nothing else - a read whose read-log key already has its
audit row (`agent_hub.http.readlog`) - and the first of two of every signed write, 10 ms of a median request of 24 ms
on a disk whose flush takes 10 ms). The row is visible to every other transaction at its commit as before, so a replay
is refused as before. Only its durability across a crash of the database server waits: the WAL writer flushes it within
`wal_writer_delay` (three times that at most), and the synchronous commit of every later transaction that writes - the
route of a signed write request among them - flushes it first, since the WAL is flushed in order. A nonce lost that way
belongs to a request that wrote nothing, answered within that moment before the crash; the time window accepts its
signed time only within 120 s of the hub's clock, so it could be replayed at most until 120 s after that signed time,
at most 240 s after the request was accepted.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.db.pool import transaction

NONCE_WINDOW_SECONDS = 600
UNFLUSHED = "SET LOCAL synchronous_commit TO off"
"""The commit of the transaction it runs in does not wait for the flush of its WAL record (module docstring)."""


def _cutoff(now: datetime) -> datetime:
    return now - timedelta(seconds=NONCE_WINDOW_SECONDS)


def unflushed(connection: psycopg.Connection[Any]) -> None:
    """The open transaction of `connection` commits without waiting for its WAL flush (`UNFLUSHED`); the setting ends
    with the transaction."""
    connection.execute(UNFLUSHED)


def insert_nonce(pool: ConnectionPool[psycopg.Connection[Any]], key_id: str, nonce: str, now: datetime) -> bool:
    """Record a nonce; False when the key ID used it within the window (a replay). Its commit waits for no WAL flush
    (module docstring)."""
    with transaction(pool) as connection:
        unflushed(connection)
        connection.execute("DELETE FROM hub.request_nonce WHERE seen_at < %s", (_cutoff(now),))
        inserted = connection.execute(
            "INSERT INTO hub.request_nonce (key_id, nonce, seen_at) VALUES (%s, %s, %s)"
            " ON CONFLICT (key_id, nonce) DO NOTHING RETURNING 1",
            (key_id, nonce, now),
        ).fetchone()
    return inserted is not None


def purge_nonces(pool: ConnectionPool[psycopg.Connection[Any]], now: datetime) -> int:
    """Delete the rows older than the window; the number of deleted rows."""
    with transaction(pool) as connection:
        return connection.execute("DELETE FROM hub.request_nonce WHERE seen_at < %s", (_cutoff(now),)).rowcount
