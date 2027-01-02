"""The session placement by the measured disk (ADR-2928, contracts/changes/DISK-FREE.md; `Candidate.disk_short`).

A new session VM is charged with what one really takes at its start (`diskroom.start_mib`, at most 16 GiB), against the
free space the device measured less its reserve less what the hub promised since the measurement. The growth of the
disks, a reserve an older runner names and the work image's clone base change nothing.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.capacity import disk
from agent_hub.scheduler.core import RUNNING, STOPPED, STRAIN_DISK, WORK_DISK_MIN_MIB, Candidate, Capacity, Vm
from agent_hub.scheduler.diskroom import Reserved

GIB = 1024
RESERVE = 20
"""The least reserve of a volume in GiB (`diskroom.RESERVE_MIN_MIB`): these figures name no size."""
ROOM = {
    "vm_memory_budget_mib": 65536,
    "vm_memory_used_mib": 0,
}


def measured(free_gib: int, growth_gib: int = 0, **more: int) -> dict[str, int]:
    return {**ROOM, disk.CONTAINER_FREE: free_gib * GIB, disk.CONTAINER_GROWTH: growth_gib * GIB, **more}


def candidate(capacity: dict[str, int], cores: int = 1, **fields: Any) -> Candidate:
    return Candidate("d", True, Capacity.of(capacity), session_cpus=cores, session_disk_mib=15 * cores * GIB, **fields)


def placed(item: Candidate) -> bool:
    fit = item.fit()
    return fit.level > 0 and fit.new_vm


@pytest.mark.parametrize(("cores", "start"), [(1, 15), (2, 16), (4, 16), (8, 16)])
def test_a_session_vm_needs_its_start_above_the_reserve_not_its_whole_disk(cores: int, start: int) -> None:
    assert placed(candidate(measured(RESERVE + start), cores=cores)) is True
    assert placed(candidate(measured(RESERVE + start - 1), cores=cores)) is False
    assert placed(candidate(measured(RESERVE), cores=cores)) is False


@pytest.mark.parametrize("growth", [0, 1, 700])
def test_what_the_disks_could_grow_to_decides_nothing(growth: int) -> None:
    assert placed(candidate(measured(36, growth), cores=4)) is True
    assert placed(candidate(measured(35, growth), cores=4)) is False
    without = {**ROOM, disk.CONTAINER_FREE: 36 * GIB}  # a device that reports no growth is asked for the same
    assert placed(candidate(without, cores=4)) is True


def test_what_a_device_could_give_back_makes_no_room() -> None:
    """Only the measured free space counts: neither what a start drops by itself nor the reserve VMs of a capacity an
    earlier hub stored (contracts/changes/ADR-5856.md) changes the judgement."""
    named = {"vm_pool_cpus": 4, "pool_ready": 1, "workvm_disk_pool_mib": 180 * GIB, disk.RECLAIM: 180 * GIB}
    assert placed(candidate(measured(35, **named), cores=4)) is False
    assert placed(candidate(measured(36, **named), cores=4)) is True


def test_what_the_hub_promised_since_the_measurement_is_taken() -> None:
    assert placed(candidate(measured(60), reserved=Reserved(work_mib=26 * GIB))) is False
    assert placed(candidate(measured(60), reserved=Reserved(work_mib=10 * GIB, session_mib=15 * GIB))) is True


@pytest.mark.parametrize(
    "promise",
    [
        Reserved(pending=(("b", 15 * GIB, 0),)),
        Reserved(restarts=(("vm-b", 15 * GIB, 0),)),
        Reserved(session_mib=15 * GIB),
        Reserved(work_mib=15 * GIB),
    ],
)
def test_every_promise_counts_for_every_placement_whatever_is_there(promise: Reserved) -> None:
    """A session awaited, a VM restarted, a VM created and a work VM granted: each takes its room from every other
    placement, whether a VM of the workgroup is there - running, stopped, pending or nothing (ADR-2928) - and from a
    work start."""
    beside: tuple[tuple[tuple[Vm, ...], int], ...] = (
        ((), 0),
        ((), 1),
        ((Vm("vm-a", RUNNING, 3),), 0),
        ((Vm("vm-a", STOPPED, 0),), 0),
    )
    for vms, pending in beside:
        assert candidate(measured(49), vms=vms, pending=pending, reserved=promise).fit().level == 0
        assert candidate(measured(50), vms=vms, pending=pending, reserved=promise).fit().level > 0
    assert disk.judge(Capacity.of(measured(49)), 15 * GIB, reserved=promise) == disk.LATER


def test_the_work_image_base_never_binds_a_session_vm() -> None:
    assert placed(candidate(measured(35, **{disk.BASE: 50 * GIB}))) is True


def test_incomplete_figures_place_nothing() -> None:
    incomplete = {**ROOM, disk.CONTAINER_GROWTH: 0, "disk_free_mib": 500 * GIB}
    assert candidate(incomplete).fit().short == "disk need_mib=15360 free_mib=unknown"


def test_an_older_runner_is_judged_by_its_free_disk_with_the_same_reserve() -> None:
    assert placed(candidate({**ROOM, "disk_free_mib": 35 * GIB})) is True
    assert placed(candidate({**ROOM, "disk_free_mib": 35 * GIB - 1})) is False
    held = Reserved(work_mib=GIB)
    assert placed(candidate({**ROOM, "disk_free_mib": 35 * GIB}, reserved=held)) is False


@pytest.mark.parametrize(
    ("figures", "strained"),
    [
        (measured(35), False),
        (measured(35, 700), False),
        (measured(34), True),  # 14 GiB of room: not even the smallest work VM
        ({**ROOM, disk.CONTAINER_GROWTH: 0}, True),  # incomplete: no room is assumed
        (measured(100, 0, **{disk.WORK_FREE: 30 * GIB, disk.WORK_GROWTH: 0}), True),  # the legacy volume binds
    ],
)
def test_the_disk_strain_comes_from_the_measured_room(figures: dict[str, int], strained: bool) -> None:
    assert (STRAIN_DISK in Capacity.of(figures).strain()) is strained
    assert WORK_DISK_MIN_MIB == 15 * GIB
