"""U-HUB-monitoring (rollups): 5-minute rollups of gauges and counters, bucket boundaries, idempotence, late samples,
catching up after an outage and retention on the fake clock (02-data-model.md section 2.8; R-7.3)."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.jobs import Job
from agent_hub.monitoring import jobs, rollup
from agent_hub.monitoring.rollup import (
    BUCKET_SECONDS,
    LATE_COMMIT_SECONDS,
    RAW_RETENTION,
    RollupPass,
    bucket_start,
    roll_up,
)
from agent_hub.registry import JOBS, concat_sequences
from tests.platform.hub.conftest import FixedClock, HubDatabase, HubHarness
from tests.platform.hub.monitoring.support import insert_sample
from tests.platform.hub.orgs.support import new_id

T0 = datetime(2026, 11, 21, 11, 0, tzinfo=UTC)
DEVICE = new_id()
OTHER_DEVICE = new_id()
ROLLUP_COLUMNS = (
    "device_id, samples, cpu_ratio_avg, cpu_ratio_max, mem_used_bytes_avg, mem_used_bytes_max, free_mem_bytes_avg,"
    " free_mem_bytes_max, net_rx_bytes, net_tx_bytes, uptime_seconds, reachable, state"
)


def rollups(hub: HubHarness, entity: str = DEVICE) -> dict[datetime, tuple[Any, ...]]:
    with hub.pool.connection() as connection:
        rows = connection.execute(
            f"SELECT ts, {ROLLUP_COLUMNS} FROM hub.metric_rollup WHERE entity_id = %s ORDER BY ts", (entity,)
        ).fetchall()
    return {row[0]: tuple(row[1:]) for row in rows}


def run(hub: HubHarness, now: datetime | None = None) -> RollupPass:
    with hub.pool.connection() as connection:
        return roll_up(connection, now or hub.clock())


def sample(hub: HubHarness, seconds: float, **values: Any) -> None:
    insert_sample(hub, "device", DEVICE, T0 + timedelta(seconds=seconds), DEVICE, **values)


def count(hub: HubHarness, table: str) -> int:
    with hub.pool.connection() as connection:
        row = connection.execute(f"SELECT count(*) FROM hub.{table}").fetchone()
    assert row is not None
    return int(row[0])


def test_bucket_start() -> None:
    assert bucket_start(T0 + timedelta(seconds=299, microseconds=999999)) == T0
    assert bucket_start(T0 + timedelta(seconds=300)) == T0 + timedelta(seconds=300)
    assert BUCKET_SECONDS == 300


def test_gauges_average_and_maximum_counters_keep_the_newest_value(hub: HubHarness) -> None:
    sample(hub, 0, cpu_ratio=0.5, mem_used_bytes=1000, free_mem_bytes=10, net_rx_bytes=5)
    sample(hub, 100, cpu_ratio=1.5, mem_used_bytes=2001, free_mem_bytes=None, net_rx_bytes=50)
    sample(hub, 299.999, cpu_ratio=None, mem_used_bytes=None, reachable=False, state="stopping", net_rx_bytes=None)
    sample(hub, 300, cpu_ratio=4.0, net_rx_bytes=1, uptime_seconds=None, net_tx_bytes=None)
    insert_sample(hub, "device", DEVICE, T0 + timedelta(seconds=600), OTHER_DEVICE, cpu_ratio=0.0)
    insert_sample(hub, "vm", "vm-0a1b2c3d", T0, DEVICE, cpu_ratio=7.0)
    result = run(hub)
    # the device's two-hour bucket, recomputed by the fill and again by the first back-fill step (metric_rollup_2h); its
    # steps of 300 s (3 buckets), 1800 s, 7200 s and 21600 s likewise (device_capacity_step)
    assert result == RollupPass(
        rolled_up=4, samples_pruned=0, rollups_pruned=0, coarse=1, backfilled=1, steps=6, steps_backfilled=6
    )
    found = rollups(hub)
    # mem_used_bytes: round(avg(1000, 2001)) = 1501 (PostgreSQL rounds half away from zero)
    assert found[T0] == (UUID(DEVICE), 3, 1.0, 1.5, 1501, 2001, 10, 10, 50, 200, 60, False, "stopping")
    second = found[T0 + timedelta(seconds=300)]
    assert second[1:4] == (1, 4.0, 4.0)
    assert second[8:11] == (1, None, None)
    assert found[T0 + timedelta(seconds=600)][0] == UUID(OTHER_DEVICE)
    assert rollups(hub, "vm-0a1b2c3d")[T0][2] == 7.0


def test_a_pass_is_idempotent(hub: HubHarness) -> None:
    sample(hub, 0, cpu_ratio=1.0)
    sample(hub, 60, cpu_ratio=3.0)
    run(hub)
    first = rollups(hub)
    run(hub)
    run(hub)
    assert rollups(hub) == first
    assert count(hub, "metric_rollup") == 1


def test_late_samples_recompute_their_bucket(hub: HubHarness) -> None:
    sample(hub, 0, cpu_ratio=1.0)
    run(hub)
    sample(hub, 30, cpu_ratio=3.0)  # arrives after the pass (outbox backlog)
    run(hub)
    assert rollups(hub)[T0][1:3] == (2, 2.0)


def test_the_cursor_skips_samples_seen_long_ago(hub: HubHarness) -> None:
    long_ago = datetime.now(UTC) - timedelta(hours=1)
    sample(hub, 0, cpu_ratio=1.0, received_at=long_ago)
    run(hub)
    # a sample stored long before the cursor (more than the late-commit overlap) is not looked at again
    insert_sample(hub, "device", DEVICE, T0 + timedelta(seconds=10), DEVICE, cpu_ratio=5.0, received_at=long_ago)
    run(hub)
    assert rollups(hub)[T0][1:3] == (1, 1.0)
    # a further sample of the bucket recomputes it from every raw sample
    sample(hub, 20, cpu_ratio=3.0)
    run(hub)
    assert rollups(hub)[T0][1:3] == (3, 3.0)


def test_a_pass_that_waited_for_the_lock_starts_after_the_cursor_its_holder_committed(hub: HubHarness) -> None:
    """Review 1 of #1279: a pass whose locking statement began before another pass committed a later cursor starts
    after that cursor (`rollup.STARTED` after `rollup.LOCK`): the cursor does not move back, and `received_through` of
    its rollups ends no earlier than that cursor less `LATE_COMMIT_SECONDS`."""
    run(hub)
    sample(hub, 0, cpu_ratio=1.0)
    passes: list[RollupPass] = []
    with hub.pool.connection() as holder:
        holder.execute("SELECT 1 FROM hub.metric_rollup_cursor WHERE id = 1 FOR UPDATE")
        waiter = threading.Thread(target=lambda: passes.append(run(hub)))
        waiter.start()
        while True:  # the waiter's locking statement has begun and waits for this holder, not for another test's lock
            row = holder.execute(
                "SELECT count(*) FROM pg_locks w"
                " WHERE NOT w.granted AND pg_backend_pid() = ANY (pg_blocking_pids(w.pid))"
            ).fetchone()
            assert row is not None
            if row[0]:
                break
            time.sleep(0.01)
        row = holder.execute(
            "UPDATE hub.metric_rollup_cursor SET received_through = clock_timestamp() WHERE id = 1"
            " RETURNING received_through"
        ).fetchone()
        assert row is not None
        later = row[0]
    waiter.join()
    assert len(passes) == 1
    with hub.pool.connection() as connection:
        [(through,)] = connection.execute(
            "SELECT received_through FROM hub.metric_rollup WHERE entity_id = %s", (DEVICE,)
        ).fetchall()
        [(cursor,)] = connection.execute(
            "SELECT received_through FROM hub.metric_rollup_cursor WHERE id = 1"
        ).fetchall()
    assert cursor > later
    assert through >= later - timedelta(seconds=LATE_COMMIT_SECONDS)


def test_a_cursor_ahead_of_the_clock_goes_back_to_it(hub: HubHarness) -> None:
    """A cursor ahead of the database's clock (a clock stepped back) is replaced by the pass's start, so a sample
    received after that pass is rolled up by the next one."""
    with hub.pool.connection() as connection:
        connection.execute(
            "INSERT INTO hub.metric_rollup_cursor (id, received_through)"
            " VALUES (1, statement_timestamp() + interval '1 hour')"
            " ON CONFLICT (id) DO UPDATE SET received_through = EXCLUDED.received_through"
        )
    run(hub)
    sample(hub, 0, cpu_ratio=1.0)
    run(hub)
    assert rollups(hub)[T0][1:3] == (1, 1.0)


def test_a_pass_reads_its_samples_in_slices_and_rolls_up_in_chunks(
    hub: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2074: the pass reads the touched buckets `SLICE_ROWS` received samples at a time, a slice taking every sample
    received at its end's moment, and rolls them up `CHUNK` buckets per statement; small bounds make a pass of seven
    samples take four slices (one ending inside three samples of one push) and two chunks, with the rollups of one."""
    monkeypatch.setattr(rollup, "SLICE_ROWS", 2)
    monkeypatch.setattr(rollup, "CHUNK", 2)
    received = datetime.now(UTC) - timedelta(minutes=1)
    # (seconds after T0, received after `received`): the second slice ends at 2.0 inside the three samples received then
    for seconds, after in ((0, 0.0), (60, 1.0), (300, 2.0), (360, 2.0), (600, 2.0), (610, 3.0), (620, 4.0)):
        sample(hub, seconds, cpu_ratio=1.0, received_at=received + timedelta(seconds=after))
    with hub.pool.connection() as connection:
        bounds = {"since": rollup.NEVER, "late": LATE_COMMIT_SECONDS}
        assert len(rollup.touched_buckets(connection, bounds)) == 3
    result = run(hub)
    assert result.rolled_up == 3
    found = rollups(hub)
    assert [found[T0 + timedelta(seconds=start)][1] for start in (0, 300, 600)] == [2, 2, 3]
    with hub.pool.connection() as connection:
        cursor = connection.execute("SELECT received_through FROM hub.metric_rollup_cursor WHERE id = 1").fetchone()
    assert cursor is not None
    assert cursor[0] > received + timedelta(seconds=4)


