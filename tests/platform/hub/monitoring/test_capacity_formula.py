"""U-HUB-monitoring (device capacity charts, 08-monitoring.md section 6.3): the owner's formula of the free device
capacity (`device_free`, `total_free`), the reason of a missing total (`total_missing`), the per-person sums of the
runner usage (`people_of`), the window of a range and the parsing of `org` and `range` - pure functions of
`agent_hub.monitoring.capacity`."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import pytest

from agent_hub.errors import HubError
from agent_hub.monitoring.capacity import (
    MISSING_MAX,
    RANGES,
    Counted,
    Measured,
    Member,
    Window,
    device_free,
    parse_org,
    parse_window,
    people_of,
    total_free,
    total_missing,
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


def test_total_free_of_one_device_is_its_own_free_share() -> None:
    assert total_free([(8, 0.8)]) == pytest.approx(80.0, abs=1e-12)
    assert total_free([(28, 0.799)]) == pytest.approx(79.9, abs=1e-12)


def test_identical_devices_keep_their_free_share_however_many_there_are() -> None:
    # the product made eight devices 80 % free 0.8 ** 8 = 16.8 % free together
    for count in (1, 2, 8, 50):
        assert total_free([(12, 0.8)] * count) == pytest.approx(80.0, abs=1e-12), count


def test_total_free_weights_each_device_by_its_cores() -> None:
    # 8 cores half free and 24 cores wholly free: (4 + 24) / 32
    assert total_free([(8, 0.5), (24, 1.0)]) == 87.5
    assert total_free([(24, 1.0), (8, 0.5)]) == 87.5
    # the same shares at equal sizes are their plain mean
    assert total_free([(8, 0.5), (8, 1.0)]) == 75.0
    assert total_free([(4, 0.25), (4, 0.75), (8, 1.0)]) == 75.0


def test_one_saturated_device_lowers_the_total_by_its_weight_only() -> None:
    # the product made the whole step 0 for one device at full CPU or RAM
    assert total_free([(8, 0.9), (8, 0.0), (16, 0.8)]) == pytest.approx(62.5)
    assert total_free([(8, 0.0)]) == 0.0


def test_all_busy_is_zero_and_all_free_is_a_hundred() -> None:
    assert total_free([(8, 0.0), (24, 0.0), (2, 0.0)]) == 0.0
    assert total_free([(8, 1.0), (24, 1.0), (2, 1.0)]) == 100.0


def test_the_owners_snapshot_of_eight_devices() -> None:
    """The snapshot of the owner's report (2026-12-16): cores and free percent per device. The product over the devices
    said 2.56 %, the core-weighted average says 62.93 %."""
    snapshot = [(28, 79.9), (28, 82.3), (18, 74.1), (18, 67.2), (18, 57.8), (12, 66.4), (36, 38.9), (36, 52.4)]
    shares = [(cpus, percent / 100) for cpus, percent in snapshot]
    assert 100 * math.prod(free for _, free in shares) == pytest.approx(2.56, abs=0.005)
    # sum(cpus x percent) = 12 209 over 194 cores
    assert total_free(shares) == pytest.approx(12_209 / 194, abs=1e-9)
    assert round(total_free(shares) or 0, 2) == 62.93


def test_total_free_does_not_depend_on_the_order_of_the_devices() -> None:
    shares = [(28, 0.799), (36, 0.389), (12, 0.664), (18, 0.578), (28, 0.823)]
    assert total_free(shares) == total_free(list(reversed(shares))) == total_free(sorted(shares))


def test_total_free_has_gaps_never_zero_or_hundred() -> None:
    # no device available in the step
    assert total_free([]) is None
    # an available device without a figure: the average without it would claim the rest for the whole
    assert total_free([(8, 0.5), (8, None)]) is None
    assert total_free([(8, None)]) is None


@pytest.mark.parametrize("cpus", [None, 0, -4])
def test_a_device_without_a_positive_weight_makes_a_gap_never_a_silent_zero(cpus: int | None) -> None:
    # `device_free` gives no figure without positive CPUs; a pair that has one anyway is refused all the same
    assert total_free([(8, 0.5), (cpus, 0.9)]) is None
    assert total_free([(cpus, 0.9)]) is None


# --- total_missing ---


def _member(index: int, cpus: int | None, name: str | None = None) -> Member:
    return Member(f"01930014-0000-7000-8000-0000000001{index:02d}", name, cpus, ())


def test_total_missing_is_null_while_every_step_with_a_device_has_a_total() -> None:
    devices = [_member(0, 8)]
    # a step with a total and a step without an available device
    assert total_missing(devices, [([(8, 0.5)], []), ([], [])], [50.0, None]) is None
    assert total_missing([], [([], [])], [None]) is None


@pytest.mark.parametrize(
    ("cpus", "reason"), [(None, "no_cores"), (0, "no_cores"), (-4, "no_cores"), (8, "no_measurement")]
)
def test_total_missing_names_the_reason_of_each_device(cpus: int | None, reason: str) -> None:
    devices = [_member(0, 4, "Mac mini M6"), _member(1, cpus)]
    steps: list[Counted] = [([(4, 0.5), (cpus, None)], [1]), ([(4, 0.5)], [])]
    assert total_missing(devices, steps, [None, 50.0]) == {
        "steps": 1,
        "all": False,
        "devices": [{"device_id": devices[1].device_id, "reason": reason, "steps": 1}],
        "devices_total": 1,
    }


def test_total_missing_orders_by_steps_then_by_the_device_list_and_cuts() -> None:
    devices = [_member(index, None if index % 2 else 4, "M6" if index == 0 else None) for index in range(13)]
    # device `index` has no figure in the first `index % 4 + 1` of four steps; none of them has a total
    steps: list[Counted] = [
        ([(None, None)] * 13, [index for index in range(13) if index % 4 + 1 > step]) for step in range(4)
    ]
    found = total_missing(devices, steps, [None] * 4)
    assert found is not None
    assert (found["steps"], found["all"], found["devices_total"]) == (4, True, 13)
    assert len(found["devices"]) == MISSING_MAX
    ids = [device.device_id for device in devices]
    assert [ids.index(device["device_id"]) for device in found["devices"]] == [3, 7, 11, 2, 6, 10, 1, 5, 9, 0]
    assert [device["steps"] for device in found["devices"]] == [4, 4, 4, 3, 3, 3, 2, 2, 2, 1]
    assert found["devices"][-1] == {"device_id": ids[0], "name_hint": "M6", "reason": "no_measurement", "steps": 1}
    assert found["devices"][0]["reason"] == "no_cores"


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
