"""U-HUB-scheduler (ADR-2928, KONZEPT E-84 point 1): one rule for every device. The really free CPU, RAM and disk decide
whether a device takes a new session VM, with the same question for each of them: not where the workgroup runs already,
not what the disks could grow to and no number of slots, sessions or VMs. A running session VM with room asks the device
for nothing (ADR-3028, `test_reuse.py`); the running VMs here have none."""

from __future__ import annotations

import itertools
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from agent_hub.scheduler import diskroom
from agent_hub.scheduler.core import (
    OTHER,
    RUNNING,
    STOPPED,
    Candidate,
    Capacity,
    Load,
    NoPlacement,
    Placement,
    Vm,
    choose,
    judge,
)

NOW = datetime(2026, 12, 26, 14, 35, tzinfo=UTC)
GIB = 1024
SESSION_DISK, SESSION_RAM = 60 * GIB, 8 * GIB
SESSION_NEED = SESSION_RAM + 208
"""The free RAM a new session VM asks for: its own and its host share (`diskroom.footprint_mib`)."""
BESIDE: dict[str, tuple[Vm, ...]] = {
    "none": (),
    "running": (Vm("vm-1", RUNNING, 25, SESSION_DISK),),
    "stopped": (Vm("vm-1", STOPPED, 0, SESSION_DISK),),
    "other": (Vm("vm-1", OTHER, 0, SESSION_DISK),),
    "several": (Vm("vm-1", RUNNING, 3, SESSION_DISK), Vm("vm-2", STOPPED, 0, SESSION_DISK)),
}
"""What of the workgroup is on the device: the only difference between the devices of a comparison."""


def figures(disk_mib: int, ram_mib: int, size_gib: int = 926, **more: int) -> Capacity:
    """A device's capacity as its runner reports it."""
    return Capacity.of(
        {
            "vm_memory_budget_mib": 400 * GIB,
            "memory_free_mib": ram_mib,
            "memory_measured_free_mib": ram_mib,
            "disk_container_free_mib": disk_mib,
            "disk_container_growth_mib": 658 * GIB,
            "disk_container_size_mib": size_gib * GIB,
            **more,
        }
    )


def device(name: str, capacity: Capacity, vms: tuple[Vm, ...] = (), *, cpu: int = 20, **fields: Any) -> Candidate:
    given: dict[str, Any] = {"cores": 32, "session_cpus": 4} | fields
    return Candidate(
        device_id=name,
        online=True,
        capacity=capacity,
        vms=vms,
        load=Load(score=20, measured_at=NOW, cpu_use_pct=cpu),
        session_disk_mib=SESSION_DISK,
        session_memory_mib=SESSION_RAM,
        **given,
    )


LEAST_DISK = 926 * GIB // 10 + diskroom.START_MIB
"""The least free disk a device of 926 GiB takes a new session VM with: its reserve and one start."""
CAPACITIES = [
    figures(disk, ram)
    for disk, ram in itertools.product(
        (0, LEAST_DISK - 1, LEAST_DISK, 661 * GIB), (0, SESSION_NEED - 1, SESSION_NEED, 126 * GIB)
    )
]


@pytest.mark.parametrize("pending", [0, 1, 25])
@pytest.mark.parametrize("refused", [False, True])
def test_a_vm_without_room_changes_no_yes_or_no(pending: int, refused: bool) -> None:
    """Nothing but where a full VM of the workgroup is differs, so nothing differs in the answer - for a new session and
    for a move or a child, with room and without."""
    answers = set()
    for capacity, new_session in itertools.product(CAPACITIES, (True, False)):
        items = [device(name, capacity, vms, pending=pending, refused=refused) for name, vms in BESIDE.items()]
        judged = judge(items, NOW, strain=new_session)
        eligible = {item.device_id for _score, item, _fit in judged.eligible}
        assert eligible in (set(), set(BESIDE)), (capacity, judged.not_eligible)
        assert len({why for _item, why in judged.not_eligible}) <= 1  # the same reason with the same figures
        answers.add(bool(eligible))
    assert answers == ({False} if refused else {True, False})  # the comparison saw both answers