def test_a_pass_after_an_outage_catches_up(hub: HubHarness) -> None:
    run(hub)
    # two hours of samples stored while no pass ran (the job's process was down)
    for minute in range(0, 120, 5):
        insert_sample(hub, "device", DEVICE, T0 - timedelta(hours=10, minutes=minute), DEVICE)
    result = run(hub)
    assert result.rolled_up == 24
    assert len(rollups(hub)) == 24


def test_retention_on_the_fake_clock(hub: HubHarness, clock: FixedClock) -> None:
    now = clock()
    young, old = RAW_RETENTION - timedelta(hours=1), RAW_RETENTION + timedelta(seconds=1)
    assert timedelta(hours=7) == RAW_RETENTION  # HOT-37: only the rollups are kept for longer
    # received before the pass's late-commit window (`rollup.TAKEN_IN_THROUGH`): a sample received within it counts as
    # not taken in until a later pass, and this pass prunes three of them at once
    received = datetime.now(UTC) - timedelta(minutes=10)
    for age in (young, old, timedelta(days=89), timedelta(days=91)):
        insert_sample(hub, "device", DEVICE, now - age, DEVICE, received_at=received)
    result = run(hub)
    assert result.samples_pruned == 3
    assert result.rollups_pruned == 1
    assert count(hub, "metric_sample") == 1
    kept = [timedelta(days=89), old, young]
    assert sorted(rollups(hub)) == [bucket_start(now - age) for age in kept]
    clock.advance(7 * 3600)
    assert run(hub).samples_pruned == 1
    assert count(hub, "metric_sample") == 0
    # rule E-66: a pruned rollup is in its archive, typed as it was; the four samples went into their rollups and leave
    # no copy (decision B, migration 20261214164822_narrow_archives)
    assert count(hub, "metric_sample_removed") == 0
    assert count(hub, "metric_rollup_removed") == 1
    with hub.pool.connection() as connection:
        [(ts, device)] = connection.execute("SELECT ts, device_id::text FROM hub.metric_rollup_removed").fetchall()
    assert (ts, device) == (bucket_start(now - timedelta(days=91)), DEVICE)


