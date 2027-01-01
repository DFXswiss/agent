"""U-HUB-audit (timing, rule E-87, ADR-1191 sections 2 and 6): a pass of the read log's sweeper over the reads that
waited for their place in the audit chain (`agent_hub.audit.readwait.chain`, ADR-063 section 3 amendment of 2026-12-18)
holds the global audit lock for less than the maximum, and every statement of the module answers within the maximum
each, beside a long table of reads already chained (`CHAINED`) and a long chain (`ROWS`). Every chain writer waits while
a pass holds the lock, so the pass's whole transaction is measured, not only its statements; a pass appends at most
`readwait.BATCH` rows. The reads of the waiting rows read only those rows by an index (the partial index
`audit_read_wait_open`, or the unique index of `chained_seq` by `chained_seq IS NULL`, as the planner chooses), which
the plan checks assert, so their time does not grow with the chained rows, which the table keeps (E-66).

The chain's rows are stand-ins written by SQL as in `tests/platform/hub/audit_api/test_verify_timing.py`; the waiting
rows are valid `read.me` rows, which a pass appends to the chain after them."""

from __future__ import annotations

import time
from collections.abc import Callable
from functools import partial
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.audit import readwait
from agent_hub.audit.chain import AuditRow, append_audits
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.http import maximum
from tests.platform.hub import statement_budget
from tests.platform.hub.audit_api.test_verify_timing import _CHAIN, assert_bounded_status_plan
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.quiet import quiet

Pool = ConnectionPool[psycopg.Connection[Any]]
BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call within the maximum, each single one."""
TRIES = 20
ROWS = 2_000_000
"""Stand-in rows of the audit chain."""
CHAINED = 2_000_000
"""Rows of `hub.audit_read_wait` already chained, which every pass must not read."""
PASSES = 5
WAITING = PASSES * readwait.BATCH
"""Rows that wait: `PASSES` full passes, at least one full batch of `readwait.FOUND_BATCH` ids for `_FOUND`."""
SEEDED = ("hub.audit", "hub.audit_read_wait")

_HEAD = "SELECT seq, hash FROM hub.audit ORDER BY seq DESC LIMIT 1"
_SEED_WAIT = """
INSERT INTO hub.audit_read_wait (at, actor_kind, action, result, detail, chained_seq)
SELECT %(at)s + i * interval '1 millisecond', 'hub',
  CASE WHEN i <= %(chained)s THEN 'read.org.audit' ELSE 'read.me' END, 'ok', '{}'::jsonb,
  CASE WHEN i <= %(chained)s THEN i END
