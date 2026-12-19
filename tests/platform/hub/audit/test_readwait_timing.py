"""U-HUB-audit (timing, rule E-87, ADR-1191 sections 2 and 6): a pass of the read log's sweeper over the reads that
waited for their place in the audit chain (`agent_hub.audit.readwait.chain`, ADR-063 section 3 amendment of 2026-12-18)
holds the global audit lock for less than 100 ms, and every statement of the module answers within 100 ms each, beside
a long table of reads already chained (`CHAINED`) and a long chain (`ROWS`). Every chain writer waits while a pass
holds the lock, so the pass's whole transaction is measured, not only its statements; a pass appends at most
`readwait.BATCH` rows. The reads of the waiting rows go through the partial index `audit_read_wait_open`, which the
plan checks assert, so their time does not grow with the chained rows, which the table keeps (E-66).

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
from tests.platform.hub.audit_api.test_verify_timing import _CHAIN
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.quiet import quiet

Pool = ConnectionPool[psycopg.Connection[Any]]
BOUND = 0.1
"""ADR-1191 section 1: every call within 100 ms, each single one."""
TRIES = 20
ROWS = 2_000_000
"""Stand-in rows of the audit chain."""
CHAINED = 2_000_000
"""Rows of `hub.audit_read_wait` already chained, which every pass must not read."""
PASSES = 5
WAITING = PASSES * readwait.BATCH
"""Rows that wait: `PASSES` full passes."""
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


def _rows(connection: psycopg.Connection[Any], query: str, params: Any) -> list[Any]:
    return connection.execute(query, params).fetchall()


def _plan(connection: psycopg.Connection[Any], query: str, params: Any = None) -> str:
    return "\n".join(str(row[0]) for row in connection.execute(f"EXPLAIN {query}", params))


@pytest.mark.timing
def test_a_pass_of_the_waiting_reads_holds_the_audit_lock_below_100_ms(
    hub_pool: Pool, migrated_db: HubDatabase
) -> None:
    _seed(hub_pool)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    every = readwait._params(readwait.BATCH, readwait.UNBOUNDED)
    figures: dict[str, float] = {}
    with hub_pool.connection() as connection:
        connection.autocommit = True
        for name, query, params in (
            ("_WAITING", readwait._WAITING, every),
            ("_OPEN", readwait._OPEN, every),
            ("_NEWEST", readwait._NEWEST, None),
            ("_STATUS", readwait._STATUS, None),
        ):
            plan = _plan(connection, query, params)
            assert "audit_read_wait_open" in plan, (name, plan)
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
    figures["_FOUND"] = _slowest(lambda: readwait.chained(hub_pool, found))
    with hub_pool.connection() as connection:
        connection.autocommit = True
        assert readwait.status(connection) == {"waiting": 0, "oldest_at": None}
        head = connection.execute(_HEAD).fetchone()
        assert head is not None
        assert int(head[0]) == max(appended.values())
    print("\n".join(f"E-87 {name}: {seconds * 1000:.1f} ms" for name, seconds in figures.items()))
    assert all(seconds < BOUND for seconds in figures.values()), figures