def test_the_archives_keep_the_cpu_health_and_the_memory_series(hub: HubHarness, clock: FixedClock) -> None:
    # rule E-66 with CPU-HEALTH (migration 20261210090918_cpu_health): a pruned sample and rollup keep these columns;
    # since decision B (migration 20261214164822_narrow_archives) only a sample no rollup took in is archived - here
    # that of a stopped work VM, while the VM's sample goes into its rollup
    memory = {"guest_mem_total_bytes": 4096, "mem_psi_full_avg60": 3.0, "oom_kills": 2}
    at = clock() - timedelta(days=91)
    health: dict[str, Any] = {
        "memory": memory,
        "cpu_busy_ratio": 0.25,
        "cpu_job_busy_ratio": 0.5,
        "cpu_psi_some_avg10": 12.5,
        "cpu_psi_some_total_usec": 900,
        "load1": 1.5,
        "cpu_probe": "ok",
    }
    # received before the pass's late-commit window (`rollup.TAKEN_IN_THROUGH`), so its rollup took it in
    received = datetime.now(UTC) - timedelta(minutes=10)
    insert_sample(hub, "vm", "vm-0a1b2c3d", at, DEVICE, received_at=received, **health)
    insert_sample(hub, "workvm", "wvm-0a1b2c3d", at, DEVICE, session_id=new_id(), state="stopped", **health)
    result = run(hub)
    assert (result.samples_pruned, result.rollups_pruned) == (2, 1)
    with hub.pool.connection() as connection:
        archived_sample = connection.execute(
            "SELECT cpu_busy_ratio, cpu_job_busy_ratio, cpu_psi_some_avg10, cpu_psi_some_total_usec, load1, cpu_probe,"
            " guest_mem_total_bytes, mem_psi_full_avg60, oom_kills FROM hub.metric_sample_removed"
        ).fetchall()
        archived_rollup = connection.execute(
            "SELECT cpu_busy_ratio_avg, cpu_job_busy_ratio_max, cpu_psi_some_avg10_avg, load1_max,"
            " cpu_psi_some_total_usec, guest_mem_total_bytes_max, mem_psi_full_avg60_avg, oom_kills"
            " FROM hub.metric_rollup_removed"
        ).fetchall()
    assert archived_sample == [(0.25, 0.5, 12.5, 900, 1.5, "ok", 4096, 3.0, 2)]
    assert archived_rollup == [(0.25, 0.5, 12.5, 1.5, 900, 4096, 3.0, 2)]


