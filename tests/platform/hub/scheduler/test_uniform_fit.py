"""U-HUB-scheduler (ADR-2928, KONZEPT E-78): every device is asked for the same. The same request against devices that
differ only in which of them runs a VM of the workgroup gets the same yes or no on each of them; the really free disk
and RAM decide, and a device whose disk really runs short takes nothing."""

from __future__ import annotations

import itertools
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from agent_hub.scheduler import diskroom
from agent_hub.scheduler.core import OTHER, RUNNING, STOPPED, Candidate, Capacity, Load, Placement, Vm, choose, judge

NOW = datetime(2026, 12, 26, 14, 30, tzinfo=UTC)
GIB = 1024
SESSION_DISK, SESSION_RAM = 60 * GIB, 8 * GIB
WORK_DISK, WORK_RAM = 15 * GIB, 2 * GIB
BESIDE: dict[str, tuple[Vm, ...]] = {
    "none": (),
    "running": (Vm("vm-1", RUNNING, 25, SESSION_DISK),),
    "stopped": (Vm("vm-1", STOPPED, 0, SESSION_DISK),),
    "other": (Vm("vm-1", OTHER, 0, SESSION_DISK),),
    "several": (Vm("vm-1", RUNNING, 3, SESSION_DISK), Vm("vm-2", STOPPED, 0, SESSION_DISK)),
}
"""What of the workgroup is on the device: the only difference between the devices of a comparison."""


def figures(free_gib: int, growth_gib: int, expected_gib: int | None, ram_gib: int, size_gib: int = 926) -> Capacity:
    """A device's capacity as its runner reports it; `expected_gib` None: a runner before DISK-EXPECTED.md."""
    found: dict[str, Any] = {
        "vm_memory_budget_mib": 400 * GIB,
        "vm_slots_total": 48,
        "vm_slots_free": ram_gib // 8,
        "memory_free_mib": ram_gib * GIB,
        "memory_measured_free_mib": ram_gib * GIB,
        "disk_container_free_mib": free_gib * GIB,
        "disk_container_growth_mib": growth_gib * GIB,
        "disk_container_size_mib": size_gib * GIB,
    }
    if expected_gib is not None:
        found["disk_container_expected_mib"] = expected_gib * GIB
    return Capacity.of(found)


def device(name: str, capacity: Capacity, vms: tuple[Vm, ...] = (), **fields: Any) -> Candidate:
    return Candidate(
        device_id=name,
        online=True,
        capacity=capacity,
        vms=vms,
        load=Load(score=20, measured_at=NOW),
        session_cpus=4,
        session_disk_mib=SESSION_DISK,
        session_memory_mib=SESSION_RAM,
        work_disk_mib=WORK_DISK,
        work_memory_mib=WORK_RAM,
        **fields,
    )


CAPACITIES = [
    figures(free, 658, expected, ram)
    for free, expected, ram in itertools.product((20, 112, 113, 140, 143, 661), (None, 0, 20), (0, 9, 10, 126))
]


@pytest.mark.parametrize("pending", [0, 1, 25])
@pytest.mark.parametrize("refused", [False, True])
def test_the_workgroups_own_vm_changes_no_yes_or_no(pending: int, refused: bool) -> None:
    """The owner's point 5: nothing but where a VM of the workgroup runs differs, so nothing differs in the answer -
    for a new session and for a move or a child, with room and without."""
    answers = set()
    for capacity, new_session in itertools.product(CAPACITIES, (True, False)):
        items = [device(name, capacity, vms, pending=pending, refused=refused) for name, vms in BESIDE.items()]
        judged = judge(items, NOW, strain=new_session, expect_work=new_session)
        eligible = {item.device_id for _score, item, _fit in judged.eligible}
        assert eligible in (set(), set(BESIDE)), (capacity, judged.not_eligible)
        assert len({why for _item, why in judged.not_eligible}) <= 1  # the same reason with the same figures
        answers.add(bool(eligible))
    assert answers == ({False} if refused else {True, False})  # the comparison saw both answers


