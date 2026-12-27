"""The reads of a `subagent.request` prepared on a warmed connection (`agent_hub.operations.rehearsal`, V33 of the hub
call inventory, ADR-1191)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import psycopg
import pytest

from agent_core.record.connection import parse_connection_string
from agent_hub.db import pool as pool_module
from agent_hub.db.kept import every_list
from agent_hub.models import access
from agent_hub.operations import placement
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations.support import Ops

PREPARED = "SELECT statement, generic_plans, custom_plans FROM pg_prepared_statements"
READS = 25
"""At least so many reads are prepared: those whose planning took a measurable part of the request."""


def planned(connection: psycopg.Connection[Any]) -> dict[str, tuple[int, int]]:
    """The prepared statements of the connection with their uses of the one plan for all values and of plans of their
    own; committed, because a rollback drops them."""
    found = {str(text): (int(one), int(own)) for text, one, own in connection.execute(PREPARED, prepare=False)}
    connection.commit()
    return found


def test_a_warmed_connection_has_the_reads_prepared_and_its_own_settings(migrated_db: HubDatabase) -> None:
    with psycopg.connect(migrated_db.writer_url) as connection:
        pool_module.configure_warm(connection)
        assert connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
        found = planned(connection)
        settings = connection.execute(
            "SELECT current_setting('lock_timeout'), current_setting('statement_timeout'),"
            " current_setting('transaction_read_only'), current_setting('plan_cache_mode')",
            prepare=False,
        ).fetchone()
    assert len(found) >= READS
    assert {own for _one, own in found.values()} == {0}
    assert settings == ("0", "0", "off", "auto")


def test_the_served_hub_has_them_on_every_connection_of_both_lanes(migrated_db: HubDatabase) -> None:
    pool = pool_module.open_served_pool(parse_connection_string(migrated_db.writer_url), timeout=30)
    try:
        assert pool.general is not None
        for own in (pool, pool.general):
            with own.lane(10) as connections:
                assert len(connections) == own.max_size
                assert all(len(planned(connection)) >= READS for connection in connections)
    finally:
        pool.close()


def test_a_request_takes_the_prepared_plans(ops: Ops) -> None:
    """No statement of a `subagent.request` is one of the prepared texts with other parameter types: PostgreSQL would
    plan it anew in the request. And the request runs every one of them, but for reads of the decision among an
    organization's subscriptions (`access.rehearse`): there are none here."""
    _task, parent = ops.session()
    pool = ops.hub.pool
    lent = [pool.getconn() for _ in range(int(pool.get_stats().get("pool_size", 1)))]
    for connection in lent:
        connection.close()
        pool.putconn(connection)
    pool.wait()
    warmed = [pool.getconn() for _ in lent]
    with pool_module.prepared_at_first_use(warmed[0]), every_list():
        access.rehearse(warmed[0], uuid4(), datetime.now(UTC))
    decision = {str(text) for text, _one, _own in warmed[0].execute(PREPARED, prepare=False)}
    warmed[0].rollback()  # drops them again
    for connection in warmed:
        pool_module.configure_warm(connection)
    prepared = {text for text, _uses in planned(warmed[0]).items()}
    for connection in warmed:
        pool.putconn(connection)
    response = ops.register(ops.request(parent, "subagent.request"))
    assert response.status_code == 200, response.text
    used: set[str] = set()
    for connection in [pool.getconn() for _ in lent]:
        others = {query.decode() for query, _types in connection._prepared._counts}
        assert sorted(prepared & others) == []
        # a transaction that rolled back, for example one of the hub's own jobs, has dropped them for its connection
        uses = {text: found for text, found in planned(connection).items() if text in prepared}
        assert {own for _one, own in uses.values()} <= {0}
        used |= {text for text, (one, _own) in uses.items() if one > 1}
        pool.putconn(connection)
    assert used
    assert [text[:200] for text in sorted(prepared - used - decision)] == []


def test_a_failure_leaves_the_connection_usable(
    migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def failing(connection: psycopg.Connection[Any], *_args: Any) -> None:
        connection.execute("SELECT 1 / 0")

    monkeypatch.setattr(placement, "rehearse", failing)
    with caplog.at_level(logging.WARNING, logger="agent_hub.db"), psycopg.connect(migrated_db.writer_url) as connection:
        pool_module.configure_warm(connection)
        assert connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
        assert planned(connection) == {}
    assert [item.getMessage() for item in caplog.records] == [
        "rehearsal of a registration's reads failed: DivisionByZero:22012"
    ]
