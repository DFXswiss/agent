"""U-HUB-monitoring (two-hour rollups, migration 20261214200254_metric_rollup_2h): the rollup pass fills
`metric_rollup_2h` from the 5-minute rollups of every two-hour bucket a received sample touches, back-fills the history
in bounded, restartable steps, and the readers' plans use the two-hour rows only where they are complete
(08-monitoring.md section 6.3, `agent_hub.monitoring.rollup`, `agent_hub.monitoring.capacity`)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from agent_hub.monitoring import capacity, rollup
from agent_hub.monitoring.capacity import Plan, Window, device_plan, progress, usage_plan
from agent_hub.monitoring.rollup import (
    COARSE_BACKFILL,
    COARSE_SECONDS,
    NEVER,
    ROLLUP_RETENTION,
    backfill_coarse,
    coarse_start,
    roll_up,
)
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.monitoring.support import insert_sample
from tests.platform.hub.orgs.support import new_id

T0 = datetime(2026, 11, 21, 8, 0, tzinfo=UTC)
"""A two-hour bucket start, 4 hours before the test hub's clock."""
DEVICE = new_id()
SESSION = new_id()
COLUMNS = (
    "device_id, samples, cpu_samples, cpu_sum, mem_used_samples, mem_used_sum, mem_limit_samples, mem_limit_sum,"
    " cpu_seconds, cpu_core_seconds"
)


def coarse_rows(hub: HubHarness) -> dict[tuple[str, str, datetime], tuple[Any, ...]]:
    with hub.pool.connection() as connection:
        rows = connection.execute(
            f"SELECT entity_kind, entity_id, ts, {COLUMNS} FROM hub.metric_rollup_2h ORDER BY 1, 2, 3"
        ).fetchall()
    return {(row[0], row[1], row[2]): tuple(row[3:]) for row in rows}


def cursor(hub: HubHarness) -> datetime | None:
    with hub.pool.connection() as connection:
        row = connection.execute("SELECT coarse_before FROM hub.metric_rollup_cursor WHERE id = 1").fetchone()
    assert row is not None
    return row[0]  # type: ignore[no-any-return]


def five_minute(hub: HubHarness, kind: str, entity: str, ts: datetime, *, samples: int, cpu: float | None) -> None:
    """A 5-minute rollup row as the rollup pass writes it (with memory 1000 of 4000 bytes)."""
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.metric_rollup (entity_kind, entity_id, ts, device_id, samples, cpu_ratio_avg,"
            " mem_used_bytes_avg, mem_limit_bytes_avg, reachable, state) VALUES (%s, %s, %s, %s, %s, %s, 1000, 4000,"
            " true, 'running')",
            (kind, entity, ts, DEVICE, samples, cpu),
        )


def test_coarse_start() -> None:
    assert COARSE_SECONDS == 7200
    assert coarse_start(T0 + timedelta(seconds=7199, microseconds=999999)) == T0
    assert coarse_start(T0 + timedelta(seconds=7200)) == T0 + timedelta(hours=2)


