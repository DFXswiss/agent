"""U-HUB-fleet (one load figure per device, ADR-3035, `agent_hub.scheduler.load.load_use_json`): `load_use.pct` is
100 less the stored free figure (ADR-2020 D-2020-15), rounded up, with the resource that binds it; null without a
measurement and without a free figure (a device that reports no disk figures has none, and nothing falls back to the
CPU and memory); `fresh` follows the measurement's age; the same figure as `load.free` of the device lists."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from agent_hub.scheduler.core import LOAD_FRESH_SECONDS, Free, Load
from agent_hub.scheduler.load import load_json, load_use_json, stored_load, use_pct

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def measured(free: Free | None, age: float = 5.0) -> Load:
    return Load(score=70, measured_at=NOW - timedelta(seconds=age), cpu_use_pct=40, memory_use_pct=70, free=free)


@pytest.mark.parametrize(
    ("free", "pct", "binding"),
    [
        (Free(milli=250, binding="cpu", cpu_milli=250, memory_milli=600, disk_milli=900), 75, "cpu"),
        (Free(milli=70, binding="memory", cpu_milli=400, memory_milli=70, disk_milli=500), 93, "memory"),
        (Free(milli=1, binding="disk", cpu_milli=900, memory_milli=800, disk_milli=1), 100, "disk"),
        (Free(milli=1000, binding="cpu", cpu_milli=1000, memory_milli=1000, disk_milli=1000), 0, "cpu"),
        (Free(milli=0, binding="memory", cpu_milli=300, memory_milli=0, disk_milli=300), 100, "memory"),
    ],
)
def test_the_figure_is_the_use_of_the_binding_resource(free: Free, pct: int, binding: str) -> None:
    found = load_use_json(measured(free), NOW)
    assert found == {
        "pct": pct,
        "free_pct": 100 - pct,  # FLEET-FREE-CAPACITY: what the pages show
        "binding": binding,
        "measured_at": "2026-12-26T11:59:55.000Z",
        "fresh": True,
    }


@pytest.mark.parametrize(("milli", "pct"), [(1000, 0), (999, 1), (991, 1), (990, 1), (989, 2), (500, 50), (1, 100)])
def test_the_percent_is_rounded_up(milli: int, pct: int) -> None:
    """No rounding calls a device less loaded than its free figure says: 99.1 % free is 1 % in use."""
    assert use_pct(milli) == pct


def test_a_device_without_disk_figures_has_no_figure() -> None:
    """The disk share unknown: the free figure and its binding are None, so `load_use` is null - never the larger of
    the CPU and memory use, which `load.score_pct` already shows."""
    free = Free(milli=None, binding=None, cpu_milli=600, memory_milli=300, disk_milli=None)
    assert load_use_json(measured(free), NOW) is None
    # the device lists say the same: no free figure
    listed = load_json(measured(free), NOW)
    assert listed is not None
    assert listed["free"] is None


def test_without_a_measurement_or_a_free_figure_there_is_none() -> None:
    assert load_use_json(None, NOW) is None
    # a measurement from before the free figure (ADR-2020 D-2020-15) has none either
    assert load_use_json(measured(None), NOW) is None
    assert load_use_json(stored_load(None, None), NOW) is None


def test_a_stale_measurement_is_shown_as_stale() -> None:
    free = Free(milli=400, binding="cpu", cpu_milli=400, memory_milli=500, disk_milli=800)
    fresh = load_use_json(measured(free, age=LOAD_FRESH_SECONDS), NOW)
    stale = load_use_json(measured(free, age=LOAD_FRESH_SECONDS + 1), NOW)
    assert fresh is not None
    assert stale is not None
    assert (fresh["fresh"], stale["fresh"], stale["pct"]) == (True, False, 60)


@pytest.mark.parametrize("milli", [0, 1, 7, 250, 333, 999, 1000])
def test_the_same_figure_as_the_device_lists(milli: int) -> None:
    """`load_use.pct` is `100 * (1 - load.free)` rounded up, from the same stored measurement (`stored_load`)."""
    found = stored_load(55, NOW, milli, "disk", [30, 55, 900, 450, milli])
    listed, used = load_json(found, NOW), load_use_json(found, NOW)
    assert listed is not None
    assert used is not None
    assert listed["free_binding"] == used["binding"] == "disk"
    assert used["pct"] == -(-round((1 - listed["free"]) * 1000) // 10)
