"""U-HUB-audit (timing, rule E-87, ADR-1191 sections 2 and 6): the count of the piece windows that are over and not
written (`agent_hub.audit.pieces.unwritten`, part of `GET /v1/orgs/{org}/audit/verify`) stays within the maximum beside
a long table of written windows, which the table keeps (E-66).

With as many windows over as one sweep writes it reads only the unwritten ones, by the partial index
`audit_piece_window_unwritten`. With more of them than the answer counts it stops at the limit; which plan the server
takes for that backlog is not asserted."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.audit import pieces, readwait
from agent_hub.http import maximum
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.quiet import quiet

Pool = ConnectionPool[psycopg.Connection[Any]]
BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call within the maximum, each single one."""
TRIES = 20
WRITTEN = 200_000
LIMIT = readwait.STATUS_LIMIT + 1

_SEED = """
INSERT INTO hub.audit_piece_window (route, object_id, actor_id, actor_kind, org_id, wg_id, opened_at, last_at,
  positions, requests, repeated, ended_at, written_at)
SELECT %(route)s::text, gen_random_uuid(), gen_random_uuid(), 'user', gen_random_uuid(), gen_random_uuid(), %(at)s,
  %(at)s, '{[0,32)}', 32, '{}'::jsonb, w.at, w.at
FROM generate_series(1, %(count)s) i, LATERAL (SELECT CASE WHEN i <= %(written)s THEN %(at)s END AS at) w
"""


@pytest.fixture
def seeded(hub_pool: Pool, migrated_db: HubDatabase, request: pytest.FixtureRequest) -> tuple[Pool, int]:
    """`WRITTEN` written windows and after them as many unwritten ones, all opened at `FIXED_NOW`, as the test names."""
    count = int(request.param)
    values = {"route": pieces.CHECKPOINT, "at": FIXED_NOW, "written": WRITTEN, "count": WRITTEN + count}
    with statement_budget.fixture_setup("seeded"), hub_pool.connection() as connection, connection.transaction():
        connection.execute(_SEED, values)
    quiet(migrated_db, "hub.audit_piece_window")
    return hub_pool, count


@pytest.mark.timing
@pytest.mark.parametrize("seeded", [pieces.BATCH, LIMIT + 100], indirect=True, ids=["one sweep", "over the limit"])
def test_the_unwritten_windows_are_counted_within_the_maximum(seeded: tuple[Pool, int]) -> None:
    pool, count = seeded
    slowest = 0.0
    with pool.connection() as connection:
        connection.autocommit = True
        plan = "\n".join(
            str(row[0]) for row in connection.execute(f"EXPLAIN {pieces._UNWRITTEN}", (FIXED_NOW, LIMIT)).fetchall()
        )
        print(plan)
        if count == pieces.BATCH:
            assert "audit_piece_window_unwritten" in plan, plan
        assert pieces.unwritten(connection, FIXED_NOW - timedelta(seconds=1), LIMIT) == (0, None)
        for _ in range(TRIES):  # each measured on its own (ADR-1191 section 2: every single call)
            started = time.perf_counter()
            found = pieces.unwritten(connection, FIXED_NOW, LIMIT)
            slowest = max(slowest, time.perf_counter() - started)
            assert found == (min(count, LIMIT), FIXED_NOW)
    print(f"E-87 pieces.unwritten with {count} windows over: {slowest * 1000:.1f} ms")
    assert slowest < BOUND, slowest
