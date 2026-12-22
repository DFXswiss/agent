"""The writer pool and the transaction helper (agent_hub.db.pool)."""

from __future__ import annotations

import time
from typing import Any

import psycopg
import pytest
from psycopg_pool import PoolTimeout

from agent_core.record.connection import parse_connection_string
from agent_hub.db import pool as pool_module
from agent_hub.db.pool import GENERAL_POOL_MAX, HubPool, open_pool, transaction
from agent_hub.http import timing
from tests.platform.hub.conftest import HubDatabase

PRINCIPAL = "0190f0f0-0000-7000-8000-000000000001"


def test_pooled_connections_act_as_the_writer_in_utc(migrated_db: HubDatabase) -> None:
    pool = open_pool(parse_connection_string(migrated_db.writer_url), max_size=2)
    try:
        with transaction(pool) as connection:
            row = connection.execute(
                "SELECT current_user, session_user, current_setting('search_path'), current_setting('TimeZone')"
            ).fetchone()
            # Unqualified names resolve in schema hub.
            assert connection.execute("SELECT count(*) FROM principal").fetchone() == (0,)
        assert row == (migrated_db.writer_role, migrated_db.writer_role, "pg_catalog, hub, pg_temp", "UTC")
    finally:
        pool.close()


def test_transaction_commits_or_rolls_back(migrated_db: HubDatabase, owner: psycopg.Connection[Any]) -> None:
    pool = open_pool(parse_connection_string(migrated_db.writer_url))
    try:

        def insert_then_fail() -> None:
            with transaction(pool) as connection:
                connection.execute(
                    "INSERT INTO hub.principal (id, kind, created_at) VALUES (%s, 'user', now())", (PRINCIPAL,)
                )
                raise RuntimeError("abort")

        with pytest.raises(RuntimeError):
            insert_then_fail()
        assert owner.execute("SELECT count(*) FROM hub.principal").fetchone() == (0,)
        with transaction(pool) as connection:
            connection.execute(
                "INSERT INTO hub.principal (id, kind, created_at) VALUES (%s, 'user', now())", (PRINCIPAL,)
            )
        assert owner.execute("SELECT count(*) FROM hub.principal").fetchone() == (1,)
    finally:
        pool.close()


def test_the_writer_cannot_change_the_schema(migrated_db: HubDatabase) -> None:
    pool = open_pool(parse_connection_string(migrated_db.writer_url))
    try:
        with pytest.raises(psycopg.errors.InsufficientPrivilege), transaction(pool) as connection:
            connection.execute("CREATE TABLE hub.extra (id integer)")
        with pytest.raises(psycopg.errors.InsufficientPrivilege), transaction(pool) as connection:
            connection.execute("INSERT INTO hub.schema_version VALUES (2, 'x', %s, now())", ("0" * 64,))
    finally:
        pool.close()


def test_an_unreachable_database_times_out_and_closes_the_pool(migrated_db: HubDatabase) -> None:
    dsn = parse_connection_string(migrated_db.url("t_hub_nobody", "f" * 64))
    with pytest.raises(PoolTimeout):
        open_pool(dsn, timeout=0.5)


def test_a_returned_connection_is_reset(migrated_db: HubDatabase) -> None:
    pool = open_pool(parse_connection_string(migrated_db.writer_url), max_size=1)
    try:
        with pool.connection() as connection:
            connection.execute("SET search_path = public")
            connection.execute("SET TIME ZONE 'Europe/Zurich'")
            connection.commit()
        with pool.connection() as connection:
            row = connection.execute("SELECT current_setting('search_path'), current_setting('TimeZone')").fetchone()
        assert row == ("pg_catalog, hub, pg_temp", "UTC")
    finally:
        pool.close()


def test_a_general_connection_goes_back_to_the_general_pool(migrated_db: HubDatabase) -> None:
    """The served hub's pool has two lanes (`HubPool.general`): the device calls borrow from the pool itself, every
    other borrower from its general pool. While device work holds every device connection, other work gets a
    connection at once, and each connection goes back to the pool that lent it; `close` closes both."""
    pool = open_pool(parse_connection_string(migrated_db.writer_url), max_size=1, general_size=1, timeout=0.5)
    assert isinstance(pool, HubPool)
    found = pool.general
    assert found is not None
    general: HubPool = found
    device = timing.Owner("POST", "/v1/device/outbox")
    browser = timing.Owner("GET", "/v1/orgs/{org}/pulls/open-counts")
    try:
        token = timing.CURRENT.set(device)
        try:
            held = pool.getconn()
            assert getattr(held, "_pool", None) is pool
            with pytest.raises(PoolTimeout):  # the device lane is full: device work waits, as before
                pool.getconn(timeout=0.05)
        finally:
            timing.CURRENT.reset(token)
        token = timing.CURRENT.set(browser)
        try:
            with pool.connection(timeout=0.5) as connection:  # not behind the device work
                assert getattr(connection, "_pool", None) is general
                assert connection.execute("SELECT 1").fetchone() == (1,)
        finally:
            timing.CURRENT.reset(token)
        with timing.attributed("test.job"), transaction(pool) as connection:  # a job borrows from the general pool
            assert getattr(connection, "_pool", None) is general
        with general.connection(timeout=0.5):  # given back to the general pool: its one connection lends again
            pass
        pool.putconn(held)
        token = timing.CURRENT.set(device)
        try:
            with pool.connection(timeout=0.5) as connection:  # and the device connection to the device pool
                assert getattr(connection, "_pool", None) is pool
        finally:
            timing.CURRENT.reset(token)
    finally:
        pool.close()
    assert pool.closed
    assert general.closed
    assert pool.general is None


