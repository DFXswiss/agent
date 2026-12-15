"""U-HUB-monitoring (device capacity charts, 08-monitoring.md section 6.3): the owner's formula of the free device
capacity (`device_free`, `total_free`), the per-person sums of the runner usage (`people_of`), the window of a range
and the parsing of `org` and `range` - pure functions of `agent_hub.monitoring.capacity`."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from agent_hub.errors import HubError
from agent_hub.monitoring.capacity import (
    RANGES,
    Measured,
    Window,
    device_free,
    parse_org,
    parse_window,
    people_of,
    total_free,
)
from agent_hub.monitoring.rollup import RAW_RETENTION

NOW = datetime(2026, 12, 14, 12, 7, 30, tzinfo=UTC)
ALICE = "01930014-0000-7000-8000-000000000011"
BOB = "01930014-0000-7000-8000-000000000012"
CAROL = "01930014-0000-7000-8000-000000000013"


# --- device_free ---


def test_device_free_is_the_product_of_free_cpu_and_free_ram() -> None:
    # 4 of 8 cores (CPU 50 %), 1 of 4 GB (RAM 25 %): 0.5 x 0.75
    assert device_free(4.0, 8, 1000, 4000) == 0.375
    assert device_free(0.0, 8, 0, 4000) == 1.0
    assert device_free(2.0, 8, 3000, 4000) == pytest.approx(0.75 * 0.25)


def test_a_device_at_full_cpu_or_full_ram_is_not_free() -> None:
    assert device_free(8.0, 8, 1000, 4000) == 0.0
    assert device_free(1.0, 8, 4000, 4000) == 0.0
    assert device_free(8.0, 8, 4000, 4000) == 0.0


@pytest.mark.parametrize(
    ("cpu_ratio", "cpus", "used", "limit"),
    [
        (None, 8, 1000, 4000),  # no CPU measured
        (1.0, None, 1000, 4000),  # the capacity names no CPUs
        (1.0, 0, 1000, 4000),  # no positive whole
        (9.0, 8, 1000, 4000),  # more than the device's CPUs: the values do not fit together
        (1.0, 8, None, 4000),  # no memory measured
        (1.0, 8, 1000, None),
        (1.0, 8, 1000, 0),
        (1.0, 8, 5000, 4000),
    ],
)
def test_a_device_without_a_figure_has_no_free_value(
    cpu_ratio: float | None, cpus: int | None, used: float | None, limit: float | None
) -> None:
    assert device_free(cpu_ratio, cpus, used, limit) is None


# --- total_free ---


def test_total_free_is_the_product_over_the_available_devices_in_percent() -> None:
    assert total_free([0.5]) == 50.0
    assert total_free([0.5, 0.75]) == 37.5
    assert total_free([0.25, 0.75, 1.0]) == 18.75
    assert total_free([1.0, 1.0]) == 100.0
    # one device at full CPU or RAM makes the whole step 0
    assert total_free([0.9, 0.0, 0.8]) == 0.0


def test_total_free_has_gaps_never_zero_or_hundred() -> None:
    # no device available in the step
    assert total_free([]) is None
    # an available device without a figure: the product without it would claim it free
    assert total_free([0.5, None]) is None
    assert total_free([None]) is None


# --- people_of ---


def test_people_of_sums_per_person_and_orders_by_core_seconds() -> None:
    found = people_of(
        [
            Measured(ALICE, "session", 600.0, 300),
            Measured(BOB, "workvm", 900.0, 600),
            Measured(ALICE, "workvm", 1200.0, 300),
            Measured(BOB, "session", 900.0, 300),
            Measured(CAROL, "session", 0.0, 15),
        ],
        3600,
    )
    assert found["people"] == [
        {
            "user_id": ALICE,
            "core_seconds": 1800.0,
            "measured_seconds": 600,
            "session_core_seconds": 600.0,
            "workvm_core_seconds": 1200.0,
            "sessions": 1,
            "workvms": 1,
            "mean_cores": 0.5,
            "share": 0.5,
        },
        {
            "user_id": BOB,
            "core_seconds": 1800.0,
            "measured_seconds": 900,
            "session_core_seconds": 900.0,
            "workvm_core_seconds": 900.0,
            "sessions": 1,
            "workvms": 1,
            "mean_cores": 0.5,
            "share": 0.5,
        },
        {
            "user_id": CAROL,
            "core_seconds": 0.0,
            "measured_seconds": 15,
            "session_core_seconds": 0.0,
            "workvm_core_seconds": None,
            "sessions": 1,
            "workvms": 0,
            "mean_cores": 0.0,
            "share": 0.0,
        },
    ]
    assert found["total"] == {
        "people": 3,
        "core_seconds": 3600.0,
        "measured_seconds": 1515,
        "sessions": 3,
        "workvms": 2,
        "mean_cores": 1.0,
    }


def test_people_of_sums_given_per_person_and_kind_equal_those_per_entity() -> None:
    """`measured` gives the sums of a person's sessions and of its work VMs with their count."""
    each = people_of([Measured(BOB, "workvm", 30.0, 15), Measured(BOB, "workvm", 60.0, 30)], 300)
    summed = people_of([Measured(BOB, "workvm", 90.0, 45, entities=2)], 300)
    assert summed == each


