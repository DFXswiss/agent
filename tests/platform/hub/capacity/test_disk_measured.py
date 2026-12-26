"""The hub's room from a device's measured disk figures (`agent_hub.capacity.disk.binding_room_mib`, `judge_measured`;
contracts/changes/DISK-MEASURED.md, #1855), with the figures of the platform's runners of 2026-12-19 and the review of
#1855: what the host holds is already out of the measured free space and is never subtracted again, a legacy capped
work volume binds only by what lands on it, and the last 15 GiB of a device are usable."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.capacity import disk

GIB = 1024


def measured(container: int, growth: int, work: tuple[int, int] | None = None, base: int = 0) -> dict[str, int]:
    found = {disk.CONTAINER_FREE: container * GIB, disk.CONTAINER_GROWTH: growth * GIB}
    if work is not None:
        found |= {disk.WORK_FREE: work[0] * GIB, disk.WORK_GROWTH: work[1] * GIB}
    if base:
        found[disk.BASE] = base * GIB
    return found


def test_occupied_host_bytes_are_not_subtracted_again() -> None:
    """An M6 of 2026-12-19: 110 GiB really free after macOS, images, stores and the VMs' written blocks. The room is
    those 110 GiB less what the disks may still take - not 228 GiB less 40 GiB less the nominal disks (the former
    188 GiB), and no 40 GiB on top of the measurement."""
    assert disk.binding_room_mib(measured(110, 0), work=True) == 110 * GIB
    assert disk.binding_room_mib(measured(110, 60), work=True) == 50 * GIB
    assert disk.HEADROOM_MIB == 0


def test_the_last_15_gib_are_usable() -> None:
    figures = measured(15, 0)
    assert disk.judge_measured(figures, 15 * GIB, work=True) == disk.FITS
    assert disk.judge_measured(figures, 15 * GIB + 1, work=True) == disk.LATER


def test_a_session_disk_outside_the_legacy_work_volume_is_charged_to_the_container_alone() -> None:
    """dfx02 before its migration: the container has 357 GiB free, a session VM outside the work volume may still
    take 40 GiB, the two work VMs (50 GiB nominal each) may take 100 GiB on the work volume, whose quota leaves 85 GiB.
    The work volume binds a work VM by its own figures (85 - 100 < 0); a session VM, which lands in the container, is
    bound by the container alone (357 - 140)."""
    figures = measured(357, 40 + 100, work=(85, 100))
    assert disk.binding_room_mib(figures, work=True) == -15 * GIB
    assert disk.binding_room_mib(figures, work=False) == 217 * GIB
    assert disk.judge_measured(figures, 60 * GIB, work=True) == disk.LATER


def test_the_2_x_50_gib_case_admits_a_third_start_once_the_volume_is_migrated() -> None:
    """After the migration the work VMs' disks lie in the container without a limit of their own: the third start of 4
    cores (60 GiB) fits by the container's figures (357 - 140 = 217 GiB)."""
    figures = measured(357, 140)
    assert disk.judge_measured(figures, 60 * GIB, work=True) == disk.FITS


def test_reservations_of_grants_not_yet_measured_count_once_per_volume() -> None:
    """Two concurrent grants of 60 GiB on a device with 100 GiB of room: the first is reserved before the second is
    judged, so the second waits - no double spend; a reservation outside the work volume does not bind it."""
    figures = measured(140, 40, work=(140, 40))
    assert disk.judge_measured(figures, 60 * GIB, work=True) == disk.FITS
    after_first: dict[str, Any] = {"reserved_container_mib": 60 * GIB, "reserved_work_mib": 60 * GIB}
    assert disk.judge_measured(figures, 60 * GIB, work=True, **after_first) == disk.LATER
    assert disk.binding_room_mib(figures, work=True, reserved_container_mib=60 * GIB) == 40 * GIB


def test_a_clone_needs_at_least_its_base_and_a_device_without_figures_is_judged_as_before() -> None:
    """A clone of a legacy 50 GiB base needs 50 GiB even for 1 core (charged with its real size); a runner before
    DISK-MEASURED.md reports none of the figures."""
    figures = measured(40, 0, base=50)
    assert disk.judge_measured(figures, 15 * GIB, work=True) == disk.LATER
    assert disk.judge_measured(measured(60, 0, base=50), 15 * GIB, work=True) == disk.FITS
    assert disk.binding_room_mib({}, work=True) is None
    assert disk.judge_measured({}, 15 * GIB, work=True) is None


