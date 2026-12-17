"""U-HUB-gate (ADR-1191 section 4, `agent_hub.http.nonces`, "No wait for the disk"): the nonce of a signed request is
recorded in a transaction whose commit does not wait for the flush of the write-ahead log (`synchronous_commit` off
for that transaction only), so no request waits for the disk before its work; the replay check is unchanged, and a
later synchronous commit carries the nonce to the disk."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.db.pool import transaction
from agent_hub.http import nonces
from tests.platform.hub.conftest import FixedClock

KEY = "device.0123456789abcdef0123456789abcdef"


def setting(connection: psycopg.Connection[Any]) -> str:
    row = connection.execute("SELECT pg_catalog.current_setting('synchronous_commit')").fetchone()
    assert row is not None
    return str(row[0])


def test_the_nonce_commits_without_waiting_for_the_disk(
    hub_pool: ConnectionPool[psycopg.Connection[Any]], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The setting the nonce's transaction commits with: read right before its commit, after its statements."""
    seen: list[str] = []

    @contextmanager
    def watched(pool: ConnectionPool[psycopg.Connection[Any]]) -> Iterator[psycopg.Connection[Any]]:
        with transaction(pool) as connection:
            yield connection
            seen.append(setting(connection))

    monkeypatch.setattr(nonces, "transaction", watched)
    assert nonces.insert_nonce(hub_pool, KEY, "n1", clock())
    assert seen == ["off"]
    # the replay check is the same: the nonce is visible at once, the second use is refused
    assert not nonces.insert_nonce(hub_pool, KEY, "n1", clock())
    assert seen == ["off", "off"]


def test_the_setting_ends_with_the_nonces_transaction(writer: psycopg.Connection[Any], clock: FixedClock) -> None:
    """`set_config(..., true)`: only the nonce's transaction commits asynchronously; the connection's next
    transaction (another request's work on the same pooled connection) commits synchronously again."""
    assert setting(writer) == "on"
    with writer.transaction():
        assert writer.execute(nonces.INSERT, (KEY, "n2", clock())).fetchone() == (1,)
        assert setting(writer) == "off"
    assert setting(writer) == "on"
    with writer.transaction():
        assert writer.execute(nonces.INSERT, (KEY, "n2", clock())).fetchone() is None  # a replay inserts nothing
    assert setting(writer) == "on"


def test_a_later_synchronous_commit_puts_the_nonce_on_the_disk(
    hub_pool: ConnectionPool[psycopg.Connection[Any]], writer: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """The write a signed request makes commits synchronously after its nonce: PostgreSQL flushes the log up to that
    later commit, so the nonce's commit record is on the disk before the write's answer leaves."""
    assert nonces.insert_nonce(hub_pool, KEY, "n3", clock())
    [(written,)] = writer.execute("SELECT pg_catalog.pg_current_wal_insert_lsn()").fetchall()
    with writer.transaction():  # a synchronous commit of another transaction, as a request's own write
        writer.execute(
            "INSERT INTO hub.request_nonce (key_id, nonce, seen_at) VALUES (%s, %s, %s)", (KEY, "n4", clock())
        )
    [(flushed,)] = writer.execute(
        "SELECT pg_catalog.pg_current_wal_flush_lsn() >= %s::pg_lsn", (str(written),)
    ).fetchall()
    assert flushed is True
