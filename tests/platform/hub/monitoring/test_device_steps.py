"""U-HUB-monitoring (device steps of the capacity chart, migration 20261214230136_device_capacity_step): the rollup pass
fills `device_capacity_step` from the 5-minute rollups of every step a received device sample touches, back-fills the
history in bounded, restartable steps, and the free capacity reads the steps only where they are complete
(08-monitoring.md section 6.3, `agent_hub.monitoring.rollup`, `agent_hub.monitoring.capacity`)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_hub.monitoring import rollup
from agent_hub.monitoring.capacity import Plan, Window, device_plan, steps_progress
from agent_hub.monitoring.rollup import (
    COARSE_BACKFILL,
    DEVICE_STEPS,
    NEVER,
    ROLLUP_RETENTION,
    STEPS_SECONDS,
    backfill_steps,
    roll_up,
    steps_start,
)
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.monitoring.support import insert_sample
from tests.platform.hub.orgs.support import new_id

T0 = datetime(2026, 11, 21, 6, 0, tzinfo=UTC)
"""A start of every step length, 6 hours before the test hub's clock."""
DEVICE = new_id()


def steps(hub: HubHarness) -> dict[tuple[int, datetime], tuple[Any, ...]]:
    with hub.pool.connection() as connection:
        rows = connection.execute(
            "SELECT step, ts, cpu_ratio, mem_used_bytes, mem_limit_bytes FROM hub.device_capacity_step"
            " WHERE device_id = %s ORDER BY 1, 2",
            (DEVICE,),
        ).fetchall()
    return {(row[0], row[1]): tuple(row[2:]) for row in rows}


def bound(hub: HubHarness) -> datetime | None:
    with hub.pool.connection() as connection:
        return steps_progress(connection)


def five_minute(hub: HubHarness, ts: datetime, *, samples: int, cpu: float | None, kind: str = "device") -> None:
    """A 5-minute rollup row of the device as the rollup pass writes it (memory 1000 of 4000 bytes)."""
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.metric_rollup (entity_kind, entity_id, ts, device_id, samples, cpu_ratio_avg,"
            " mem_used_bytes_avg, mem_limit_bytes_avg, reachable, state) VALUES (%s, %s, %s, %s, %s, %s, 1000, 4000,"
            " true, 'active')",
            (kind, DEVICE, ts, DEVICE, samples, cpu),
        )


def test_the_step_lengths() -> None:
    assert DEVICE_STEPS == (300, 1800, 7200, 21600)
    assert all(STEPS_SECONDS % length == 0 for length in DEVICE_STEPS)
    assert COARSE_BACKFILL.total_seconds() % STEPS_SECONDS == 0
    assert steps_start(T0 + timedelta(seconds=STEPS_SECONDS - 1)) == T0


def test_the_pass_fills_the_steps_its_device_samples_touch(hub: HubHarness) -> None:
    # 08:00: two samples (CPU 0.5 and 1.5, memory 1000 and 3000 of 4000); 08:05: one without CPU and memory
    insert_sample(
        hub, "device", DEVICE, T0 + timedelta(hours=2), DEVICE, cpu_ratio=0.5, mem_used_bytes=1000, mem_limit_bytes=4000
    )
    insert_sample(
        hub,
        "device",
        DEVICE,
        T0 + timedelta(hours=2, seconds=15),
        DEVICE,
        cpu_ratio=1.5,
        mem_used_bytes=3000,
        mem_limit_bytes=4000,
    )
    insert_sample(
        hub,
        "device",
        DEVICE,
        T0 + timedelta(hours=2, minutes=5),
        DEVICE,
        cpu_ratio=None,
        mem_used_bytes=None,
        mem_limit_bytes=4000,
    )
    # a session's samples make no device step
    insert_sample(hub, "session", new_id(), T0, DEVICE, cpu_ratio=1.0)
    with hub.pool.connection() as connection:
        connection.execute("UPDATE hub.metric_rollup_cursor SET steps_before = %s WHERE id = 1", (NEVER,))
        result = roll_up(connection, hub.clock())
    assert (result.steps, result.steps_backfilled) == (2 + 1 + 1 + 1, 0)
    found = steps(hub)
    eight = T0 + timedelta(hours=2)
    assert found == {
        (300, eight): (1.0, 2000.0, 4000.0),
        (300, eight + timedelta(minutes=5)): (None, None, 4000.0),
        (1800, eight): (1.0, 2000.0, 4000.0),
        (7200, eight): (1.0, 2000.0, 4000.0),
        (21600, T0): (1.0, 2000.0, 4000.0),
    }
    # a late sample of the same steps recomputes them, idempotently
    insert_sample(
        hub,
        "device",
        DEVICE,
        eight + timedelta(minutes=6),
        DEVICE,
        cpu_ratio=4.0,
        mem_used_bytes=4000,
        mem_limit_bytes=4000,
    )
    with hub.pool.connection() as connection:
        roll_up(connection, hub.clock())
    # 08:05 now holds 2 samples at 4.0 cores and 4000 bytes: (1.0 x 2 + 4.0 x 2) / 4, (2000 x 2 + 4000 x 2) / 4
    assert steps(hub)[(1800, eight)] == (2.5, 3000.0, 4000.0)


