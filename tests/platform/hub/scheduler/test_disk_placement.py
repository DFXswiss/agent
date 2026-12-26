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


def test_a_session_beside_a_live_vm_needs_no_new_disk() -> None:
    """2026-12-26: a device with 240.3 GiB of room beside running session VMs of 16 cores was asked for the 240 GiB of
    another one by every session, so devices with room refused sessions. A live VM (running or in another state) takes
    the session; the runner refuses a clone its measured disk does not hold. A stopped or a pending VM alone still
    needs the disk of the one new VM (#1855) - also when another workgroup's pending VM was promised the room first."""
    from agent_hub.scheduler.core import OTHER, RUNNING, STOPPED, Vm  # noqa: PLC0415 - only this test

    taken_by_b = Reserved(pending=(("b", 15 * GIB),))
    for room, reserved in ((0, Reserved()), (15, taken_by_b)):
        assert candidate(measured(room), vms=(Vm("vm-a", RUNNING, 40),), reserved=reserved).fit().level == 1
        assert candidate(measured(room), vms=(Vm("vm-a", OTHER, 0),), reserved=reserved).fit().level == 3
        assert candidate(measured(room), vms=(Vm("vm-a", RUNNING, 3),), pending=5, reserved=reserved).fit().level == 1
    beside_stopped = (Vm("vm-a", RUNNING, 3), Vm("vm-b", STOPPED, 0))
    assert candidate(measured(0), vms=beside_stopped).fit().level == 1
    for vms, pending in (((Vm("vm-a", STOPPED, 0),), 0), ((), 1)):
        assert candidate(measured(15), vms=vms, pending=pending, reserved=taken_by_b).fit().level == 0
        assert candidate(measured(30), vms=vms, pending=pending, reserved=taken_by_b).fit().level > 0
    # an older runner names the room of its VMs itself: a VM with room takes the session without new disk
    one = {"sessions_per_vm": 2}
    assert candidate(measured(15, **one), vms=(Vm("vm-a", RUNNING, 1),), reserved=taken_by_b).fit().level == 1
    # ... and beside a full one the session needs the disk of a new VM
    assert candidate(measured(15, **one), vms=(Vm("vm-a", RUNNING, 2),), reserved=taken_by_b).fit().level == 0
    # a session pinned to its own VM (a resume) never causes a new VM
    assert (
        candidate(measured(15), vms=(Vm("vm-a", RUNNING, 3),), pinned_vm="vm-a", reserved=taken_by_b).fit().level == 1
    )


def test_the_work_vm_a_new_session_lets_expect_must_fit_also_beside_a_live_vm() -> None:
    """ML-22: a device whose disk holds no work VM takes no new session, whatever its session VMs' room."""
    from agent_hub.scheduler.core import RUNNING, Vm  # noqa: PLC0415 - only this test

    live = (Vm("vm-a", RUNNING, 3),)
    assert candidate(measured(14), vms=live, work_disk_mib=15 * GIB).fit(expect_work=True).level == 0
    assert candidate(measured(15), vms=live, work_disk_mib=15 * GIB).fit(expect_work=True).level == 1


POOL_ONE = {"pool_ready": 1, "vm_pool_cpus": 1}


def claimed(*wgs: str, per_vm_gib: int = 15) -> Reserved:
    """What `diskroom.reservations` holds for 1-core workgroups each with one pending new session VM."""
    return Reserved(pending=tuple((wg, per_vm_gib * GIB) for wg in wgs), claims=tuple((wg, 1, 1) for wg in wgs))


def test_one_ready_pool_vm_is_claimed_by_one_placement_only() -> None:
    """Review 1 of #1855 at 8dc1bfc: one ready 1-core pool VM, 10 GiB free, and two workgroups that each need a new VM
    before the next heartbeat. Before, each placement found the pool covering its VM and never read the room, so both
    (and any third) were placed and the runner had to clone for all but one on disk the hub never had. Now the pool
    serves one claim; every further one needs the disk of its clone."""
    assert placed(candidate(measured(10, **POOL_ONE))) is True  # workgroup A takes the pool VM, no new disk
    assert placed(candidate(measured(10, **POOL_ONE), reserved=claimed("a"))) is False  # B would clone 15 of 10 GiB
    assert placed(candidate(measured(15, **POOL_ONE), reserved=claimed("a"))) is True  # one pool VM, one clone
    assert placed(candidate(measured(15, **POOL_ONE), reserved=claimed("a", "b"))) is False  # C: no second clone
    assert placed(candidate(measured(30, **POOL_ONE), reserved=claimed("a", "b"))) is True


