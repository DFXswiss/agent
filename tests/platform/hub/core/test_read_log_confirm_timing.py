"""U-HUB-core (timing, rule E-87, ADR-1191 sections 1 and 3, `agent_hub.http.readlog`, `ReadLog._confirmed`): the read
that confirms the first rows of a window that committed without waiting for the disk (`agent_hub.db.flush`) stays
within 100 ms over a long audit chain, as does the sweep that writes their repeat rows.

`readwait.BATCH` windows (the most one statement reads) each have a first row appended without the wait, among a chain
of `ROWS` further rows (the stand-in rows of `tests/platform/hub/audit_api/test_verify_timing.py`), each window with one
repeat. Measured, each single one from its start to its end: the confirming read of all of them (`recorder.committed`
by the primary key of `hub.audit`), `TRIES` times, and one whole sweep of the ended windows (`ReadLog.flush`: the read,
then the repeat rows appended); every hub statement within 100 ms by the statement budget of the test run."""

from __future__ import annotations

import time
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.audit import readwait
from agent_hub.audit.recorder import Noted, committed
from agent_hub.auth.keys import Principal
from agent_hub.db.pool import transaction
from agent_hub.http import writelog
from agent_hub.http.readlog import ReadLog
from tests.platform.hub.audit_api.test_verify_timing import _CHAIN
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase, uuid7
from tests.platform.hub.quiet import quiet
from tests.platform.hub.seeding import seeding

Pool = ConnectionPool[psycopg.Connection[Any]]
BOUND = 0.1
"""ADR-1191 section 1: every call and every statement within 100 ms, each single one."""
TRIES = 20
ROWS = 2_000_000
"""Stand-in rows of the chain after the first rows."""


def _row() -> Any:
    actor = Principal(kind="device", key_id="device." + "0" * 32, principal_id=uuid7(), actor_kind="device")
    return writelog.guard_row(
        actor,
        method="POST",
        route="/v1/device/work-start",
        status=200,
        code="ok",
        path_params={},
        query={},
        at=FIXED_NOW,
    )


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_confirmation_of_the_first_rows_holds_the_bound_on_a_long_chain(
    hub_pool: Pool, migrated_db: HubDatabase
) -> None:
    now = [0.0]
    log = ReadLog(hub_pool, window=10.0, monotonic=lambda: now[0], clock=lambda: FIXED_NOW)
    rows = [_row() for _ in range(readwait.BATCH)]
    for row in rows:
        log.admit(row, flush_later=True)
        log.admit(row, flush_later=True)
    windows = list(log._open.values())
    assert len(windows) == readwait.BATCH
    assert all(window.unsure for window in windows)
    with seeding(hub_pool) as connection:  # the test's own bulk rows, off the hub's timed pool
        found = connection.execute("SELECT seq, hash, at FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
        assert found is not None
        connection.execute(_CHAIN, {"head": found[0], "hash": found[1], "at": found[2], "org": None, "count": ROWS})
    quiet(migrated_db, "hub.audit")
    noted = [Noted(seq=int(window.first_seq or 0), hash=str(window.first_hash), result="ok") for window in windows]
    reads = []
    for _ in range(TRIES):
        started = time.perf_counter()
        with transaction(hub_pool) as connection:
            assert len(committed(connection, noted)) == readwait.BATCH
        reads.append(time.perf_counter() - started)
    now[0] = 10.0
    started = time.perf_counter()
    assert log.flush(all_windows=False) == readwait.BATCH
    sweep = time.perf_counter() - started
    print(
        f"\nREAD-LOG-CONFIRM read of {readwait.BATCH} first rows: {max(reads) * 1000:.1f} ms slowest, median"
        f" {sorted(reads)[len(reads) // 2] * 1000:.1f} ms; every read ms {[round(v * 1000, 1) for v in reads]};"
        f" the sweep with its repeat rows {sweep * 1000:.1f} ms"
    )
    assert all(not window.unsure for window in windows)
    assert max(reads) < BOUND, reads
    assert sweep < BOUND, sweep
