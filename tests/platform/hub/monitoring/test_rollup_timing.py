"""U-HUB-monitoring-timing (rule E-87, ADR-1191 sections 2 and 6, #2074): the 5-minute rollup statement
(`rollup.ROLLUP`) of one pass, each single execution within 100 ms at a volume like production's.

The estate: `WORK_VMS` work VMs, each sampled every 15 s for `SAMPLES` samples (`WORK_VMS * SAMPLES` raw samples, the
order of production's raw table over its 7 h retention), each received a second after its time, as the runners send
them; the pass's cursor stands `PASS_INTERVAL` back, as after the previous pass. So the statement finds what a pass in
production finds every five minutes: the samples received since the cursor less `rollup.LATE_COMMIT_SECONDS`, which
touch the newest buckets of every work VM (`touched`, counted by the test and asserted as the rows written). It is run
`RUNS` times as `rollup.roll_up` runs it (`rollup.roll_up_buckets`, without JIT) with the bounds it gives it, each in a
transaction that is rolled back, so every run finds the same work; each run is timed and held to 100 ms. Its plan must
read each touched bucket's samples by its own key (a nested loop over the touched buckets), never join the touched
buckets to the whole raw table (a merge or hash join over `metric_sample`).

Before #2074 the statement read the cursor in a subquery, so the planner guessed a third of the table as touched and
joined the touched buckets to every raw sample in a merge join; its figures before and after are in #2074.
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
TOUCHED_SQL = f"""
SELECT count(*) FROM (SELECT DISTINCT n.entity_kind, n.entity_id, to_timestamp(floor(extract(epoch FROM n.ts) / 300)
  * 300) FROM hub.metric_sample n WHERE n.received_at > %(since)s - make_interval(secs => %(late)s)
  AND {rollup.ran("n")}) t
"""
"""The buckets a pass touches (the CTE `touched` of `rollup.ROLLUP`), counted beside it."""


def test_the_rollup_statement_stays_within_the_bound_at_production_volume(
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
        found = connection.execute(TOUCHED_SQL, bounds).fetchone()
    assert found is not None
    touched = found[0]
    assert touched >= 2 * WORK_VMS  # the late-commit window reaches back into the bucket before the newest
    quiet(migrated_db, "hub.metric_sample", "hub.metric_rollup")
    took: list[float] = []
    rows = 0
    with watch.hub.pool.connection() as connection:
        for _ in range(RUNS):
            with connection.transaction(force_rollback=True):
                started = time.perf_counter()
                rows = rollup.roll_up_buckets(connection, bounds)
                took.append(time.perf_counter() - started)
        plan = "\n".join(row[0] for row in connection.execute(f"EXPLAIN {rollup.ROLLUP}", bounds).fetchall())
    print(f"\nROLLUP over {WORK_VMS * SAMPLES:,} raw samples: {rows} buckets, ms {[round(t * 1000, 1) for t in took]}")
    print(plan)
    assert rows == touched
    assert "Nested Loop" in plan, plan
    assert "Merge Join" not in plan, plan
    assert "Hash Join" not in plan, plan
    assert max(took) < BOUND_SECONDS, [round(t * 1000, 1) for t in took]