FROM generate_series(1, %(count)s) i
"""


def _seed(pool: Pool) -> None:
    """`ROWS` stand-ins after the chain's head, `CHAINED` chained and `WAITING` waiting rows of reads."""
    with pool.connection() as connection, connection.transaction():
        append_audits(connection, [AuditRow(at=FIXED_NOW, actor_kind="hub", action="read.me", result="ok")])
        found = connection.execute("SELECT seq, hash, at FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
        assert found is not None
        head, digest, at = int(found[0]), str(found[1]), found[2]
        connection.execute(_CHAIN, {"head": head, "hash": digest, "at": at, "org": None, "count": ROWS})
        connection.execute(_SEED_WAIT, {"at": FIXED_NOW, "chained": CHAINED, "count": CHAINED + WAITING})


def _slowest(call: Callable[[], object]) -> float:
    """The slowest of `TRIES` calls, each measured on its own (ADR-1191 section 2: every single call, no percentile)."""
    slowest = 0.0
    for _ in range(TRIES):
        started = time.perf_counter()
        call()
        slowest = max(slowest, time.perf_counter() - started)
    return slowest


def _store(pool: Pool, row: AuditRow) -> int:
    """`readwait.store` in a transaction of its own, as the read's own transaction stores and commits it."""
    with transaction(pool) as connection:
        return readwait.store(connection, row)


def _rows(connection: psycopg.Connection[Any], query: str, params: Any) -> list[Any]:
    return connection.execute(query, params).fetchall()


def _plan(connection: psycopg.Connection[Any], query: str, params: Any = None) -> str:
    return "\n".join(str(row[0]) for row in connection.execute(f"EXPLAIN {query}", params))


@pytest.fixture
def seeded(hub_pool: Pool, migrated_db: HubDatabase) -> Pool:
    """The scene of the module docstring, seeded before the test's call as marked fixture setup
    (`tests/platform/hub/statement_budget.py`): its bulk inserts are the test's own SQL, reported with the test."""
    with statement_budget.fixture_setup("seeded"):
        _seed(hub_pool)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    return hub_pool


@pytest.mark.timing
def test_a_pass_of_the_waiting_reads_holds_the_audit_lock_below_the_maximum(seeded: Pool) -> None:
    hub_pool = seeded
    every = readwait._params(readwait.BATCH, readwait.UNBOUNDED)
    figures: dict[str, float] = {}
    with hub_pool.connection() as connection:
        connection.autocommit = True
        for name, query, params in (
            ("_WAITING", readwait._WAITING, every),
            ("_OPEN", readwait._OPEN, every),
            ("_NEWEST", readwait._NEWEST, None),
            ("_STATUS", readwait._STATUS, (readwait.STATUS_LIMIT + 1,)),
        ):
            # the waiting rows only, never the chained ones: the partial index, or the unique index of `chained_seq`
            # by `chained_seq IS NULL`, as the planner chooses at this size; never a scan of the table
            plan = _plan(connection, query, params)
            assert "Seq Scan" not in plan, (name, plan)
            assert "audit_read_wait_open" in plan or "Index Cond: (chained_seq IS NULL)" in plan, (name, plan)
            if name == "_STATUS":
                # the bound holds only in `id` order through the partial index, with no sort of every waiting row
                assert_bounded_status_plan(plan)
            figures[name] = _slowest(partial(_rows, connection, query, params))
        assert readwait.status(connection)["waiting"] == WAITING
        found = [int(row[0]) for row in connection.execute(readwait._OPEN, every).fetchall()]
        assert len(found) == readwait.BATCH
    passes: list[float] = []
    appended: dict[int, int] = {}
    for _ in range(PASSES):
        started = time.perf_counter()
        done = readwait.chain(hub_pool)  # one transaction: the lock is held from its first statement to the commit
        passes.append(time.perf_counter() - started)
        assert len(done) == readwait.BATCH
        appended.update(done)
    assert readwait.chain(hub_pool) == {}
    figures["one pass of readwait.chain (holds the audit lock)"] = max(passes)
    # the read log asks for its waiting windows' rows `FOUND_BATCH` at a time: one statement of a full batch
    full = sorted(appended)[: readwait.FOUND_BATCH]
    assert len(full) == readwait.FOUND_BATCH
    assert readwait.chained(hub_pool, full) == {ident: appended[ident] for ident in full}
    with hub_pool.connection() as connection:
        connection.autocommit = True
        figures["_FOUND (FOUND_BATCH ids)"] = _slowest(partial(_rows, connection, readwait._FOUND, (full,)))
    assert set(readwait.chained(hub_pool, found)) == set(found)
    with hub_pool.connection() as connection:
        connection.autocommit = True
        assert readwait.status(connection) == {"waiting": 0, "more": False, "oldest_at": None}
        head = connection.execute(_HEAD).fetchone()
        assert head is not None
        assert int(head[0]) == max(appended.values())
    # the read's own statement while the lock is held (`readlog._store_first`): one row, in its own transaction,
    # beside the chained rows, which the table keeps (E-66)
    row = AuditRow(at=FIXED_NOW, actor_kind="hub", action="read.me", result="ok")
    figures["_STORE (a read's waiting row, its transaction)"] = _slowest(partial(_store, hub_pool, row))
    with hub_pool.connection() as connection:
        connection.autocommit = True
        assert readwait.status(connection) == {"waiting": TRIES, "more": False, "oldest_at": format_time(FIXED_NOW)}
    print("\n".join(f"E-87 {name}: {seconds * 1000:.1f} ms" for name, seconds in figures.items()))
    assert all(seconds < BOUND for seconds in figures.values()), figures