COUNTS: dict[str, tuple[int, ...]] = {
    "vm_slots_total": (0, 1, 48),
    "vm_slots_free": (0, 1, 48),
    "pool_ready": (0, 1, 9),
    "sessions_per_vm": (0, 1, 25),
    "vms_max": (0, 1, 48),
    "vms_queued": (0, 1, 90),
    "vm_pool_cpus": (0, 1, 4),
    "vms_running": (0, 1, 90),
    "sessions_active": (0, 1, 900),
}
"""Every number of slots, sessions or VMs a heartbeat may carry; the slot counters, the sessions per VM and the most VMs
come from an older runner only and are dropped (contracts/changes/VM-SLOTS.md)."""


@pytest.mark.parametrize("capacity", CAPACITIES)
def test_no_number_of_slots_sessions_or_vms_changes_the_eligibility(capacity: Capacity) -> None:
    """The guard of the rule: a candidate whose yes, no or reason moves with a count fails here."""
    plain = judge([device("d", capacity)], NOW)

    def answer(item: Candidate) -> tuple[int, tuple[str, ...]]:
        found = judge([item], NOW)
        return len(found.eligible), tuple(why for _item, why in found.not_eligible)

    expected = len(plain.eligible), tuple(why for _item, why in plain.not_eligible)
    base = capacity.json()
    for key, values in COUNTS.items():
        for value in values:
            assert answer(device("d", Capacity.of({**base, key: value}))) == expected, (key, value)
    extremes = [{key: values[place] for key, values in COUNTS.items()} for place in (0, -1)]
    for counts, sessions, pending, vms, work in itertools.product(
        extremes, (0, 1, 500), (0, 1, 500), (0, 1, 40), (0, 700)
    ):
        there = tuple(Vm(f"vm-{n}", RUNNING, sessions, SESSION_DISK) for n in range(vms))
        item = device("d", Capacity.of({**base, **counts}), there, pending=pending, occupancy=work)
        assert answer(item) == expected, (counts, sessions, pending, vms, work)


def test_a_vm_without_room_only_changes_the_countdown() -> None:
    capacity = figures(661 * GIB, 126 * GIB)
    levels = {name: device(name, capacity, vms).fit().level for name, vms in BESIDE.items()}
    assert levels == {"none": 3, "running": 3, "stopped": 2, "other": 3, "several": 2}


POOL = {
    # device: RAM free, RAM total, disk free, disk total (GiB, production, 2026-12-26 14:35 UTC)
    "50377a": (320, 512, 1491, 1858),
    "945710": (131, 256, 675, 926),
    "acea4b": (10, 96, 720, 926),
    "f5511d": (9, 96, 722, 926),
    "925f31": (16, 64, 300, 460),
    "73adca": (35, 64, 347, 460),
    "1292e2": (13, 32, 127, 228),
    "206d36": (9, 32, 126, 228),
    "fa88f0": (11, 32, 117, 228),
    "7c4e70": (9, 32, 115, 228),
    "813216": (10, 32, 122, 228),
    "98f678": (18, 32, 129, 228),
}


def pool_device(name: str, reserved: diskroom.Reserved = diskroom.NONE) -> Candidate:
    ram, _total, free, size = POOL[name]
    return device(name, figures(free * GIB, ram * GIB, size), reserved=reserved)


def test_every_device_of_the_pool_has_disk_room_and_takes_a_session() -> None:
    """The figures of the day on which only a few devices took work: by what is really free, all 12 take a session."""
    judged = judge([pool_device(name) for name in POOL], NOW)
    assert {item.device_id for _score, item, _fit in judged.eligible} == set(POOL)
    assert judged.not_eligible == ()