def test_the_pass_fills_the_two_hour_buckets_its_samples_touch(hub: HubHarness) -> None:
    # device: two samples in 08:00 (CPU 0.5 and 1.5), one in 09:55 without CPU; the session: 21 samples in one
    # 5-minute bucket (more than 300 s of samples: covered 300 s) and one in 10:00 (the next two-hour bucket)
    insert_sample(hub, "device", DEVICE, T0, DEVICE, cpu_ratio=0.5, mem_used_bytes=1000, mem_limit_bytes=4000)
    insert_sample(hub, "device", DEVICE, T0 + timedelta(seconds=15), DEVICE, cpu_ratio=1.5, mem_used_bytes=3000)
    insert_sample(hub, "device", DEVICE, T0 + timedelta(minutes=115), DEVICE, cpu_ratio=None, mem_used_bytes=None)
    for index in range(21):
        insert_sample(hub, "session", SESSION, T0 + timedelta(seconds=10 * index), DEVICE, cpu_ratio=2.0)
    insert_sample(hub, "session", SESSION, T0 + timedelta(hours=2), DEVICE, cpu_ratio=1.0)
    # a workgroup VM has no two-hour rows; a stopped work VM's samples reach no rollup
    insert_sample(hub, "vm", "vm-0a1b2c3d", T0, DEVICE, cpu_ratio=7.0)
    insert_sample(hub, "workvm", "wvm-0a1b2c3d", T0, DEVICE, cpu_ratio=3.0, state="stopped", session_id=SESSION)
    with hub.pool.connection() as connection:
        connection.execute("UPDATE hub.metric_rollup_cursor SET coarse_before = %s WHERE id = 1", (NEVER,))
        result = roll_up(connection, hub.clock())
    assert (result.coarse, result.backfilled) == (3, 0)
    found = coarse_rows(hub)
    assert set(found) == {
        ("device", DEVICE, T0),
        ("session", SESSION, T0),
        ("session", SESSION, T0 + timedelta(hours=2)),
    }
    device = found[("device", DEVICE, T0)]
    # samples 3; CPU 2 samples averaging 1.0 -> sum 2.0; memory 2 used (avg 2000) and 3 present (4000 each)
    assert device[1:3] == (3, 2)
    assert device[3] == Decimal("2")
    assert device[4:8] == (2, Decimal("4000"), 3, Decimal("12000"))
    # CPU seconds: the 08:00 bucket covers 30 s (its CPU is measured); 09:55 has no CPU value
    assert (device[8], device[9]) == (30, Decimal("30"))
    session = found[("session", SESSION, T0)]
    assert (session[1], session[2], session[8], session[9]) == (21, 21, 300, Decimal("600"))
    assert str(session[0]) == DEVICE
    # a late sample of the same bucket recomputes the row, idempotently
    insert_sample(hub, "device", DEVICE, T0 + timedelta(minutes=5), DEVICE, cpu_ratio=1.0, mem_used_bytes=2000)
    with hub.pool.connection() as connection:
        roll_up(connection, hub.clock())
    assert coarse_rows(hub)[("device", DEVICE, T0)][1:4] == (4, 3, Decimal("3"))


def test_a_late_sample_never_replaces_the_sums_of_a_bucket_beyond_the_rollup_retention(hub: HubHarness) -> None:
    """The 5-minute rollups of a bucket that starts before the rollup retention are partly gone from the live table:
    its two-hour row keeps its complete sums; a bucket within the retention is recomputed."""
    now = hub.clock()
    old = coarse_start(now - ROLLUP_RETENTION) - timedelta(seconds=COARSE_SECONDS)
    recent = coarse_start(now - ROLLUP_RETENTION) + timedelta(seconds=COARSE_SECONDS)
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.metric_rollup_cursor SET coarse_before = %s WHERE id = 1", (NEVER,))
        for bucket in (old, recent):
            connection.execute(
                f"INSERT INTO hub.metric_rollup_2h (entity_kind, entity_id, ts, {COLUMNS})"
                " VALUES ('device', %s, %s, %s, 99, 99, 99, 0, NULL, 0, NULL, 300, 300)",
                (DEVICE, bucket, DEVICE),
            )
    for bucket in (old, recent):
        insert_sample(hub, "device", DEVICE, bucket + timedelta(minutes=1), DEVICE, cpu_ratio=1.0)
    with hub.pool.connection() as connection:
        result = roll_up(connection, now)
    assert result.coarse == 1
    found = coarse_rows(hub)
    assert found[("device", DEVICE, old)][1:4] == (99, 99, Decimal("99"))
    assert found[("device", DEVICE, recent)][1:4] == (1, 1, Decimal("1"))


