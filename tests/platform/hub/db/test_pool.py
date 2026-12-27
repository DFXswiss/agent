"""The writer pool and the transaction helper (agent_hub.db.pool)."""

from __future__ import annotations

import re
import time
from typing import Any, LiteralString

import psycopg
import pytest
from psycopg import sql
from psycopg_pool import PoolTimeout

from agent_core.record.connection import parse_connection_string
from agent_hub.db import pool as pool_module
from agent_hub.db.opener import Opener
from agent_hub.db.pool import GENERAL_POOL_MAX, HubPool, open_pool, single, transaction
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


def _count_resets(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The settings the pool sends for returned connections (`reset`) from now on."""
    sent: list[str] = []
    session = pool_module._session

    def counted(connection: psycopg.Connection[Any], query: LiteralString) -> None:
        sent.append(query)
        session(connection, query)

    monkeypatch.setattr(pool_module, "_session", counted)
    return sent


def test_a_connection_left_unchanged_is_lent_again_at_once_without_a_reset(
    migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191: a request that changes no setting pays neither the round trip nor a thread of the pool for its
    connection; the next borrower still finds the settings of the hub."""
    pool = open_pool(parse_connection_string(migrated_db.writer_url), max_size=1)
    try:
        sent = _count_resets(monkeypatch)
        for _ in range(3):
            with single(pool) as connection:
                assert connection.autocommit
                assert connection.execute("SELECT 1").fetchone() == (1,)
                assert connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
            assert pool.get_stats()["pool_available"] == 1  # back before the borrower goes on
        assert sent == []
        with pool.connection() as connection:
            assert not connection.autocommit
            row = connection.execute(
                "SELECT current_user, current_setting('search_path'), current_setting('TimeZone')"
            ).fetchone()
        assert row == (migrated_db.writer_role, "pg_catalog, hub, pg_temp", "UTC")
    finally:
        pool.close()


SETTINGS = (
    "SELECT current_user, current_setting('search_path'), current_setting('TimeZone'), current_setting('lock_timeout'),"
    " current_setting('jit')"
)
LENDINGS = 2000


def test_transactions_that_change_no_session_setting_cost_no_reset(
    migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191: the transactions of the hub change settings for themselves alone, so none of `LENDINGS` of them is
    followed by a `RESET ALL` in a thread of the pool, and each connection is back before its borrower goes on. Before,
    every one of them was."""
    pool = open_pool(parse_connection_string(migrated_db.writer_url), max_size=1)
    try:
        with pool.connection() as connection:
            before = connection.execute(SETTINGS).fetchone()
        sent = _count_resets(monkeypatch)
        for number in range(LENDINGS):
            with transaction(pool) as connection:
                if number % 2:
                    connection.execute("SET LOCAL jit = off; SET LOCAL lock_timeout = '10ms'")
                else:
                    connection.execute("SELECT pg_catalog.set_config('lock_timeout', %s, true)", ("10ms",))
                connection.execute("SELECT 1")
            assert pool.get_stats()["pool_available"] == 1
        with pytest.raises(psycopg.errors.DivisionByZero), transaction(pool) as connection:
            connection.execute("SELECT 1 / 0")
        assert sent == []
        with pool.connection() as connection:
            assert connection.execute(SETTINGS).fetchone() == before
    finally:
        pool.close()


@pytest.mark.parametrize(
    "change",
    [
        "SET search_path = public",
        "set lock_timeout = 5",
        "SELECT 1; SET jit = off",
        "SELECT set_config('lock_timeout', '5', false)",
        "SELECT set_config('jit', 'off', true), set_config('lock_timeout', '5', false)",
        "RESET search_path",
        "DO $$ BEGIN PERFORM set_config('lock_timeout', '5', false); END $$",
        "/* why */ SET lock_timeout = 5",
    ],
)
def test_a_changed_setting_never_reaches_the_next_borrower(
    migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, change: LiteralString
) -> None:
    """The reset runs once, after the borrower that changed the session, and not after the next one."""
    pool = open_pool(parse_connection_string(migrated_db.writer_url), max_size=1)
    try:
        with pool.connection() as connection:
            before = connection.execute(SETTINGS).fetchone()
        sent = _count_resets(monkeypatch)
        with pool.connection() as connection:
            connection.execute(change, prepare=False)
        for _ in range(2):
            with pool.connection() as connection:
                assert connection.execute(SETTINGS).fetchone() == before
        assert len(sent) == 1
    finally:
        pool.close()


def test_a_borrower_that_leaves_autocommit_on_hands_back_a_usual_connection(migrated_db: HubDatabase) -> None:
    pool = open_pool(parse_connection_string(migrated_db.writer_url), max_size=1)
    try:
        with pool.connection() as connection:
            connection.autocommit = True
            connection.execute("SELECT 1")
        with pool.connection() as connection:
            assert not connection.autocommit
    finally:
        pool.close()


@pytest.mark.parametrize(
    ("statement", "changes"),
    [
        ("SELECT 1", False),
        ("UPDATE hub.task SET state = 'idle'", False),
        ("SET LOCAL jit = off; SET LOCAL enable_sort TO DEFAULT", False),
        ("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ", False),
        ("SET CONSTRAINTS hub.task_rank_unique DEFERRED", False),
        ("SELECT pg_catalog.set_config('synchronous_commit', 'off', true) OFFSET 0", False),
        ("SELECT 'a; SET jit = off'", False),
        ("SET SESSION jit = off", True),
        ("SET ROLE other", True),
        ("SELECT set_config('jit', 'off', %s)", True),
        ("DISCARD ALL", True),
        ("CALL hub.something()", True),
        (sql.SQL("SET LOCAL lock_timeout = {}").format(sql.Literal("1s")), False),
        (sql.SQL("SET lock_timeout = {}").format(sql.Literal("1s")), True),
    ],
)
def test_which_statements_can_change_the_session(statement: Any, changes: bool) -> None:
    assert timing.changes_session(statement) is changes


def test_no_function_of_the_schema_changes_the_session(owner: psycopg.Connection[Any]) -> None:
    """The pool does not look into a function a statement calls (`timing.changes_session`): none of the schema `hub`
    changes a setting beyond its transaction. A function that must needs a reset of its own."""
    found = owner.execute(
        "SELECT p.proname, p.prosrc FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace"
        " WHERE n.nspname = 'hub' AND p.prokind IN ('f', 'p')"
    ).fetchall()
    assert found
    calls = [(name, args) for name, body in found for args in re.findall(r"set_config\s*\(([^;]*)\)", body, re.I)]
    assert calls
    assert [name for name, args in calls if not re.search(r",\s*true\s*$", args, re.I)] == []
    plain = re.compile(r"(?:^|;|\bBEGIN|\bTHEN|\bELSE|\bLOOP)\s*(?:SET\s+(?!LOCAL\b)\w+[\w.]*\s*(?:=|TO)|RESET\s)", re.I)
    assert [name for name, body in found if plain.search(re.sub(r"--[^\n]*", "", body))] == []


def test_a_failed_single_statement_leaves_a_usual_connection_and_a_broken_one_is_replaced(
    migrated_db: HubDatabase,
) -> None:
    pool = open_pool(parse_connection_string(migrated_db.writer_url), max_size=1)
    try:
        with pytest.raises(psycopg.errors.DivisionByZero), single(pool) as connection:
            connection.execute("SELECT 1 / 0")
        with pool.connection() as connection:
            assert not connection.autocommit
            assert connection.execute("SHOW search_path").fetchone() == ("pg_catalog, hub, pg_temp",)
        with pytest.raises(psycopg.OperationalError), single(pool) as connection:
            connection.execute("SELECT pg_terminate_backend(pg_backend_pid())")
        with single(pool) as connection:
            assert connection.execute("SELECT 1").fetchone() == (1,)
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
        opener = Opener(warm=pool_module.configure_warm, cold=pool_module.configure)
        opener.start()
        pool = pool_module._open(
            parse_connection_string(migrated_db.writer_url),
            min_size=1,
            max_size=1,
            timeout=5.0,
            name="t",
            opener=opener,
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


def test_the_general_pool_of_the_served_hub_is_bounded() -> None:
    """At most 10 connections beyond the device pool per hub deployment (owner decision of 2026-12-18): one hub
    process, its pool of 10 and its general pool of `GENERAL_POOL_MAX`."""
    assert GENERAL_POOL_MAX == 10
    assert pool_module.DEVICE_POOL_MAX == 10


def test_both_served_lanes_open_all_their_connections_warm(
    migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """V1 (#1894) and V7 (#2161): both lanes of the served hub hold all of their connections before the hub serves -
    `DEVICE_POOL_MAX` in the device lane, `GENERAL_POOL_MAX` in the general lane - each with the hub's tables planned
    once (`WARM`), and lend them idle, outside a transaction and with the hub's settings (no `lock_timeout` left over);
    each lane lends to its own borrowers."""
    sent: list[str] = []
    real = pool_module._session

    def recorded(connection: psycopg.Connection[Any], query: Any) -> None:
        sent.append(str(query))
        real(connection, query)

    monkeypatch.setattr(pool_module, "_session", recorded)
    pool = pool_module.open_served_pool(parse_connection_string(migrated_db.writer_url), timeout=10)
    try:
        assert isinstance(pool, HubPool)
        general = pool.general
        assert general is not None
        assert (general.min_size, general.max_size) == (GENERAL_POOL_MAX, GENERAL_POOL_MAX)
        assert general.get_stats()["pool_size"] == GENERAL_POOL_MAX
        assert (pool.min_size, pool.max_size) == (pool_module.DEVICE_POOL_MAX, pool_module.DEVICE_POOL_MAX)
        assert pool.get_stats()["pool_size"] == pool_module.DEVICE_POOL_MAX
        assert sent.count(pool_module.WARM) == GENERAL_POOL_MAX + pool_module.DEVICE_POOL_MAX
        with timing.attributed("test.job"), pool.connection() as connection:
            assert getattr(connection, "_pool", None) is general
            assert connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
            assert connection.execute("SHOW lock_timeout").fetchone() == ("0",)
            assert connection.execute("SHOW search_path").fetchone() == ("pg_catalog, hub, pg_temp",)
        token = timing.CURRENT.set(timing.Owner("POST", "/v1/device/state"))
        try:
            with pool.connection() as connection:
                assert getattr(connection, "_pool", None) is pool
                assert connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
                row = connection.execute("SELECT current_user, current_setting('lock_timeout')").fetchone()
        finally:
            timing.CURRENT.reset(token)
        assert row == (migrated_db.writer_role, "0")
    finally:
        pool.close()


def test_only_the_device_lane_keeps_more_prepared_statements(migrated_db: HubDatabase) -> None:
    """V1: every connection of the device lane keeps `PREPARED_MAX` prepared statements, also one the pool opened later
    in place of a broken one; the general lane keeps psycopg's own number."""
    pool = pool_module.open_served_pool(parse_connection_string(migrated_db.writer_url), timeout=10)
    try:
        general = pool.general
        assert general is not None
        with pool.lane(10) as connections:
            assert [connection.prepared_max for connection in connections] == [500] * pool_module.DEVICE_POOL_MAX
            connections[0].close()  # broken while it was lent: the pool opens another one
        pool.wait(timeout=30)
        with pool.lane(10) as connections:
            assert [connection.prepared_max for connection in connections] == [500] * pool_module.DEVICE_POOL_MAX
        with general.lane(10) as connections:
            assert [connection.prepared_max for connection in connections] == [100] * GENERAL_POOL_MAX
    finally:
        pool.close()


def test_statements_are_prepared_at_their_first_use_inside_the_block_alone(migrated_db: HubDatabase) -> None:
    """`prepared_at_first_use`: psycopg prepares each statement at its first use inside the block and at its sixth
    outside of it, also after a block that raised."""
    names = "SELECT statement FROM pg_prepared_statements ORDER BY statement"
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as connection:
        usual = connection.prepare_threshold
        assert usual == 5
        with pool_module.prepared_at_first_use(connection):
            connection.execute("SELECT 1")
        connection.execute("SELECT 2")
        assert connection.execute(names, prepare=False).fetchall() == [("SELECT 1",)]
        with pytest.raises(psycopg.errors.DivisionByZero), pool_module.prepared_at_first_use(connection):
            connection.execute("SELECT 1 / 0")
        assert connection.prepare_threshold == usual


def test_a_served_general_lane_that_does_not_open_closes_the_device_lane(
    migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`open_served_pool`: when the general lane does not open, the device lane it opened first is closed and the
    error reaches the caller (the hub does not start with half a pool)."""
    opened: list[HubPool] = []
    real = pool_module._open

    def first_only(*args: Any, **kwargs: Any) -> HubPool:
        if opened:
            raise PoolTimeout("no connection")
        opened.append(real(*args, **kwargs))
        return opened[0]

    monkeypatch.setattr(pool_module, "_open", first_only)
    with pytest.raises(PoolTimeout):
        pool_module.open_served_pool(parse_connection_string(migrated_db.writer_url), timeout=10)
    assert len(opened) == 1
    assert opened[0].closed


def test_the_warm_up_plans_every_hub_table_in_statements_of_its_batch(
    migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The warm-up of a connection runs one part per `WARM_BATCH` tables of the schema `hub` (`warm_part`), so no
    statement plans all of them at once (ADR-1191: one over all of them took 100.3 and 101.0 ms on one CPU); together
    the parts lock every table of `hub` once for planning, and the connection stays idle with the hub's settings."""
    sent: list[str] = []
    real = pool_module._session

    def recorded(connection: psycopg.Connection[Any], query: Any) -> None:
        sent.append(str(query))
        real(connection, query)

    monkeypatch.setattr(pool_module, "_session", recorded)
    with psycopg.connect(migrated_db.writer_url) as connection:
        pool_module.configure_warm(connection)
        [(tables,)] = connection.execute(pool_module.WARM_COUNT).fetchall()
        connection.rollback()
        assert connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
        assert connection.execute("SHOW lock_timeout").fetchone() == ("0",)
    parts = [query for query in sent if query.startswith("DO $warm$")]
    assert tables > pool_module.WARM_BATCH
    assert parts == [pool_module.warm_part(offset) for offset in range(0, tables, pool_module.WARM_BATCH)]


def test_the_warm_up_leaves_a_locked_table_cold_instead_of_waiting(migrated_db: HubDatabase) -> None:
    """`WARM` waits at most `WARM_LOCK_TIMEOUT` for the lock of one table: while another transaction holds an
    `ACCESS EXCLUSIVE` lock on a hub table, a new connection of the warm lane still opens, without an error."""
    with psycopg.connect(migrated_db.owner_url, autocommit=False) as holder:
        holder.execute("LOCK TABLE hub.task IN ACCESS EXCLUSIVE MODE")
        with psycopg.connect(migrated_db.writer_url) as connection:
            pool_module.configure_warm(connection)
            assert connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
        holder.rollback()


def test_the_served_pool_rehearses_once_for_both_lanes_before_it_serves(migrated_db: HubDatabase) -> None:
    """`open_served_pool` with `rehearse` (ADR-2721): of all connections of both lanes exactly one runs the work, idle
    and with the hub's settings, before the pool is given to the hub."""
    seen: list[tuple[str, ...]] = []

    def work(connection: psycopg.Connection[Any]) -> None:
        assert connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
        with connection.transaction():
            row = connection.execute("SELECT current_user::text, current_setting('search_path')").fetchone()
        assert row is not None
        seen.append(tuple(row))

    pool = pool_module.open_served_pool(parse_connection_string(migrated_db.writer_url), timeout=10, rehearse=work)
    try:
        assert seen == [(migrated_db.writer_role, "pg_catalog, hub, pg_temp")]
    finally:
        pool.close()


def _restarted(migrated_db: HubDatabase) -> None:
    """What the hub sees of a restart of the database: every connection of it broke."""
    with migrated_db.admin() as admin:
        admin.execute(
            "SELECT pg_terminate_backend(pid, 10000) FROM pg_stat_activity WHERE usename = %s",
            (migrated_db.writer_role,),
        )  # each answer comes once the backend is gone


def test_no_borrower_waits_for_the_rehearsal_after_a_restart_under_a_running_hub(
    migrated_db: HubDatabase,
) -> None:
    """The connections of both lanes opened after the hub serves are lent without the work: it runs no second time."""
    calls: list[int] = []
    pool = pool_module.open_served_pool(
        parse_connection_string(migrated_db.writer_url), timeout=10, rehearse=lambda _: calls.append(1)
    )
    try:
        _restarted(migrated_db)
        for owner in (timing.Owner("GET", "/v1/me"), timing.Owner("GET", "/v1/device/state")):
            token = timing.CURRENT.set(owner)
            try:
                with pool.connection() as connection:
                    assert connection.execute("SELECT 1").fetchone() == (1,)
            finally:
                timing.CURRENT.reset(token)
        assert calls == [1]
    finally:
        pool.close()


def test_a_borrower_that_meets_only_broken_connections_pauses_after_none_of_them(
    migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """psycopg_pool's own check pauses the borrower one second after the first broken connection and twice as long
    after each further one; the hub's pool gives every one back at once and lends the first new one. The served hub's
    borrowers meet one only until its opener found it (`test_opener.py`), so this is a pool without one."""
    pool = open_pool(parse_connection_string(migrated_db.writer_url), min_size=5, max_size=5)
    checked: list[bool] = []
    check = pool_module.check

    def counted(connection: psycopg.Connection[Any]) -> None:
        checked.append(False)
        check(connection)
        checked[-1] = True

    try:
        _restarted(migrated_db)
        monkeypatch.setattr(pool_module, "check", counted)
        begun = time.monotonic()
        with pool.connection() as connection:
            assert connection.execute("SELECT 1").fetchone() == (1,)
        assert time.monotonic() - begun < 10  # the pauses of three broken connections alone take seven seconds
        assert checked.count(False) >= 3
        assert checked[-1]
        assert pool.get_stats()["pool_size"] == 5
    finally:
        pool.close()


def test_a_rehearsal_that_fails_never_keeps_the_hub_from_opening(
    migrated_db: HubDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    """An error of the work is logged and the connection is lent idle; a connection that broke is given up, and the
    next connection rehearses."""

    def fail(connection: psycopg.Connection[Any]) -> None:
        connection.execute("SELECT 1 / 0")

    prepare = pool_module.Rehearsed(fail)
    with psycopg.connect(migrated_db.writer_url) as connection:
        prepare(connection)
        assert connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
        assert connection.execute("SELECT 1").fetchone() == (1,)
    assert "rehearsal of the reads before the hub serves failed" in caplog.text
    calls: list[int] = []

    def lose(connection: psycopg.Connection[Any]) -> None:
        calls.append(1)
        if len(calls) == 1:
            connection.close()
            raise psycopg.OperationalError("the connection broke")

    prepare = pool_module.Rehearsed(lose)
    with psycopg.connect(migrated_db.writer_url) as connection, pytest.raises(psycopg.OperationalError):
        prepare(connection)
    assert not prepare.done
    with psycopg.connect(migrated_db.writer_url) as connection:
        prepare(connection)
    assert len(calls) == 2