DISK: dict[str, Any] = {
    "disk_host_probe": "ok",
    "disk_guest_probe": "ok",
    "disk_avail_bytes": 7,
    "host_work_total_bytes": 100,
    "host_work_used_bytes": 20,
    "host_work_avail_bytes": 80,
    "guest_root_total_bytes": 1000,
    "guest_root_used_bytes": 300,
    "guest_root_avail_bytes": 600,
    "guest_root_inodes_free": 50,
    "guest_task_total_bytes": 2000,
    "guest_task_used_bytes": 400,
    "guest_task_avail_bytes": 1500,
    "guest_task_inodes_free": 60,
}
"""A value for every disk column of a sample (DISK-SERIES, migration `20261219200000_disk_series`), each its own."""
DISK_ROLLUP = (
    "guest_root_used_bytes_max",
    "guest_root_avail_bytes_min",
    "guest_task_used_bytes_max",
    "guest_task_avail_bytes_min",
    "guest_root_inodes_free_min",
    "guest_task_inodes_free_min",
    "disk_avail_bytes_min",
    "host_work_avail_bytes_min",
    "disk_probed",
    "disk_missing",
)


def test_the_archives_keep_the_disk(hub: HubHarness, clock: FixedClock) -> None:
    """Rule E-66 with DISK-SERIES (#1865): the archive triggers the migration replaces copy every disk column - of a
    pruned sample no rollup took in (a stopped work VM) and of a pruned rollup, with its peaks, low watermarks and
    coverage."""
    at = clock() - timedelta(days=91)
    received = datetime.now(UTC) - timedelta(minutes=10)
    insert_sample(hub, "vm", "vm-0a1b2c3d", at, DEVICE, received_at=received, **DISK)
    insert_sample(hub, "workvm", "wvm-0a1b2c3d", at, DEVICE, session_id=new_id(), state="stopped", **DISK)
    result = run(hub)
    assert (result.samples_pruned, result.rollups_pruned) == (2, 1)
    with hub.pool.connection() as connection:
        archived_sample = connection.execute(f"SELECT {', '.join(DISK)} FROM hub.metric_sample_removed").fetchall()
        archived_rollup = connection.execute(
            f"SELECT {', '.join(DISK_ROLLUP)} FROM hub.metric_rollup_removed"
        ).fetchall()
    assert archived_sample == [tuple(DISK.values())]
    assert archived_rollup == [(300, 600, 400, 1500, 50, 60, 7, 80, 1, 0)]