@pytest.mark.parametrize("name", list(POOL))
def test_the_ram_is_the_next_bound_of_the_small_devices_of_the_pool(name: str) -> None:
    """Sessions of different workgroups placed one after another, each promised its VM, until the device says no: as
    many as the smaller of its two rooms holds, and on every device with less than 64 GiB of RAM free the RAM is what
    says no."""
    ram, _total, free, size = POOL[name]
    by_ram = ram * GIB // SESSION_NEED
    by_disk = (free * GIB - diskroom.reserve_mib(size * GIB)) // diskroom.START_MIB
    placed = 0
    while True:
        promised = tuple((f"wg-{n}", diskroom.START_MIB, SESSION_NEED) for n in range(placed))
        fit = pool_device(name, diskroom.Reserved(pending=promised)).fit()
        if not fit.level:
            break
        placed += 1
    assert placed == min(by_ram, by_disk) >= 1
    assert fit.short.startswith("memory ")
    assert by_ram < by_disk


@pytest.mark.parametrize("size_gib", [228, 460, 926, 1858])
@pytest.mark.parametrize("beside", list(BESIDE))
def test_a_device_at_its_reserve_gets_nothing_new_to_the_mib(size_gib: int, beside: str) -> None:
    reserve = max(size_gib * GIB // 10, 20 * GIB)
    assert diskroom.reserve_mib(size_gib * GIB) == reserve
    enough = device("a", figures(reserve + diskroom.START_MIB, 126 * GIB, size_gib), BESIDE[beside])
    short = device("a", figures(reserve + diskroom.START_MIB - 1, 126 * GIB, size_gib), BESIDE[beside])
    at_reserve = device("a", figures(reserve, 126 * GIB, size_gib), BESIDE[beside])
    assert enough.fit().level > 0
    assert short.fit().short == "disk need_mib=16384 free_mib=16383"
    assert at_reserve.fit().short == "disk need_mib=16384 free_mib=0"


def test_the_measured_ram_decides_to_the_mib_and_not_the_budget() -> None:
    exact, less = figures(661 * GIB, 8400), figures(661 * GIB, 8399)
    assert device("a", exact).fit().level > 0
    assert device("a", less).fit().short == "memory need_mib=8400 free_mib=8399"
    # a budget the promised VMs have used up says nothing about the RAM really free
    promised = replace(exact, vm_memory_used_mib=exact.vm_memory_budget_mib)
    assert device("a", promised).fit().level > 0


@pytest.mark.parametrize(
    ("cores", "cpu", "short"),
    [
        (32, 0, ""),
        (32, 87, ""),  # 4.16 cores free
        (32, 88, "cpu need=4 free=3.84"),
        (8, 50, ""),  # exactly 4
        (8, 51, "cpu need=4 free=3.92"),
        (8, 100, "cpu need=4 free=0.00"),
        (0, 100, ""),  # the device does not report its cores: no figure is guessed
    ],
)
def test_the_free_cpu_of_the_heartbeat_decides(cores: int, cpu: int, short: str) -> None:
    item = device("a", figures(661 * GIB, 126 * GIB), cpu=cpu, cores=cores)
    assert item.fit().short == short
    assert (item.fit().level > 0) is (not short)


def test_the_refusal_names_what_is_full() -> None:
    """The hub's log and `NoPlacement.detail` say which of the three resources each device lacks."""
    room = figures(661 * GIB, 126 * GIB)
    items = [
        device("cpu", room, cpu=99),
        device("memory", figures(661 * GIB, 0)),
        device("disk", figures(0, 126 * GIB)),
    ]
    decision = choose(items, now=NOW)
    assert isinstance(decision, NoPlacement)
    assert decision.reason == "capacity_exhausted"
    assert "cpu:full(cpu need=4 free=0.32)" in decision.detail
    assert "memory:full(memory need_mib=8400 free_mib=0)" in decision.detail
    assert "disk:full(disk need_mib=16384 free_mib=-94822)" in decision.detail


def test_the_session_goes_to_the_least_occupied_device_not_to_the_one_with_a_full_vm() -> None:
    capacity = figures(661 * GIB, 126 * GIB)
    own, free = device("a", capacity, BESIDE["running"], occupancy=9), device("b", capacity, occupancy=1)
    decision = choose([own, free], now=NOW)
    assert isinstance(decision, Placement)
    assert decision.device_id == "b"