def test_the_back_fill_walks_backwards_in_bounded_restartable_steps(hub: HubHarness) -> None:
    now = hub.clock()
    first_end = coarse_start(now) + timedelta(seconds=COARSE_SECONDS)
    # 5-minute rollups 1 hour, 3 days and 5 days before the clock
    for age in (timedelta(hours=1), timedelta(days=3), timedelta(days=5)):
        five_minute(hub, "device", DEVICE, rollup.bucket_start(now - age), samples=20, cpu=1.0)
    five_minute(hub, "vm", "vm-0a1b2c3d", rollup.bucket_start(now - timedelta(days=9)), samples=20, cpu=1.0)

    def step(*, fail: bool = False) -> int:
        with hub.pool.connection() as connection, connection.transaction():
            written = backfill_coarse(connection, now)
            if fail:
                raise RuntimeError("the pass failed")
        return written

    assert cursor(hub) is None
    assert step() == 1
    assert cursor(hub) == first_end - COARSE_BACKFILL
    # a step that fails moves nothing: the next one does the same buckets
    with pytest.raises(RuntimeError, match="the pass failed"):
        step(fail=True)
    assert cursor(hub) == first_end - COARSE_BACKFILL
    assert len(coarse_rows(hub)) == 1
    assert step() == 1  # 3 days back
    assert step() == 1  # 5 days back: down to the oldest row's bucket
    assert cursor(hub) == coarse_start(rollup.bucket_start(now - timedelta(days=5)))
    assert step() == 0  # nothing older (the VM's row is no entity of the table)
    assert cursor(hub) == NEVER
    assert step() == 0  # done
    assert cursor(hub) == NEVER
    assert len(coarse_rows(hub)) == 3


def test_progress_names_the_rollups_and_the_back_fill(hub: HubHarness) -> None:
    with hub.pool.connection() as connection:
        connection.execute("UPDATE hub.metric_rollup_cursor SET received_through = %s WHERE id = 1", (NEVER,))
        assert progress(connection) == (None, None)
        moment = T0 + timedelta(minutes=7)
        connection.execute(
            "UPDATE hub.metric_rollup_cursor SET received_through = %s, coarse_before = %s WHERE id = 1", (moment, T0)
        )
        assert progress(connection) == (T0 + timedelta(minutes=5), T0)
        # a database whose cursor row the first pass has not inserted yet (in a test transaction only)
        with connection.transaction(force_rollback=True):
            connection.execute("DELETE FROM hub.metric_rollup_cursor")
            assert progress(connection) == (None, None)


# --- the plans ---

DAY = datetime(2026, 11, 21, tzinfo=UTC)


def window(hours: float, step: int, *, rollup_: bool = True, start: datetime = DAY) -> Window:
    return Window(start, start + timedelta(hours=hours), step, rollup_)


def h(hours: float) -> datetime:
    return DAY + timedelta(hours=hours)


def test_the_device_plan() -> None:
    raw = window(1, 300, rollup_=False)
    assert device_plan(raw, h(1), NEVER) == Plan(None, (), (raw.start, raw.end))
    # 24h and 7d: the 5-minute rollups, whatever the back-fill (the rollup pass beyond the window)
    assert device_plan(window(24, 300), h(30), NEVER) == Plan(None, ((h(0), h(24)),), None)
    assert device_plan(window(168, 1800), h(168), NEVER) == Plan(None, ((h(0), h(168)),), None)
    # 30d and 90d: the two-hour rollups where complete, the 5-minute rollups before
    assert device_plan(window(48, 7200), h(48), None) == Plan(None, ((h(0), h(48)),), None)
    assert device_plan(window(48, 7200), h(48), NEVER) == Plan((h(0), h(48)), (), None)
    assert device_plan(window(48, 21_600), h(48), h(12)) == Plan((h(12), h(48)), ((h(0), h(12)),), None)
    assert device_plan(window(48, 7200), h(48), h(48)) == Plan(None, ((h(0), h(48)),), None)
    # after the bucket the rollup pass reached: the raw samples as rollups (`tail`); before the first pass all of it
    assert device_plan(window(24, 300), h(23.75), NEVER) == Plan(
        None, ((h(0), h(23.75)),), None, None, (h(23.75), h(24))
    )
    assert device_plan(window(48, 7200), h(47), NEVER) == Plan(
        (h(0), h(46)), ((h(46), h(47)),), None, None, (h(47), h(48))
    )
    assert device_plan(window(24, 300), None, NEVER) == Plan(None, (), None, None, (h(0), h(24)))


def usage(w: Window, rolled: datetime | None, complete: datetime | None) -> Plan:
    """The usage plan of a window of 5-minute steps by a clock in its last step, as `parse_window` gives it."""
    return usage_plan(w, w.end - timedelta(minutes=1), rolled, complete)