@pytest.mark.parametrize("per_vm", [2, 4])
def test_an_older_runners_fixed_number_of_sessions_asks_every_device_for_the_same(per_vm: int) -> None:
    for pending, slots in itertools.product(range(6), range(4)):
        capacity = replace(figures(661, 0, None, 126), vm_slots_free=slots, sessions_per_vm=per_vm)
        yes = {device(name, capacity, vms, pending=pending).fit().level > 0 for name, vms in BESIDE.items()}
        assert len(yes) == 1


def test_the_vm_only_changes_the_countdown() -> None:
    capacity = figures(661, 658, 20, 126)
    levels = {name: device(name, capacity, vms).fit().level for name, vms in BESIDE.items()}
    assert levels == {"none": 3, "running": 1, "stopped": 2, "other": 3, "several": 1}


TODAY = {
    # device: free GiB, growth GiB, free RAM GiB, container GiB (production, 2026-12-26)
    "945710": (661, 658, 126, 926),
    "f5511d": (728, 701, 126, 926),
    "925f31": (315, 289, 126, 926),
    "50377a": (1503, 1061, 319, 1858),
}


@pytest.mark.parametrize(("name", "pending"), [("945710", 0), ("f5511d", 0), ("925f31", 0), ("50377a", 25)])
def test_the_devices_that_were_full_on_2026_12_26_take_sessions(name: str, pending: int) -> None:
    """With the worst case of their disks each of them is refused, and by the disk alone: the same figures with the
    growth of no disk are a yes. With what the disks are expected to take they take the session."""
    free, growth, ram, size = TODAY[name]
    before = device(name, figures(free, growth, None, ram, size), pending=pending)
    assert before.fit(expect_work=True).short.startswith("disk need_mib=")
    assert not before.memory_short(1, before.expected_work_vms() * WORK_RAM)
    assert device(name, figures(free, 0, None, ram, size), pending=pending).fit(expect_work=True).level > 0
    after = device(name, figures(free, growth, 40, ram, size), pending=0)
    assert after.fit(expect_work=True).level > 0


@pytest.mark.parametrize("beside", list(BESIDE))
def test_a_disk_that_really_runs_short_takes_nothing(beside: str) -> None:
    """Below the reserve, the expected use, the new VM's start and its work VM: no, whatever runs there."""
    reserve = diskroom.reserve_mib(926 * GIB)
    need = diskroom.START_MIB + WORK_DISK + 20 * GIB + reserve
    enough = figures(0, 658, 20, 126)
    enough = replace(enough, optional={**enough.optional, "disk_container_free_mib": need})
    short = replace(enough, optional={**enough.optional, "disk_container_free_mib": need - 1})
    assert device("a", enough, BESIDE[beside]).fit(expect_work=True).level > 0
    assert device("a", short, BESIDE[beside]).fit(expect_work=True).level == 0


def test_the_ram_of_the_session_vm_and_its_work_vm_must_be_free() -> None:
    exact, less = figures(661, 658, 20, 10), figures(661, 658, 20, 9)
    assert device("a", exact).fit(expect_work=True).level > 0
    assert device("a", less).fit(expect_work=True).short == f"memory need_mib={10 * GIB} free_mib={9 * GIB}"
    # a ready pool VM of these cores runs already: only the work VM needs RAM
    pooled = replace(less, pool_ready=1, optional={**less.optional, "vm_pool_cpus": 4})
    assert device("a", pooled).fit(expect_work=True).level > 0


def test_a_device_whose_golden_is_not_ready_takes_nothing() -> None:
    """The runner then reports neither a free slot nor a pool VM, whatever its RAM and disk."""
    waiting = replace(figures(661, 0, 0, 126), vm_slots_free=0)
    assert device("a", waiting).fit().short == "slots"


def test_the_session_goes_to_the_least_occupied_device_not_to_the_one_with_its_workgroup() -> None:
    capacity = figures(661, 658, 20, 126)
    own, free = device("a", capacity, BESIDE["running"], occupancy=9), device("b", capacity, occupancy=1)
    decision = choose([own, free], now=NOW)
    assert isinstance(decision, Placement)
    assert decision.device_id == "b"
