"""The session placement by the measured disk (#1855, contracts/changes/DISK-MEASURED.md; `Candidate.disk_fits`).

The review of #1855 at 89f8827: the placement gated every new VM with a fixed 20 GiB of free disk (`NEW_VM_DISK_MIB`)
- too much for the last 15 GiB of a device, too little for a VM of 4 cores (60 GiB), and also for a session that takes a
ready pool VM, which needs no new disk at all - and the strain read a figure the runner no longer sends. Now a new
session VM needs exactly 15 GiB per core of the workgroup's session VM on the device's class, the pending sessions' new
VMs count with it, a ready pool VM of the same cores needs none, what the hub granted since the last measurement is
taken, and the work image's clone base never binds a session VM.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.capacity import disk
from agent_hub.scheduler.core import STRAIN_DISK, WORK_DISK_MIN_MIB, Candidate, Capacity
from agent_hub.scheduler.diskroom import Reserved

GIB = 1024
ROOM = {
    "vm_memory_budget_mib": 65536,
    "vm_memory_used_mib": 0,
    "vm_slots_total": 8,
    "vm_slots_free": 8,
    "pool_ready": 0,
}


def measured(free_gib: int, growth_gib: int = 0, **more: int) -> dict[str, int]:
    return {**ROOM, disk.CONTAINER_FREE: free_gib * GIB, disk.CONTAINER_GROWTH: growth_gib * GIB, **more}


def candidate(capacity: dict[str, int], cores: int = 1, **fields: Any) -> Candidate:
    return Candidate("d", True, Capacity.of(capacity), session_cpus=cores, session_disk_mib=15 * cores * GIB, **fields)


def placed(item: Candidate) -> bool:
    fit = item.fit()
    return fit.level > 0 and fit.new_vm


@pytest.mark.parametrize(("free", "fits"), [(15, True), (14, False)])
def test_the_last_15_gib_hold_a_one_core_session_vm(free: int, fits: bool) -> None:
    assert placed(candidate(measured(free))) is fits


@pytest.mark.parametrize(("free", "fits"), [(20, False), (59, False), (60, True)])
def test_a_four_core_session_vm_needs_its_60_gib_not_20(free: int, fits: bool) -> None:
    assert placed(candidate(measured(free), cores=4)) is fits


def test_a_ready_pool_vm_of_the_same_cores_needs_no_new_disk_and_one_of_other_cores_does() -> None:
    pooled = {"pool_ready": 1, "vm_pool_cpus": 4}
    assert placed(candidate(measured(0, **pooled), cores=4)) is True  # taken from the pool: no new disk
    # the reverse: a 1-core session VM never takes a 4-core pool VM (the runner clones it), so its 15 GiB count - and
    # the pool's 60 GiB never stand in for them
    assert placed(candidate(measured(14, **pooled), cores=1)) is False
    assert placed(candidate(measured(15, **pooled), cores=1)) is True
    assert placed(candidate(measured(0, pool_ready=1), cores=4)) is False  # a runner that names no pool cores


def test_the_pending_sessions_new_vms_count_with_the_new_one() -> None:
    """A device whose VMs hold one session each (an older runner's `sessions_per_vm`): the pending session's new VM
    and this one need 15 GiB each. Without such a limit the new session shares the pending one's new VM."""
    one = {"sessions_per_vm": 1}
    assert placed(candidate(measured(29, **one), pending=1)) is False  # two new VMs of 15 GiB
    assert placed(candidate(measured(30, **one), pending=1)) is True
    assert candidate(measured(0), pending=1).fit().new_vm is False  # shares the pending session's new VM


def test_what_the_hub_granted_since_the_measurement_is_taken() -> None:
    assert placed(candidate(measured(40), reserved=Reserved(work_mib=26 * GIB))) is False
    assert placed(candidate(measured(40), reserved=Reserved(work_mib=10 * GIB, session_mib=15 * GIB))) is True


def test_the_work_image_base_never_binds_a_session_vm() -> None:
    assert placed(candidate(measured(15, **{disk.BASE: 50 * GIB}))) is True


def test_incomplete_figures_place_nothing() -> None:
    incomplete = {**ROOM, disk.CONTAINER_FREE: 500 * GIB}  # no growth: never read as 0
    assert placed(candidate(incomplete)) is False


def test_an_older_runner_is_judged_by_its_free_disk_against_the_exact_need() -> None:
    assert placed(candidate({**ROOM, "disk_free_mib": 15 * GIB})) is True
    assert placed(candidate({**ROOM, "disk_free_mib": 15 * GIB - 1})) is False


@pytest.mark.parametrize(
    ("figures", "strained"),
    [
        (measured(15), False),
        (measured(15, 1), True),  # 14 GiB of room: not even the smallest work VM
        ({**ROOM, disk.CONTAINER_FREE: 500 * GIB}, True),  # incomplete: no room is assumed
        (measured(100, 0, **{disk.WORK_FREE: 10 * GIB, disk.WORK_GROWTH: 0}), True),  # the legacy volume binds
    ],
)
def test_the_disk_strain_comes_from_the_measured_room(figures: dict[str, int], strained: bool) -> None:
    assert (STRAIN_DISK in Capacity.of(figures).strain()) is strained
    assert WORK_DISK_MIN_MIB == 15 * GIB


def test_a_session_beside_a_live_vm_needs_the_disk_of_the_vm_it_may_cause() -> None:
    """#1855: the runner measures its VM's room and clones another when it is full, and the hub reserves that possible
    VM for the placed session (`diskroom.RESERVED_SQL`). So a session beside the workgroup's running, stopped or pending
    VM is placed only where that VM fits - also when another workgroup's pending VM was promised the room first (the
    reverse order of review 1 at 0be2b9d: the container's last 15 GiB reserved for workgroup B, then workgroup A's
    session beside its full running VM)."""
    from agent_hub.scheduler.core import RUNNING, STOPPED, Vm  # noqa: PLC0415 - only this test

    taken_by_b = Reserved(pending=(("b", 15 * GIB),))
    for vms, pending in (((Vm("vm-a", RUNNING, 3),), 0), ((Vm("vm-a", STOPPED, 0),), 0), ((), 1)):
        assert candidate(measured(15), vms=vms, pending=pending, reserved=taken_by_b).fit().level == 0
        assert candidate(measured(30), vms=vms, pending=pending, reserved=taken_by_b).fit().level > 0
    # an older runner names the room of its VMs itself: a VM with room takes the session without new disk
    one = {"sessions_per_vm": 2}
    assert candidate(measured(15, **one), vms=(Vm("vm-a", RUNNING, 1),), reserved=taken_by_b).fit().level == 1
    # a session pinned to its own VM (a resume) never causes a new VM
    assert (
        candidate(measured(15), vms=(Vm("vm-a", RUNNING, 3),), pinned_vm="vm-a", reserved=taken_by_b).fit().level == 1
    )
