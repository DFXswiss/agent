"""Every route of `agent_hub.audit.readwait.ROUTES` and the check of `hub.audit_read_wait` agree (ADR-1191): the table
admits the write log row of each of them, so no request of one of them fails on the check while another transaction
holds the global audit lock; and the first write log row of a work start and of a placed test run's report and cancel
waits for its place instead of making the request wait (V23 and V66 of docs/platform/hub-call-inventory/, migration
`20261226103900_audit_wait_work_start`)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest

from agent_hub.audit import readwait
from agent_hub.audit.generic_routes import GENERIC
from agent_hub.http.readlog import ReadLog
from tests.platform.hub.core.test_read_log import stored
from tests.platform.hub.core.test_read_log_wait import (
    Pool,
    all_placed,
    audit_lock_held,
    status,
    waiting_rows,
    write_row,
)


@pytest.mark.parametrize("action", readwait.WRITE_LOG)
def test_the_table_admits_the_write_log_row_of_every_route_that_waits(hub_pool: Pool, action: str) -> None:
    with hub_pool.connection() as connection:
        for method, route in readwait.ROUTES:
            readwait.store(connection, write_row(method=method, route=route, action=action))
    assert [row[1] for row in waiting_rows(hub_pool)] == [action] * len(readwait.ROUTES)


@pytest.mark.parametrize(
    ("method", "route"),
    [
        ("PUT", "/v1/device/work-start"),  # the same template, another method
        ("PUT", "/v1/device/run-placements/report"),
        ("POST", "/v1/device/run-placements"),
        ("POST", "/v1/device/run-placements/report/other"),
    ],
)
def test_the_table_refuses_the_write_log_row_beside_the_work_starts_routes(
    hub_pool: Pool, method: str, route: str
) -> None:
    assert (method, route) not in readwait.ROUTES
    with (
        hub_pool.connection() as connection,
        pytest.raises(psycopg.errors.CheckViolation),
        connection.transaction(),
    ):
        readwait.store(connection, write_row(method=method, route=route))


@pytest.mark.parametrize("action", readwait.WRITE_LOG)
@pytest.mark.parametrize(("method", "route"), readwait.WORK_START_ROUTES)
def test_the_first_write_log_row_of_a_work_start_or_a_placed_run_waits_durably_and_is_chained(
    hub_pool: Pool, method: str, route: str, action: str
) -> None:
    """While the lock is held the first row of the key is committed before `admit` returns (the answer waits for
    `admit`); the next sweep appends it once, unchanged, and the chain verifies."""
    assert (method, route) in GENERIC  # the pipeline's row is the only audit row of a success
    row = write_row(method=method, route=route, action=action)
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        worker.submit(ReadLog(hub_pool).admit, row).result(timeout=10)  # a regression waits for the lock here
        [(_ident, stored_action, chained_seq)] = waiting_rows(hub_pool)
        assert (stored_action, chained_seq) == (action, None)
    assert stored(hub_pool) == []
    assert ReadLog(hub_pool).flush() == 0  # another process's sweep appends the row; no repeat to write
    [found] = stored(hub_pool)
    assert (found.row.action, dict(found.row.detail)) == (action, dict(row.detail))
    assert status(hub_pool) == {"waiting": 0, "more": False, "oldest_at": None}
    all_placed(hub_pool)
