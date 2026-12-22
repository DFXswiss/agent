"""U-HUB-monitoring-timing (rule E-87, ADR-1191 sections 2 and 6, #2074): the 5-minute rollup statement
(`rollup.ROLLUP`) of one pass, each single execution within 100 ms at a volume like production's.

The estate: `WORK_VMS` work VMs, each sampled every 15 s for `SAMPLES` samples (`WORK_VMS * SAMPLES` raw samples, the
order of production's raw table over its 7 h retention), all received before the pass's cursor; then one new sample of
every work VM in the current bucket, received after it - what a pass finds every five minutes. The statement is run
`RUNS` times with the bounds `rollup.roll_up` gives it, each in a transaction that is rolled back, so every run finds
the same work; each run is timed through `psycopg.Connection.execute` and held to 100 ms, and its plan must read the raw
samples of a touched bucket through the primary key, not scan them all.

Before #2074 the statement read the cursor in a subquery, so the planner guessed a third of the table as touched, and
joined the touched buckets to every raw sample: 240-310 ms here, one scan of every raw sample.
"""

from __future__ import annotations

import time
from datetime import timedelta

import pytest

from agent_hub.monitoring import rollup
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.quiet import quiet

pytestmark = [pytest.mark.timing]
WORK_VMS, SAMPLES = 400, 1420
"""568,000 raw samples: 400 work VMs over the raw retention, sampled every 15 s."""
RUNS = 10
PASS_INTERVAL = timedelta(minutes=5)
"""The pass runs every five minutes: the history was received before its cursor, the new samples after it."""
BOUND_SECONDS = 0.100
"""ADR-1191 section 1, for every single statement."""
WVM = "'wvm-' || lpad(to_hex(v), 8, '0')"
HISTORY_SQL = f"""
INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, session_id, cpu_ratio, mem_used_bytes,
  mem_limit_bytes, disk_used_bytes, disk_limit_bytes, uptime_seconds, reachable, state, cpus, received_at)
SELECT 'workvm', {WVM}, %(now)s - g * interval '15 seconds', %(device)s, %(session)s, 0.5, 1024, 2147483648, 10,
  16106127360, 60, true, 'running', 2, %(now)s - interval '10 minutes'
FROM generate_series(1, %(vms)s) v CROSS JOIN generate_series(1, %(samples)s) g
"""
NEW_SQL = f"""
INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, session_id, cpu_ratio, mem_used_bytes,
  mem_limit_bytes, disk_used_bytes, disk_limit_bytes, uptime_seconds, reachable, state, cpus, received_at)
SELECT 'workvm', {WVM}, %(now)s, %(device)s, %(session)s, 0.6, 2048, 2147483648, 10, 16106127360, 75, true,
  'running', 2, %(now)s
FROM generate_series(1, %(vms)s) v
"""


def test_the_rollup_statement_stays_within_the_bound_at_production_volume(
    watch: Watch, migrated_db: HubDatabase
) -> None:
    now = watch.now()
    _, session = watch.session(watch.own, watch.mine.default_wg)
    values = {"now": now, "device": watch.own.id, "session": session, "vms": WORK_VMS, "samples": SAMPLES}
    with migrated_db.admin() as connection:  # the scene, written beside the hub (no statement of the hub's)
        connection.execute(HISTORY_SQL, values)
        connection.execute(NEW_SQL, values)
        connection.execute(
            "INSERT INTO hub.metric_rollup_cursor (id, received_through) VALUES (1, %(since)s)"
            " ON CONFLICT (id) DO UPDATE SET received_through = EXCLUDED.received_through",
            {"since": now - PASS_INTERVAL},
        )
    quiet(migrated_db, "hub.metric_sample", "hub.metric_rollup")
    bounds = {
        "late": rollup.LATE_COMMIT_SECONDS,
        "complete": now - rollup.RAW_RETENTION,
        "started": now,
        "since": now - PASS_INTERVAL,
    }
    took: list[float] = []
    rows = 0
    with watch.hub.pool.connection() as connection:
        for _ in range(RUNS):
            with connection.transaction(force_rollback=True):
                started = time.perf_counter()
                rows = connection.execute(rollup.ROLLUP, bounds).rowcount
                took.append(time.perf_counter() - started)
        plan = "\n".join(row[0] for row in connection.execute(f"EXPLAIN {rollup.ROLLUP}", bounds).fetchall())
    print(f"\nROLLUP over {WORK_VMS * SAMPLES:,} raw samples: {rows} buckets, ms {[round(t * 1000, 1) for t in took]}")
    print(plan)
    assert rows == WORK_VMS  # one touched bucket per work VM
    assert "Seq Scan on metric_sample" not in plan, plan
    assert max(took) < BOUND_SECONDS, [round(t * 1000, 1) for t in took]
