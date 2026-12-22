"""U-HUB-monitoring-timing (rule E-87, ADR-1191 sections 2 and 6, #2074): the 5-minute rollup of one pass
(`rollup.roll_up_buckets`: `rollup.TOUCHED` per slice of received samples, then `rollup.ROLLUP` per chunk of touched
buckets), every single statement within 100 ms at production's volume.

The estate: `WORK_VMS` running work VMs, each sampled every 15 s for `SAMPLES` samples (`WORK_VMS * SAMPLES` raw
samples, production's raw table over its 7 h retention as `docs/platform/hub-call-inventory.md` records it, V2), each
received a second after its time, as the runners send them; every sample counts (`rollup.ran`: a running work VM), the
worst case of that table. The pass's cursor stands `PASS_INTERVAL` back, as after the previous pass. So the pass finds
what a pass in production finds every five minutes: the samples received since the cursor less
`rollup.LATE_COMMIT_SECONDS`, which touch the newest buckets of every work VM (counted by the test and asserted as the
rows written, more than one chunk). It is run `RUNS` times as `rollup.roll_up` runs it, each in a transaction that is
rolled back, so every run finds the same work; every statement of it is timed and held to 100 ms. The plan of
`ROLLUP` must read each touched bucket's samples by its own key (a nested loop over the touched buckets), never join
them to the whole raw table (a merge or hash join over `metric_sample`).

Before #2074 one statement found the touched buckets with the cursor read in a subquery, so the planner guessed a third
of the table as touched and joined them to every raw sample in a merge join; read through the key in one statement it
still grew with the touched buckets past the bound. The figures are in #2074.
"""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any, cast

import pytest
from psycopg import Connection

from agent_hub.monitoring import rollup
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.quiet import quiet

pytestmark = [pytest.mark.timing]
WORK_VMS, SAMPLES = 1817, 1420
"""2,580,140 raw samples: 1,817 work VMs over the raw retention, sampled every 15 s - production's raw table (V2 of the
call inventory: 2,580,000 and 2,760,000 rows)."""
RUNS = 5
PASS_INTERVAL = timedelta(minutes=5)
"""The pass runs every five minutes: its cursor is the start of the previous pass."""
BOUND_SECONDS = 0.100
"""ADR-1191 section 1, for every single statement."""
WVM = "'wvm-' || lpad(to_hex(v), 8, '0')"
SAMPLES_SQL = f"""
INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, session_id, cpu_ratio, mem_used_bytes,
  mem_limit_bytes, disk_used_bytes, disk_limit_bytes, uptime_seconds, reachable, state, cpus, received_at)
SELECT 'workvm', {WVM}, %(now)s - g * interval '15 seconds', %(device)s, %(session)s, 0.5, 1024, 2147483648, 10,
  16106127360, 60, true, 'running', 2, %(now)s - g * interval '15 seconds' + interval '1 second'
FROM generate_series(1, %(vms)s) v CROSS JOIN generate_series(0, %(samples)s - 1) g
"""


class Timed:
    """The pass's connection, each statement timed to its last row (`execute` reads the whole answer)."""

    def __init__(self, connection: Connection[Any]) -> None:
        self.connection = connection
        self.took: list[tuple[str, float]] = []

    def execute(self, query: str, params: Any = None) -> Any:
        started = time.perf_counter()
        found = self.connection.execute(query, params)
        self.took.append((query, time.perf_counter() - started))
        return found


def test_the_rollup_of_a_pass_stays_within_the_bound_at_production_volume(
    watch: Watch, migrated_db: HubDatabase
) -> None:
    now = watch.now()
    _, session = watch.session(watch.own, watch.mine.default_wg)
    values = {"now": now, "device": watch.own.id, "session": session, "vms": WORK_VMS, "samples": SAMPLES}
    bounds = {
        "late": rollup.LATE_COMMIT_SECONDS,
        "complete": now - rollup.RAW_RETENTION,
        "started": now,
        "since": now - PASS_INTERVAL,
    }
    with migrated_db.admin() as connection:  # the scene, written beside the hub (no statement of the hub's)
        connection.execute(SAMPLES_SQL, values)
        connection.execute(
            "INSERT INTO hub.metric_rollup_cursor (id, received_through) VALUES (1, %(since)s)"
            " ON CONFLICT (id) DO UPDATE SET received_through = EXCLUDED.received_through",
            bounds,
        )
        touched = rollup.touched_buckets(connection, bounds)
    assert len(touched) >= 2 * WORK_VMS  # the late-commit window reaches back into the bucket before the newest
    assert len(touched) > rollup.CHUNK  # more than one chunk
    quiet(migrated_db, "hub.metric_sample", "hub.metric_rollup")
    lines: list[str] = []
    slowest = 0.0
    rows = 0
    with watch.hub.pool.connection() as connection:
        for _ in range(RUNS):
            with connection.transaction(force_rollback=True):
                timed = Timed(connection)
                rows = rollup.roll_up_buckets(cast(Connection[Any], timed), bounds)
            took = {
                kind: [round(seconds * 1000, 1) for query, seconds in timed.took if query == statement]
                for kind, statement in (
                    ("NEXT_RECEIVED", rollup.NEXT_RECEIVED),
                    ("TOUCHED", rollup.TOUCHED),
                    ("ROLLUP", rollup.ROLLUP),
                )
            }
            lines.append(
                f"pass: {rows} buckets, NEXT_RECEIVED ms {took['NEXT_RECEIVED']}, TOUCHED per slice ms"
                f" {took['TOUCHED']}, ROLLUP per chunk ms {took['ROLLUP']}"
            )
            slowest = max(slowest, *(seconds for _, seconds in timed.took))
        first = touched[: rollup.CHUNK]
        chunk = {**bounds, **dict(zip(("kinds", "ids", "buckets"), (list(column) for column in zip(*first, strict=True)), strict=True))}
        plan = "\n".join(row[0] for row in connection.execute(f"EXPLAIN {rollup.ROLLUP}", chunk).fetchall())
    print(f"\nrollup over {WORK_VMS * SAMPLES:,} raw samples:\n" + "\n".join(lines))
    print(plan)
    assert rows == len(touched)
    assert "Nested Loop" in plan, plan
    assert "Merge Join" not in plan, plan
    assert "Hash Join" not in plan, plan
    assert slowest < BOUND_SECONDS, "\n".join(lines)