def test_the_agent_pool_yields_only_container_room() -> None:
    """The ready agent pool VMs are session VMs in the container: giving them back (`grant_yield`) frees container
    room, never room of a legacy work volume - where the work volume binds, the start waits instead."""
    on_container = {**measured(100, 60), disk.POOL: 40 * GIB}
    assert disk.judge_measured(on_container, 60 * GIB, work=True) == disk.YIELD
    assert disk.judge_measured(on_container, 81 * GIB, work=True) == disk.LATER
    work_binds = {**measured(300, 60, work=(80, 60)), disk.POOL: 40 * GIB}
    assert disk.judge_measured(work_binds, 30 * GIB, work=True) == disk.LATER


def test_a_yield_must_let_every_volume_hold_the_need() -> None:
    """Review of #1855 (2026-12-19): both rooms 10 GiB, a ready agent pool of 15 GiB, a need of 15 GiB. The pool lies in
    the container; giving it back frees the container, never the legacy work volume, which still holds only 10 GiB: the
    start waits. With a work volume that holds the need, the same yield lets it start."""
    tie = {**measured(10, 0, work=(10, 0)), disk.POOL: 15 * GIB}
    assert disk.judge_measured(tie, 15 * GIB, work=True) == disk.LATER
    above = {**measured(10, 0, work=(12, 0)), disk.POOL: 15 * GIB}
    assert disk.judge_measured(above, 15 * GIB, work=True) == disk.LATER  # the work room above, still below the need
    holds = {**measured(10, 0, work=(20, 0)), disk.POOL: 15 * GIB}
    assert disk.judge_measured(holds, 15 * GIB, work=True) == disk.YIELD
    assert disk.judge_measured(tie, 15 * GIB, work=False) == disk.YIELD  # a session VM lands in the container alone


@pytest.mark.parametrize(
    "figures",
    [
        {disk.CONTAINER_FREE: 500 * GIB},  # no growth: never read as 0
        {disk.CONTAINER_GROWTH: 0},
        {disk.CONTAINER_FREE: 500 * GIB, disk.CONTAINER_GROWTH: 0, disk.WORK_FREE: 500 * GIB},
        {disk.CONTAINER_FREE: 500 * GIB, disk.CONTAINER_GROWTH: 0, disk.WORK_GROWTH: 0},
        {disk.WORK_FREE: 500 * GIB, disk.WORK_GROWTH: 0},
    ],
)
def test_incomplete_figures_grant_nothing(figures: dict[str, int]) -> None:
    assert disk.incomplete(figures) or disk.CONTAINER_FREE not in figures
    assert disk.judge_measured(figures, 15 * GIB, work=True) == disk.LATER
    assert disk.binding_room_mib(figures, work=True) is None


@pytest.mark.parametrize(("free", "fits"), [(133, 1), (110, 1), (79, 0)])
def test_a_12_core_vm_never_lands_blindly_on_a_measured_m6(free: int, fits: int) -> None:
    """The M6 devices of 2026-12-19 had 110.2 to 133.4 GiB free: a 12-core VM (180 GiB) waits there with the reason
    disk; a 4-core VM (60 GiB) fits where 60 GiB are left after the growth (here 20 GiB of growth)."""
    figures = measured(free, 20)
    assert disk.judge_measured(figures, 180 * GIB, work=True) == disk.LATER
    assert (disk.judge_measured(figures, 60 * GIB, work=True) == disk.FITS) is bool(fits)


def test_judge_reads_the_measured_figures_of_a_device_that_reports_them() -> None:
    """Review 1 of #1855: `judge` decides by the measured figures when the device reports them (`judge_measured`),
    less what the hub granted there since (`reserved`)."""
    from agent_hub.scheduler.core import Capacity  # noqa: PLC0415 - only this test

    capacity = Capacity(optional=measured(100, 20))
    assert disk.judge(capacity, 60 * GIB) == disk.FITS
    assert disk.judge(capacity, 81 * GIB) == disk.LATER
    assert disk.judge(capacity, 60 * GIB, reserved=disk.Reserved(work_mib=30 * GIB)) == disk.LATER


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


def test_a_work_start_counts_what_it_takes_back_by_itself() -> None:
    """Review 2 of #1855: a ready work VM pool entry and a stopped work VM (`RECLAIM`) are dropped by the start itself
    when its disk is short, so they count as its room - never as a session VM's, which they cannot make room for."""
    from agent_hub.scheduler.core import _disk_strained  # noqa: PLC0415 - only this test

    full = measured(100, 90)
    reclaimable = full | {disk.RECLAIM: 15 * GIB}
    assert disk.judge_measured(full, 15 * GIB, work=True) == disk.LATER
    assert disk.judge_measured(reclaimable, 15 * GIB, work=True) == disk.FITS
    assert disk.judge_measured(reclaimable, 15 * GIB, work=False) == disk.LATER
    assert _disk_strained(full, 15 * GIB)
    assert not _disk_strained(reclaimable, 15 * GIB)
