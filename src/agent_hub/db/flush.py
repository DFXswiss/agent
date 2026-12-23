"""Whether a transaction's commit waits for the disk (ADR-1191 section 4; V23 and V66 of
docs/platform/hub-call-inventory/).

A synchronous commit returns only once PostgreSQL has flushed the write-ahead log up to its commit record. On a disk
that other writes keep busy - a checkpoint, the buffers the server writes out, any other file of the same disk - one
such flush can take far longer than 100 ms, while the commit itself is done in microseconds: on a work VM with one core
a one-row commit took at most 0.5 ms on the idle disk and up to 205.3 ms while a checkpoint of the same server wrote
(2026-12-23, V23.md). A request that commits synchronously therefore answers only after the disk did.

`later(connection)` lets the current transaction commit without that wait (`synchronous_commit` off for this
transaction only, `set_config` with `is_local`): its changes are visible to every other transaction at once, as with a
synchronous commit, and PostgreSQL's log writer flushes them within three times `wal_writer_delay` (600 ms by default).
A crash of the database inside that span loses the transaction, and never part of it; the log is flushed in its order,
so every later synchronous commit - of this request, of another request or of a job - flushes it first. A write may
take this way only where losing it in such a crash is harmless: where the next request of the same device writes it
again or decides anew from what is on the disk, and no device has acted on it in a way the hub must remember. Each
caller names why (`agent_hub.capacity.starts`, "No wait for the disk"). `now(connection)` takes the wait back for the
rest of the transaction, for a judgement that turned out to order a device to act.

The write log row of a request (`agent_hub.http.writelog`) follows its request: a request whose own transaction
commits without the wait marks it (`agent_hub.audit.recorder.flush_later`), and the first row of its window then
commits the same way, so the request waits for the disk in none of its commits. The write commits before its row: a
crash of the database can keep the write and lose its row, never the reverse. The read log confirms such a first row
when its window ends and appends a lost one again (`agent_hub.http.readlog.ReadLog._confirmed`). What no sweep of the
process covers: when the hub process and the database both crash within about 600 ms, the windows in memory go with
the process, so a lost first row stays lost while its write stays on the disk. The nonce of a signed request commits
without the wait as well (`agent_hub.http.nonces`).
"""

from __future__ import annotations

from typing import Any, LiteralString

import psycopg

from agent_hub.audit import recorder

LATER: LiteralString = "SELECT pg_catalog.set_config('synchronous_commit', 'off', true)"
"""The commit of the current transaction does not wait for the flush of the write-ahead log (module docstring)."""
NOW: LiteralString = "SELECT pg_catalog.set_config('synchronous_commit', 'on', true)"
"""The commit of the current transaction waits for that flush again (module docstring)."""


def later(connection: psycopg.Connection[Any]) -> None:
    """The current transaction of `connection` commits without waiting for the disk, and so does the write log row of
    the request being processed (module docstring); one statement."""
    connection.execute(LATER)
    recorder.flush_later(True)


def now(connection: psycopg.Connection[Any]) -> None:
    """The current transaction of `connection` waits for the disk at its commit again, and so does the write log row
    of the request being processed (module docstring); one statement."""
    connection.execute(NOW)
    recorder.flush_later(False)