def test_each_ready_pool_vm_serves_one_claim_and_no_claim_pays_disk_the_pool_covers() -> None:
    """Two ready pool VMs serve two workgroups without any disk, and only the third needs a clone: the pending
    reservations of the others are full clones (`Reserved.pending`), of which what the pool takes comes back once."""
    two = {"pool_ready": 2, "vm_pool_cpus": 1}
    assert placed(candidate(measured(0, **two), reserved=claimed("a"))) is True
    assert placed(candidate(measured(0, **two), reserved=claimed("a", "b"))) is False
    assert placed(candidate(measured(15, **two), reserved=claimed("a", "b"))) is True
    # claims of other cores never take a pool VM of these cores, and a session of other cores never takes the pool
    other_cores = Reserved(pending=(("a", 30 * GIB),), claims=(("a", 2, 1),))
    assert placed(candidate(measured(30, **POOL_ONE), reserved=other_cores)) is True  # B takes the pool, A clones
    assert placed(candidate(measured(29, **POOL_ONE), reserved=other_cores)) is False
    assert placed(candidate(measured(15, **POOL_ONE), cores=2, reserved=claimed("a"))) is False  # 30 GiB, A the pool
    assert placed(candidate(measured(30, **POOL_ONE), cores=2, reserved=claimed("a"))) is True


def test_a_pool_vm_named_before_the_pool_heartbeat_is_not_claimed_again() -> None:
    """Workgroup A's session took the pool VM and the runner named it (the VM's row exists, no pending session), but
    no heartbeat reported the emptied pool yet: `pool_ready` still says 1. The named VM holds its whole disk in the
    reservations (`hub.vm.disk_gib`, created after the measurement), so B's claim on that pool VM is only placed where
    its clone fits."""
    named = Reserved(session_mib=15 * GIB)
    assert placed(candidate(measured(10, **POOL_ONE), reserved=named)) is False
    assert placed(candidate(measured(15, **POOL_ONE), reserved=named)) is True


def test_a_work_start_s_yield_and_a_session_never_share_the_pool_vm() -> None:
    """A work start granted with the ready agent pool's disk (`grant_yield`) and a session that would take that pool VM
    count it once, whichever comes first: after the yield the grant's reservation leaves no room for a claim; after the
    claim (reserved as a clone) the yield no longer finds the disk it needs."""
    pool = {**POOL_ONE, disk.POOL: 15 * GIB}
    figures = measured(15, 15, **pool)  # 15 GiB free, the pool VM's growth 15 GiB: no room without the yield
    assert disk.judge(Capacity.of(figures), 15 * GIB) == disk.YIELD
    assert placed(candidate(figures)) is True  # before any yield the pool VM is the session's
    assert placed(candidate(figures, reserved=Reserved(work_mib=15 * GIB))) is False  # yielded to the work start
    assert disk.judge(Capacity.of(figures), 15 * GIB, reserved=claimed("a")) == disk.LATER  # claimed by a session
    # taken and named before the pool heartbeat (`hub.vm.taken_at`): its reservation cancels the stale pool figure, so
    # a work start is judged by the room really left - none here, 15 GiB with 15 GiB more free
    taken = Reserved(session_mib=15 * GIB)
    assert disk.judge(Capacity.of(figures), 15 * GIB, reserved=taken) == disk.LATER
    assert disk.judge(Capacity.of(measured(30, 15, **pool)), 15 * GIB, reserved=taken) != disk.LATER


def test_the_restart_of_a_stopped_vm_is_promised_once() -> None:
    """Review 2 of #1855 at bbb33c6: a stopped session VM is out of the measured growth, and its restart grows it again.
    A session placed onto it or resumed on it (pinned) needs that VM's disk - never from the pool - unless an occupying
    session's restart of it is reserved already (`Reserved.restarts`), and a work start judged meanwhile sees the
    reserved restart: the stopped VM's disk is promised once."""
    from agent_hub.scheduler.core import STOPPED, Vm  # noqa: PLC0415 - only this test

    stopped = (Vm("vm-a", STOPPED, 0, 15 * GIB),)
    for pinned in (None, "vm-a"):
        assert candidate(measured(14), vms=stopped, pinned_vm=pinned).fit().level == 0
        assert candidate(measured(14, **POOL_ONE), vms=stopped, pinned_vm=pinned).fit().level == 0  # never the pool
        assert candidate(measured(15), vms=stopped, pinned_vm=pinned).fit().level == 2
    # a VM of an older, larger disk restarts with its own disk
    assert candidate(measured(15), vms=(Vm("vm-a", STOPPED, 0, 50 * GIB),), pinned_vm="vm-a").fit().level == 0
    # its restart reserved for an occupying session already: a second session on it needs nothing more ...
    held = Reserved(restarts=(("vm-a", 15 * GIB),))
    assert candidate(measured(15), vms=stopped, pinned_vm="vm-a", reserved=held).fit().level == 2
    # ... and no other placement or work start is promised that disk meanwhile
    assert candidate(measured(15), reserved=held).fit().level == 0
    assert disk.judge(Capacity.of(measured(15)), 15 * GIB, reserved=held) == disk.LATER


def test_incomplete_figures_place_nothing_also_from_the_pool() -> None:
    incomplete = {**ROOM, **POOL_ONE, disk.CONTAINER_FREE: 500 * GIB}
    assert placed(candidate(incomplete)) is False