def test_the_archive_keeps_the_remains_of_ended_test_runs(hub: HubHarness, clock: FixedClock) -> None:
    """Rule E-66 with rule E-112: the archive trigger of migration `20270102201600_run_remains` copies both columns of a
    pruned device sample its rollup did not take in for certain (received within `LATE_COMMIT_SECONDS`)."""
    at = clock() - timedelta(days=91)
    insert_sample(hub, "device", DEVICE, at, DEVICE, run_remains=2, run_remains_bytes=4096)
    assert run(hub).samples_pruned == 1
    with hub.pool.connection() as connection:
        rows = connection.execute("SELECT run_remains, run_remains_bytes FROM hub.metric_sample_removed").fetchall()
    assert rows == [(2, 4096)]


def test_a_backlog_of_raw_samples_goes_in_batches(
    hub: HubHarness, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rollup, "PRUNE_BATCH", 2)
    for minutes in range(5):
        insert_sample(hub, "device", DEVICE, clock() - timedelta(hours=8, minutes=minutes), DEVICE)
    assert [run(hub).samples_pruned for _ in range(4)] == [2, 2, 1, 0]


def test_a_late_sample_never_replaces_a_complete_old_rollup(hub: HubHarness, clock: FixedClock) -> None:
    now = clock()
    old = bucket_start(now - timedelta(hours=60))
    for seconds, cpu in ((0, 1.0), (60, 3.0)):
        insert_sample(hub, "device", DEVICE, old + timedelta(seconds=seconds), DEVICE, cpu_ratio=cpu)
    run(hub, old + timedelta(hours=1))  # rolled up while the raw samples were kept
    run(hub)  # pruned
    assert count(hub, "metric_sample") == 0
    insert_sample(hub, "device", DEVICE, old + timedelta(seconds=120), DEVICE, cpu_ratio=9.0)
    newer = bucket_start(now - timedelta(hours=50))
    insert_sample(hub, "device", DEVICE, newer, DEVICE, cpu_ratio=9.0)
    run(hub)
    found = rollups(hub)
    assert found[old][1:3] == (2, 2.0)
    assert found[newer][1:3] == (1, 9.0)


def test_a_lost_cursor_row_is_recreated(hub: HubHarness) -> None:
    with hub.pool.connection() as connection:
        connection.execute("DELETE FROM hub.metric_rollup_cursor")
    sample(hub, 0)
    assert run(hub).rolled_up == 1
    with hub.pool.connection() as connection:
        assert connection.execute("SELECT count(*) FROM hub.metric_rollup_cursor").fetchone() == (1,)


def test_the_jobs_are_registered_and_run(hub: HubHarness, migrated_db: HubDatabase) -> None:
    found = {job.name: job for job in concat_sequences(JOBS) if isinstance(job, Job)}
    assert found["monitoring.rollup"].interval_seconds == 300
    assert found["monitoring.metrics_frames"].interval_seconds == 15
    assert found["monitoring.session_counts"].interval_seconds == 10
    sample(hub, 0)
    assert jobs.run_rollup(hub.app.state.hub).rolled_up == 1
    # the fold of the open sessions' counts (V57): a pending delta row goes into the totals
    wg = new_id()
    with migrated_db.admin() as admin:
        admin.execute("INSERT INTO hub.session_open_delta (wg_id, vm_id, sessions) VALUES (%s, '', 2)", (wg,))
    assert jobs.run_session_counts(hub.app.state.hub) == 1
    with hub.pool.connection() as connection:
        assert connection.execute("SELECT count(*) FROM hub.session_open_delta").fetchone() == (0,)
        assert connection.execute(
            "SELECT vm_id, sessions FROM hub.session_open_count WHERE wg_id = %s", (wg,)
        ).fetchall() == [("", 2)]