def test_a_late_sample_never_replaces_a_step_beyond_the_rollup_retention(hub: HubHarness) -> None:
    now = hub.clock()
    old = steps_start(now - ROLLUP_RETENTION) - timedelta(seconds=STEPS_SECONDS)
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.metric_rollup_cursor SET steps_before = %s WHERE id = 1", (NEVER,))
        connection.execute(
            "INSERT INTO hub.device_capacity_step (device_id, step, ts, cpu_ratio) VALUES (%s, 21600, %s, 9.0)",
            (DEVICE, old),
        )
    insert_sample(hub, "device", DEVICE, old + timedelta(minutes=1), DEVICE, cpu_ratio=1.0)
    with hub.pool.connection() as connection:
        roll_up(connection, now)
    assert steps(hub)[(21600, old)] == (9.0, None, None)


def test_the_back_fill_walks_backwards_in_bounded_restartable_steps(hub: HubHarness) -> None:
    now = hub.clock()
    first_end = steps_start(now) + timedelta(seconds=STEPS_SECONDS)
    for age in (timedelta(hours=1), timedelta(days=3), timedelta(days=5)):
        five_minute(hub, rollup.bucket_start(now - age), samples=20, cpu=1.0)
    five_minute(hub, rollup.bucket_start(now - timedelta(days=9)), samples=20, cpu=1.0, kind="vm")

    def step(*, fail: bool = False) -> int:
        with hub.pool.connection() as connection, connection.transaction():
            written = backfill_steps(connection, now)
            if fail:
                raise RuntimeError("the pass failed")
        return written

    assert bound(hub) is None
    assert step() == 4  # one row per step length
    assert bound(hub) == first_end - COARSE_BACKFILL
    with pytest.raises(RuntimeError, match="the pass failed"):
        step(fail=True)
    assert bound(hub) == first_end - COARSE_BACKFILL
    assert len(steps(hub)) == 4
    assert step() == 4  # 3 days back
    assert step() == 4  # 5 days back: down to the oldest row's step
    assert bound(hub) == steps_start(rollup.bucket_start(now - timedelta(days=5)))
    assert step() == 0  # nothing older (the VM's row is no device's)
    assert bound(hub) == NEVER
    assert step() == 0
    assert len(steps(hub)) == 12


def test_steps_progress_without_a_cursor_row(hub: HubHarness) -> None:
    with hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        connection.execute("DELETE FROM hub.metric_rollup_cursor")
        assert steps_progress(connection) is None


# --- the plan of the free capacity ---

DAY = datetime(2026, 11, 21, tzinfo=UTC)


def h(hours: float) -> datetime:
    return DAY + timedelta(hours=hours)


def test_the_device_plan_with_the_device_steps() -> None:
    week = Window(h(0), h(168), 1800, True)
    rolled = h(168)  # the rollup pass reached the window's end
    assert device_plan(week, rolled, NEVER, None) == Plan(None, ((h(0), h(168)),), None)
    assert device_plan(week, rolled, NEVER, NEVER) == Plan(None, (), None, (h(0), h(168)))
    assert device_plan(week, rolled, NEVER, h(24)) == Plan(None, ((h(0), h(24)),), None, (h(24), h(168)))
    # nothing of the window complete yet
    assert device_plan(week, rolled, NEVER, h(168)) == Plan(None, ((h(0), h(168)),), None)
    # 90d: the steps where complete, before them the two-hour rollups
    quarter = Window(h(0), h(48), 21600, True)
    assert device_plan(quarter, h(48), NEVER, h(24)) == Plan((h(0), h(24)), (), None, (h(24), h(48)))
    # 30d: the steps once complete, the two-hour rollups before
    month = Window(h(0), h(48), 7200, True)
    assert device_plan(month, h(48), NEVER, NEVER) == Plan(None, (), None, (h(0), h(48)))
    assert device_plan(month, h(48), NEVER, None) == Plan((h(0), h(48)), (), None)
    # the pass reached 167:10: the steps up to the step holding it, the 5-minute rollups to it, the raw samples after
    edge = h(167 + 10 / 60)
    assert device_plan(week, edge, NEVER, NEVER) == Plan(None, ((h(167), edge),), None, (h(0), h(167)), (edge, h(168)))
    # the steps not reached before the step holding the edge: none of them
    assert device_plan(week, h(0.25), NEVER, NEVER) == Plan(None, ((h(0), h(0.25)),), None, None, (h(0.25), h(168)))
    # 90d with the pass inside the last step: the two-hour rollups before the steps, 5-minute rollups to the edge
    assert device_plan(quarter, h(47), NEVER, h(24)) == Plan(
        (h(0), h(24)), ((h(42), h(47)),), None, (h(24), h(42)), (h(47), h(48))
    )