def test_a_general_connection_given_back_after_the_close_is_closed(migrated_db: HubDatabase) -> None:
    """Work still running at the hub's stop gives its general connection back after `close` began: it reaches the
    general pool that lent it, which closes it, as a pool without lanes does - no error hides the work's result."""
    pool = open_pool(parse_connection_string(migrated_db.writer_url), max_size=1, general_size=1, timeout=0.5)
    assert isinstance(pool, HubPool)
    with timing.attributed("test.job"):
        late = pool.getconn()
    pool.close()
    pool.putconn(late)
    assert late.closed


def test_a_pool_without_a_general_pool_lends_to_everyone(migrated_db: HubDatabase) -> None:
    pool = open_pool(parse_connection_string(migrated_db.writer_url), max_size=1)
    try:
        assert isinstance(pool, HubPool)
        assert pool.general is None
        with timing.attributed("test.job"), pool.connection() as connection:
            assert getattr(connection, "_pool", None) is pool
    finally:
        pool.close()


def test_a_general_pool_that_does_not_open_closes_the_device_pool(
    migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[HubPool] = []
    real = pool_module._open

    def first_only(*args: Any, **kwargs: Any) -> HubPool:
        if opened:
            raise PoolTimeout("no connection")
        opened.append(real(*args, **kwargs))
        return opened[0]

    monkeypatch.setattr(pool_module, "_open", first_only)
    with pytest.raises(PoolTimeout):
        open_pool(parse_connection_string(migrated_db.writer_url), max_size=1, general_size=1)
    assert opened[0].closed


def test_the_warm_up_passes_a_locked_table_without_waiting(
    migrated_db: HubDatabase, owner: psycopg.Connection[Any]
) -> None:
    """A table held `ACCESS EXCLUSIVE` (as by `VACUUM FULL`) does not hold the warm-up: the connection opens and is
    lent at once, idle and with the hub's `lock_timeout`, and the table is left cold (`WARM_LOCK_TIMEOUT`)."""
    with owner.transaction():
        owner.execute("LOCK TABLE hub.principal IN ACCESS EXCLUSIVE MODE")
        begun = time.perf_counter()
        pool = pool_module._open(
            parse_connection_string(migrated_db.writer_url), min_size=1, max_size=1, timeout=5.0, name="t", warm=True
        )
        try:
            opened = time.perf_counter() - begun
            with timing.attributed("test.job"), pool.connection(timeout=1.0) as connection:
                assert connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
                setting = connection.execute("SELECT current_setting('lock_timeout')").fetchone()
        finally:
            pool.close()
    assert opened < 2.0
    assert setting == ("0",)


def test_a_served_general_lane_that_does_not_open_closes_the_device_lane(
    migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[HubPool] = []
    real = pool_module._open

    def first_only(*args: Any, **kwargs: Any) -> HubPool:
        if opened:
            raise PoolTimeout("no connection")
        opened.append(real(*args, **kwargs))
        return opened[0]

    monkeypatch.setattr(pool_module, "_open", first_only)
    with pytest.raises(PoolTimeout):
        pool_module.open_served_pool(parse_connection_string(migrated_db.writer_url))
    assert opened[0].closed


def test_the_general_pool_of_the_served_hub_is_bounded() -> None:
    """At most 10 connections beyond the device pool per hub deployment (owner decision of 2026-12-18): one hub
    process, its pool of 10 and its general pool of `GENERAL_POOL_MAX`."""
    assert GENERAL_POOL_MAX == 10


def test_the_served_device_lane_is_open_and_warm_before_the_hub_serves(migrated_db: HubDatabase) -> None:
    """The device lane opens all of its connections at once, each warmed (`configure_warm`), and lends them idle with
    the writer's settings; the general lane stays bounded by `GENERAL_POOL_MAX` (V1, ADR-1191)."""
    warmed: list[int] = []
    real = pool_module.configure_warm

    def counting(connection: psycopg.Connection[Any]) -> None:
        real(connection)
        warmed.append(connection.info.backend_pid)

    pool = None
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(pool_module, "configure_warm", counting)
            pool = pool_module.open_served_pool(parse_connection_string(migrated_db.writer_url))
        assert isinstance(pool, HubPool)
        assert pool.get_stats()["pool_size"] == pool_module.DEVICE_POOL_MAX == 10
        assert len(set(warmed)) == pool_module.DEVICE_POOL_MAX
        assert pool.general is not None
        assert pool.general.max_size == GENERAL_POOL_MAX
        token = timing.CURRENT.set(timing.Owner("POST", "/v1/device/state"))
        try:
            with pool.connection() as connection:
                assert getattr(connection, "_pool", None) is pool
                assert connection.info.backend_pid in warmed
                assert connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
                row = connection.execute("SELECT current_user, current_setting('search_path')").fetchone()
        finally:
            timing.CURRENT.reset(token)
        assert row == (migrated_db.writer_role, "pg_catalog, hub, pg_temp")
    finally:
        if pool is not None:
            pool.close()