def test_people_of_a_person_with_work_vms_only() -> None:
    found = people_of([Measured(BOB, "workvm", 30.0, 15), Measured(BOB, "workvm", 60.0, 30)], 300)
    assert found["people"][0] | {"mean_cores": None} == {
        "user_id": BOB,
        "core_seconds": 90.0,
        "measured_seconds": 45,
        "session_core_seconds": None,
        "workvm_core_seconds": 90.0,
        "sessions": 0,
        "workvms": 2,
        "mean_cores": None,
        "share": 1.0,
    }
    assert found["people"][0]["mean_cores"] == 0.3


def test_people_of_nothing_measured_is_null_never_zero() -> None:
    assert people_of([], 3600) == {
        "people": [],
        "total": {
            "people": 0,
            "core_seconds": None,
            "measured_seconds": 0,
            "sessions": 0,
            "workvms": 0,
            "mean_cores": None,
        },
    }
    # measured, but no core used at all: the shares are 0, not a division by zero
    zero = people_of([Measured(ALICE, "session", 0.0, 15)], 3600)
    assert (zero["people"][0]["share"], zero["total"]["core_seconds"], zero["total"]["mean_cores"]) == (0.0, 0.0, 0.0)


# --- window and parameters ---


@pytest.mark.parametrize(
    ("range_id", "length", "step", "rollup"),
    [
        ("1h", 3600, 300, False),
        ("5h", 18_000, 300, False),
        ("24h", 86_400, 300, True),
        ("7d", 604_800, 1800, True),
        ("30d", 2_592_000, 7200, True),
        ("90d", 7_776_000, 21_600, True),
    ],
)
def test_the_window_of_every_range(range_id: str, length: int, step: int, rollup: bool) -> None:
    assert RANGES[range_id] == (length, step)
    window = parse_window(range_id, NOW)
    # ends with the step holding the clock, aligned to the step
    assert window.start < window.end
    assert window.end - timedelta(seconds=step) <= NOW < window.end
    assert window.end.timestamp() % step == 0
    assert (window.seconds, window.step, window.rollup) == (length, step, rollup)
    assert window.points == length // step
    assert window.rollup is (window.start < NOW - RAW_RETENTION)
    moments = window.moments()
    assert (len(moments), moments[0]) == (window.points, window.json()["from"])
    assert window.json() == {
        "from": window.json()["from"],
        "to": window.end.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "step": step,
        "rollup": rollup,
    }


def test_a_window_counts_a_partial_step() -> None:
    window = Window(NOW, NOW + timedelta(seconds=301), 300, False)
    assert window.points == 2


@pytest.mark.parametrize("text", [None, "", "6h", "1H", "15m", " 1h"])
def test_a_range_out_of_the_list_is_refused(text: str | None) -> None:
    with pytest.raises(HubError) as refused:
        parse_window(text, NOW)
    assert (refused.value.code, refused.value.detail) == ("request_invalid", {"pointers": ["/range"]})


@pytest.mark.parametrize(
    "text", [None, "", "org", "01930014-0000-7000-8000-00000000001A", "{01930014-0000-7000-8000-000000000011}"]
)
def test_an_org_out_of_form_is_refused(text: str | None) -> None:
    with pytest.raises(HubError) as refused:
        parse_org(text)
    assert (refused.value.code, refused.value.detail) == ("request_invalid", {"pointers": ["/org"]})


def test_an_org_in_canonical_form() -> None:
    assert str(parse_org(ALICE)) == ALICE
