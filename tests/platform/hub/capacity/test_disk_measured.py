"""The hub's room from a device's measured disk figures (`agent_hub.capacity.disk.binding_room_mib`, `judge_measured`;
contracts/changes/DISK-MEASURED.md, DISK-FREE.md, ADR-2928): the free space of every volume the VM lands on less its
reserve less what the hub promised since, against what a VM takes at its start. What the disks could still grow to and
what a start or the agent pool would give back decide nothing, and a legacy capped work volume binds only by what lands
on it."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.capacity import disk
from agent_hub.scheduler import diskroom
from agent_hub.scheduler.core import Capacity

GIB = 1024
RESERVE = 20
"""The least reserve of a volume in GiB (`diskroom.RESERVE_MIN_MIB`)."""


def measured(container: int, growth: int, work: tuple[int, int] | None = None, base: int = 0) -> dict[str, int]:
    found = {disk.CONTAINER_FREE: container * GIB, disk.CONTAINER_GROWTH: growth * GIB}
    if work is not None:
        found |= {disk.WORK_FREE: work[0] * GIB, disk.WORK_GROWTH: work[1] * GIB}
    if base:
        found[disk.BASE] = base * GIB
    return found


def test_the_room_is_the_free_space_above_the_reserve() -> None:
    """An M6 with 110 GiB really free after macOS, images, stores and the VMs' written blocks: a tenth of its 228 GiB
    stays free, the rest is room - whatever the disks could still grow to."""
    sized = {disk.CONTAINER_FREE: 110 * GIB, diskroom.CONTAINER_SIZE: 228 * GIB}
    assert disk.binding_room_mib(sized, work=True) == 110 * GIB - 228 * GIB // 10
    for growth in (0, 60, 700):
        assert disk.binding_room_mib({**sized, **measured(110, growth)}, work=True) == 110 * GIB - 228 * GIB // 10
        assert disk.binding_room_mib(measured(110, growth), work=True) == (110 - RESERVE) * GIB  # no size: the least


@pytest.mark.parametrize(
    ("size_gib", "reserve_mib"),
    [(0, 20480), (199, 20480), (200, 20480), (201, 20582), (228, 23347), (926, 94822), (1858, 190259)],
)
def test_the_reserve_is_a_tenth_and_at_least_20_gib(size_gib: int, reserve_mib: int) -> None:
    assert diskroom.reserve_mib(size_gib * GIB) == reserve_mib


def test_a_vm_is_charged_with_its_start() -> None:
    assert [disk.start_mib(gib * GIB) // GIB for gib in (0, 15, 16, 17, 60, 180)] == [0, 15, 16, 16, 16, 16]
    exact, less = {disk.CONTAINER_FREE: 36 * GIB}, {disk.CONTAINER_FREE: 36 * GIB - 1}
    for need in (16, 60, 180):
        assert disk.judge_measured(exact, need * GIB, work=True) == disk.FITS
        assert disk.judge_measured(less, need * GIB, work=True) == disk.LATER
    assert disk.judge_measured({disk.CONTAINER_FREE: 35 * GIB}, 15 * GIB, work=True) == disk.FITS
    # a VM that fills its disk (the build of an image) is charged with all of it
    assert disk.judge_measured(exact, 60 * GIB, work=True, whole=True) == disk.LATER
    assert disk.judge_measured({disk.CONTAINER_FREE: 80 * GIB}, 60 * GIB, work=True, whole=True) == disk.FITS


def test_a_session_disk_outside_the_legacy_work_volume_is_charged_to_the_container_alone() -> None:
    """dfx02 before its migration: the container has 357 GiB free, the work volume's quota leaves 30. The work volume
    binds a work VM by its own figures; a session VM, which lands in the container, is bound by the container alone."""
    figures = measured(357, 140, work=(30, 100))
    assert disk.binding_room_mib(figures, work=True) == (30 - RESERVE) * GIB
    assert disk.binding_room_mib(figures, work=False) == (357 - RESERVE) * GIB
    assert disk.judge_measured(figures, 60 * GIB, work=True) == disk.LATER
    assert disk.judge_measured(figures, 60 * GIB, work=False) == disk.FITS


def test_reservations_of_grants_not_yet_measured_count_once_per_volume() -> None:
    """Two concurrent grants on a device with room for one start: the first is reserved before the second is judged, so
    the second waits - no double spend; a reservation outside the work volume does not bind it."""
    figures = measured(140, 40, work=(50, 40))
    assert disk.judge_measured(figures, 60 * GIB, work=True) == disk.FITS
    after_first: dict[str, Any] = {"reserved_container_mib": 16 * GIB, "reserved_work_mib": 16 * GIB}
    assert disk.judge_measured(figures, 60 * GIB, work=True, **after_first) == disk.LATER
    assert disk.binding_room_mib(figures, work=True, reserved_container_mib=60 * GIB) == 30 * GIB
    assert disk.binding_room_mib(figures, work=True, reserved_container_mib=100 * GIB) == 20 * GIB


def test_a_clone_needs_at_least_its_base_and_a_device_without_figures_is_judged_as_before() -> None:
    """A clone of a legacy 50 GiB base is charged like a VM of 50 GiB even for 1 core, but no session VM is; a runner
    before DISK-MEASURED.md reports none of the figures."""
    figures = measured(35, 0, base=50)
    assert disk.judge_measured(figures, 15 * GIB, work=True) == disk.LATER
    assert disk.judge_measured(figures, 15 * GIB, work=False) == disk.FITS
    assert disk.judge_measured(measured(36, 0, base=50), 15 * GIB, work=True) == disk.FITS
    assert disk.binding_room_mib({}, work=True) is None
    assert disk.judge_measured({}, 15 * GIB, work=True) is None


def test_what_a_start_or_the_agent_pool_would_give_back_is_no_room() -> None:
    """Space counts once the device gave it back and measured it (ADR-2928): neither the ready agent pool (`POOL`) nor
    what a start drops by itself (`RECLAIM`) makes a full device take a VM, and none of them is asked to yield."""
    from agent_hub.scheduler.core import _disk_strained  # noqa: PLC0415 - only this test

    full = measured(34, 0) | {disk.POOL: 400 * GIB, disk.RECLAIM: 400 * GIB}
    assert disk.judge_measured(full, 15 * GIB, work=True) == disk.LATER
    assert disk.judge(Capacity(optional=full), 15 * GIB) == disk.LATER
    assert _disk_strained(full, 15 * GIB)
    assert not _disk_strained(measured(35, 0), 15 * GIB)


@pytest.mark.parametrize(
    "figures",
    [
        {disk.CONTAINER_GROWTH: 0},
        {disk.WORK_GROWTH: 0},
        {disk.WORK_FREE: 500 * GIB, disk.WORK_GROWTH: 0},
    ],
)
def test_incomplete_figures_grant_nothing(figures: dict[str, int]) -> None:
    assert disk.incomplete(figures)
    assert disk.judge_measured(figures, 15 * GIB, work=True) == disk.LATER
    assert disk.binding_room_mib(figures, work=True) is None


def test_judge_reads_the_measured_figures_of_a_device_that_reports_them() -> None:
    """`judge` decides by the measured figures when the device reports them (`judge_measured`), less what the hub
    granted there since (`reserved`); a size the device can never give one VM never fits."""
    capacity = Capacity(optional=measured(66, 700))
    assert disk.judge(capacity, 60 * GIB) == disk.FITS
    assert disk.judge(capacity, 60 * GIB, reserved=disk.Reserved(work_mib=30 * GIB)) == disk.FITS
    assert disk.judge(capacity, 60 * GIB, reserved=disk.Reserved(work_mib=30 * GIB + 1)) == disk.LATER
    capped = Capacity(optional={**measured(66, 0), disk.MAX: 60 * GIB})
    assert disk.judge(capped, 60 * GIB) == disk.FITS
    assert disk.judge(capped, 60 * GIB + 1) == disk.NEVER


def test_a_runner_before_the_measured_figures_is_judged_by_its_former_ones() -> None:
    older = Capacity(optional={disk.ROOM: 10 * GIB, disk.RECLAIM: 5 * GIB, disk.POOL: 45 * GIB})
    assert disk.judge(older, 15 * GIB) == disk.FITS
    assert disk.judge(older, 60 * GIB) == disk.YIELD
    assert disk.judge(older, 61 * GIB) == disk.LATER
    assert disk.judge(Capacity(), 60 * GIB) == disk.FITS


def test_a_session_vm_of_an_unknown_size_or_class_has_no_disk_need() -> None:
    """`load._session_disk_mib`: 15 GiB per core of the device's class; 0 when the cores or the class are unknown (a
    device without a class takes no placement anyway)."""
    from agent_hub import vm_size  # noqa: PLC0415 - only this test
    from agent_hub.scheduler import load  # noqa: PLC0415 - only this test

    assert load._session_disk_mib(4, "M6") == vm_size.disk_gib(4, "M6") * 1024
    assert load._session_disk_mib(None, "M6") == 0
    assert load._session_disk_mib(4, "Z9") == 0


def test_no_device_asks_no_statement() -> None:
    """`reservations` of no device answers at once, without a statement (the connection is never used)."""
    from datetime import UTC, datetime  # noqa: PLC0415 - only this test

    assert disk.reservations(None, [], datetime(2026, 12, 19, tzinfo=UTC)) == {}
