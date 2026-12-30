"""U-HUB-monitoring-timing (rule E-87, ADR-1191 sections 2 and 6, #2074): the 5-minute rollup of one pass
(`rollup.roll_up_buckets`: `rollup.TOUCHED` per slice of received samples, then `rollup.ROLLUP` per chunk of touched
buckets), every single statement within the maximum at production's volume (marked `timing`, ADR-3753).

In every test run, on 130 work VMs with 300 samples each,
`test_a_pass_reads_the_samples_of_each_touched_bucket_by_its_key` asserts the rows and the plan of the two scenes.

The estate: `WORK_VMS` running work VMs, each sampled every 15 s for `SAMPLES` samples (`WORK_VMS * SAMPLES` raw
samples, production's raw table over its 7 h retention as `docs/platform/hub-call-inventory.md` records it, V2); every
sample counts (`rollup.ran`: a running work VM), the worst case of that table, and every sample a pass reads carries
the disk reads of a runner since #1865 (DISK-SERIES, `DISK`), which the rollup takes in. The pass's cursor stands
`PASS_INTERVAL` back, as after the previous pass. Two scenes:

- `steady`: each sample received a second after its time, as the runners send them; the pass finds what a pass in
  production finds every five minutes, the newest buckets of every work VM.
- `backlog`: the samples of the last `BACKLOG` of every work VM received within the last minute, as runners send them
  after an outage (`agent_runner.metrics.outbox` keeps them and moves them in large rounds); the pass finds every bucket
  of that hour at once.

The buckets are counted beside the pass (`rollup.touched_buckets` on the test's own connection) and asserted as the
rows written, more than one chunk. The pass is run `RUNS` times as `rollup.roll_up` runs it, each in a transaction that
is rolled back, so every run finds the same work; every statement of it is timed to its last row and held to the
maximum. The plan of `ROLLUP` must read each touched bucket's samples by its own key (a nested loop over the touched
buckets, the entity and the bucket's time as the index condition, `KEYED`), never join them to the whole raw table (a
merge or hash join over `metric_sample`).

Before #2074 one statement found the touched buckets with the cursor read in a subquery, so the planner guessed a third
of the table as touched and joined them to every raw sample in a merge join; read through the key in one statement it
still grew with the touched buckets past the bound, and so did a slice of one minute of `received_at` under a backlog.
The figures are in #2074.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import timedelta
from typing import Any, cast

import pytest
from psycopg import Connection

from agent_hub.http import maximum
from agent_hub.monitoring import rollup
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.quiet import quiet

WORK_VMS, SAMPLES = 1817, 1420
"""2,580,140 raw samples: 1,817 work VMs over the raw retention, sampled every 15 s - production's raw table (V2 of the
call inventory: 2,580,000 and 2,760,000 rows)."""
BACKLOG = 240
"""The samples of the last hour of every work VM (436,080), received within one minute in the scene `backlog`."""
RUNS = 3
PASS_INTERVAL = timedelta(minutes=5)
"""The pass runs every five minutes: its cursor is the start of the previous pass."""
BOUND_SECONDS = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1, for every single statement."""
DISK = 300
"""The newest samples of every work VM that carry the disk reads (75 minutes): every sample a pass of either scene
reads, its late-commit window and the backlog's hour included. The older ones are as an older runner sent them,
without, which writes the scene with less I/O on a work VM of one core; the pass reads none of them."""
READ = f"g < {DISK} AND g %% 7 <> 0"
"""A sample with the guest's figures: every seventh sample's guest read timed out (a gap)."""
KEYED = ("entity_kind = t.entity_kind", "entity_id = t.entity_id", "ts >= t.bucket", "ts < (t.bucket + ")
"""The index condition of a read of one touched bucket's samples: its entity and both ends of its time."""
WVM = "'wvm-' || lpad(to_hex(v), 8, '0')"
SAMPLES_SQL = f"""
INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, session_id, cpu_ratio, mem_used_bytes,
  mem_limit_bytes, disk_used_bytes, disk_limit_bytes, uptime_seconds, reachable, state, cpus, disk_host_probe,
  disk_guest_probe, guest_root_total_bytes, guest_root_used_bytes, guest_root_avail_bytes, guest_root_inodes_free,
  guest_task_total_bytes, guest_task_used_bytes, guest_task_avail_bytes, guest_task_inodes_free, received_at)
SELECT 'workvm', {WVM}, %(now)s - g * interval '15 seconds', %(device)s, %(session)s, 0.5, 1024, 2147483648, 10,
  16106127360, 60, true, 'running', 2, CASE WHEN g < {DISK} THEN 'ok' END,
  CASE WHEN g >= {DISK} THEN NULL WHEN g %% 7 = 0 THEN 'timeout' ELSE 'ok' END,
  CASE WHEN {READ} THEN 10737418240 END, CASE WHEN {READ} THEN 3221225472 + g END,
  CASE WHEN {READ} THEN 7516192768 - g END, CASE WHEN {READ} THEN 600000 END,
  CASE WHEN {READ} THEN 42949672960 END, CASE WHEN {READ} THEN 1073741824 + g END,
  CASE WHEN {READ} THEN 41875931136 - g END, CASE WHEN {READ} THEN 2600000 END,
  CASE WHEN g < %(backlog)s THEN %(now)s - interval '60 seconds' + g * interval '250 milliseconds'
    ELSE %(now)s - g * interval '15 seconds' + interval '1 second' END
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


def _scene(
    watch: Watch, database: HubDatabase, scene: str, *, vms: int, samples: int
) -> tuple[dict[str, Any], list[rollup.Key]]:
    """The scene at `vms` work VMs with `samples` samples each: the bounds of the pass and the buckets it touches."""
    now = watch.now()
    _, session = watch.session(watch.own, watch.mine.default_wg)
    values = {
        "now": now,
        "device": watch.own.id,
        "session": session,
        "vms": vms,
        "samples": samples,
        "backlog": BACKLOG if scene == "backlog" else 0,
    }
    bounds = {
        "late": rollup.LATE_COMMIT_SECONDS,
        "complete": now - rollup.RAW_RETENTION,
        "started": now,
        "since": now - PASS_INTERVAL,
    }
    with database.admin() as connection:  # the scene, written beside the hub (no statement of the hub's)
        connection.execute(SAMPLES_SQL, values)
        connection.execute("ANALYZE hub.metric_sample")
        connection.execute(
            "INSERT INTO hub.metric_rollup_cursor (id, received_through) VALUES (1, %(since)s)"
            " ON CONFLICT (id) DO UPDATE SET received_through = EXCLUDED.received_through",
            bounds,
        )
        touched = rollup.touched_buckets(connection, bounds)
    least = vms * (BACKLOG * 15 // 300 if scene == "backlog" else 2)
    assert len(touched) >= least  # the late-commit window, and the backlog's hour, reach back over several buckets
    assert len(touched) > rollup.CHUNK  # more than one chunk
    return bounds, touched


def _nodes(plan: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """The node `plan` of a plan and every node below it."""
    yield plan
    for child in plan.get("Plans", []):
        yield from _nodes(child)


def _keyed_plan(connection: Any, bounds: dict[str, Any], touched: list[rollup.Key]) -> None:
    """The plan of `ROLLUP` for one chunk, printed and asserted (module docstring)."""
    columns = (list(column) for column in zip(*touched[: rollup.CHUNK], strict=True))
    chunk = {**bounds, **dict(zip(("kinds", "ids", "buckets"), columns, strict=True))}
    plan = "\n".join(row[0] for row in connection.execute(f"EXPLAIN {rollup.ROLLUP}", chunk).fetchall())
    print(plan)
    assert "Nested Loop" in plan, plan
    assert "Merge Join" not in plan, plan
    assert "Hash Join" not in plan, plan
    [(tree,)] = connection.execute(f"EXPLAIN (FORMAT JSON) {rollup.ROLLUP}", chunk).fetchall()
    reads = [node for node in _nodes(tree[0]["Plan"]) if node.get("Relation Name") == "metric_sample"]
    assert reads, plan
    for read in reads:  # a nested loop may also walk an index by time alone, over the samples of every entity
        by = read.get("Index Cond") or read.get("Recheck Cond", "")
        assert all(part in by for part in KEYED), plan


@pytest.mark.parametrize("scene", ["steady", "backlog"])
def test_a_pass_reads_the_samples_of_each_touched_bucket_by_its_key(
    watch: Watch, migrated_db: HubDatabase, scene: str
) -> None:
    bounds, touched = _scene(watch, migrated_db, scene, vms=130, samples=300)
    with watch.hub.pool.connection() as connection:
        with connection.transaction(force_rollback=True):
            assert rollup.roll_up_buckets(connection, bounds) == len(touched)
        _keyed_plan(connection, bounds, touched)


@pytest.mark.timing
@pytest.mark.parametrize("scene", ["steady", "backlog"])
def test_the_rollup_of_a_pass_stays_within_the_bound_at_production_volume(
    watch: Watch, migrated_db: HubDatabase, scene: str
) -> None:
    bounds, touched = _scene(watch, migrated_db, scene, vms=WORK_VMS, samples=SAMPLES)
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
                    ("SLICE_END", rollup.SLICE_END),
                    ("TOUCHED", rollup.TOUCHED),
                    ("ROLLUP", rollup.ROLLUP),
                )
            }
            lines.append(
                f"pass: {rows} buckets; slowest SLICE_END {max(took['SLICE_END'])} ms of {len(took['SLICE_END'])},"
                f" TOUCHED {max(took['TOUCHED'])} ms of {len(took['TOUCHED'])},"
                f" ROLLUP {max(took['ROLLUP'])} ms of {len(took['ROLLUP'])}"
            )
            slowest = max(slowest, *(seconds for _, seconds in timed.took))
    print(f"\nrollup ({scene}) over {WORK_VMS * SAMPLES:,} raw samples:\n" + "\n".join(lines))
    assert rows == len(touched)
    with watch.hub.pool.connection() as connection:
        _keyed_plan(connection, bounds, touched)
    assert slowest < BOUND_SECONDS, "\n".join(lines)