def test_the_usage_plan() -> None:
    # before the first pass: everything raw
    assert usage(window(1, 300, rollup_=False), None, None) == Plan(None, (), (h(0), h(1)))
    # the pass reached 00:50: rollups before, raw after; no complete two-hour bucket in the hour
    assert usage(window(1, 300, rollup_=False), h(50 / 60), NEVER) == Plan(
        None, ((h(0), h(50 / 60)),), (h(50 / 60), h(1))
    )
    # the pass beyond the window: no raw part
    assert usage(window(24, 300), h(30), NEVER) == Plan((h(0), h(24)), (), None)
    # a window starting within a two-hour bucket: 5-minute edges on both sides, the whole buckets between; the pass
    # 1.75 hours behind the window's end: its newest hour raw, the 45 minutes before pending
    start = h(1.5)
    assert usage(window(24, 300, start=start), h(23.75), NEVER) == Plan(
        (h(2), h(22)), ((h(1.5), h(2)), (h(22), h(23.75))), (h(24.5), h(25.5)), pending=(h(23.75), h(24.5))
    )
    assert usage(window(24, 300, start=start), h(24.75), NEVER) == Plan(
        (h(2), h(24)), ((h(1.5), h(2)), (h(24), h(24.75))), (h(24.75), h(25.5))
    )
    # the back-fill has not reached the window's start yet; nothing complete at all
    assert usage(window(24, 300), h(24), h(6)) == Plan((h(6), h(24)), ((h(0), h(6)),), None)
    assert usage(window(24, 300), h(24), None) == Plan(None, ((h(0), h(24)),), None)
    # the pass before the window: all raw
    assert usage(window(1, 300, start=h(3)), h(1), NEVER) == Plan(None, (), (h(3), h(4)))
    # a raw part longer than `RAW_SPAN`: only the newest hour raw, the rest after the pass pending (V34)
    assert usage(window(5, 300, rollup_=False), None, None) == Plan(None, (), (h(4), h(5)), pending=(h(0), h(4)))
    assert usage(window(5, 300, rollup_=False), h(1), NEVER) == Plan(
        None, ((h(0), h(1)),), (h(4), h(5)), pending=(h(1), h(4))
    )
    assert usage(window(24, 300), h(20), NEVER) == Plan((h(0), h(20)), (), (h(23), h(24)), pending=(h(20), h(23)))
    # exactly the newest hour after the pass: nothing pending
    assert usage(window(5, 300, rollup_=False), h(4), NEVER) == Plan((h(0), h(4)), (), (h(4), h(5)))


@pytest.mark.parametrize(("days", "step"), [(30, 7_200), (90, 21_600)])
def test_the_raw_hour_of_the_usage_plan_ends_at_the_clock(days: int, step: int) -> None:
    """`30d` and `90d` end with the step holding the clock, up to 2 or 6 hours ahead of it (Review 2 of #1437): with
    the clock in the first hour of that step and the pass 10 minutes back nothing is pending and the raw part starts at
    the pass, as before #1437; with the pass 3 hours back the raw hour ends at the end of the clock's 5-minute
    bucket, not at the window's end."""
    w = window(days * 24, step)
    now = w.end - timedelta(seconds=step) + timedelta(minutes=10)
    rolled = now - timedelta(minutes=10)
    assert usage_plan(w, now, rolled, NEVER) == Plan((w.start, rolled), (), (rolled, w.end))
    lagging = rolled - timedelta(hours=3) + timedelta(minutes=10)
    raw_from = now + timedelta(minutes=5) - timedelta(hours=1)
    assert usage_plan(w, now, lagging, NEVER) == Plan(
        (w.start, lagging - timedelta(hours=1, minutes=10)),
        ((lagging - timedelta(hours=1, minutes=10), lagging),),
        (raw_from, w.end),
        pending=(lagging, raw_from),
    )


def test_parts_of_a_plan() -> None:
    parts, bounds = capacity._parts(Plan((h(2), h(4)), ((h(0), h(2)),), (h(4), h(5))))
    assert [(source, start) for source, _, start in parts] == [
        ("coarse", "from_0"),
        ("fine", "from_1"),
        ("raw", "from_2"),
    ]
    assert bounds == {"from_0": h(2), "to_0": h(4), "from_1": h(0), "to_1": h(2), "from_2": h(4), "to_2": h(5)}
