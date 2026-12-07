"""U-HUB-scheduler (core): the deterministic order, skipping, estimates and the capacity warning of 03-api.md
section 4.6.2 as a table; several VMs per workgroup, limits, booking, keys and a chosen device (ADR-075)."""

from __future__ import annotations

import itertools
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agent_hub.scheduler.core import (
    CAPACITY_REASONS,
    CATEGORIES,
    Candidate,
    Capacity,
    NoPlacement,
    Placement,
    Vm,
    choose,
    order,
)

A = "01900000-0000-7000-8000-00000000000a"
B = "01900000-0000-7000-8000-00000000000b"
C = "01900000-0000-7000-8000-00000000000c"
ROOT = Path(__file__).resolve().parents[4]


def cap(
    *,
    free: int = 4,
    total: int = 8,
    budget: int = 65536,
    used: int = 0,
    pool: int = 0,
    per_vm: int = 0,
    disk: int | None = None,
    host_free: int | None = None,
) -> Capacity:
    return Capacity(
        vm_memory_budget_mib=budget,
        vm_memory_used_mib=used,
        vm_slots_total=total,
        vm_slots_free=free,
        pool_ready=pool,
        sessions_per_vm=per_vm,
        disk_free_mib=disk,
        optional={} if host_free is None else {"memory_free_mib": host_free},
    )


def dev(
    device_id: str,
    *,
    online: bool = True,
    vm: str | None = None,
    vms: tuple[Vm, ...] = (),
    pending: int = 0,
    refused: bool = False,
    keys: bool = True,
    pinned_vm: str | None = None,
    **capacity: Any,
) -> Candidate:
    found = (Vm("vm-0000000a", vm),) if vm is not None else vms
    return Candidate(
        device_id=device_id,
        online=online,
        capacity=cap(**capacity),
        vms=found,
        pending=pending,
        refused=refused,
        keys=keys,
        pinned_vm=pinned_vm,
    )


# (name, candidates, expected device or reason, expected estimate)
TABLE: list[tuple[str, list[Candidate], str, int | None]] = [
    ("level 1 running VM beats more free slots", [dev(A, free=8), dev(B, vm="running", free=1)], B, 2500),
    ("level 2 stopped VM beats free slots", [dev(A, free=8, pool=3), dev(B, vm="stopped", free=1)], B, 6500),
    ("level 1 beats level 2", [dev(A, vm="stopped"), dev(B, vm="running")], B, 2500),
    ("level 3 most free slots", [dev(A, free=2), dev(B, free=5), dev(C, free=3)], B, 8000),
    ("level 3 with a warm pool", [dev(A, free=2, pool=1), dev(B, free=1, pool=5)], A, 3000),
    ("tie on slots: more free memory", [dev(A, free=4, used=60000), dev(B, free=4, used=1000)], B, 8000),
    ("tie on slots and memory: smallest ID", [dev(C, free=4), dev(A, free=4), dev(B, free=4)], A, 8000),
    ("tie between running VMs: more free slots", [dev(A, vm="running", free=1), dev(B, vm="running", free=2)], B, 2500),
    ("tie between running VMs: smallest ID", [dev(B, vm="running"), dev(A, vm="running")], A, 2500),
    ("tie between stopped VMs: more free memory", [dev(A, vm="stopped", used=9), dev(B, vm="stopped")], B, 6500),
    ("no free slot and no VM: skipped", [dev(A, free=0, pool=2), dev(B, free=1)], B, 8000),
    # ADR-471: a device with the capacity warning goes after every device without it, its VMs notwithstanding
    ("no free slot but a running VM: the free device first", [dev(A, free=0, vm="running"), dev(B, free=8)], B, 8000),
    ("no free slot but a stopped VM: the free device first", [dev(A, free=0, vm="stopped"), dev(B, free=8)], B, 8000),
    ("no free slot but a running VM: kept when alone", [dev(A, free=0, vm="running")], A, 2500),
    ("no free slot but a stopped VM: kept when alone", [dev(A, free=0, vm="stopped")], A, 6500),
    # ADR-471: the free RAM of the real host comes before the level, measured from the best device in whole session
    # VMs (8 GiB)
    (
        "a few MiB across an 8 GiB boundary: the running VM wins",
        [dev(A, vm="running", host_free=40959), dev(B, host_free=40961)],
        A,
        2500,
    ),
    (
        "more free host RAM beats a running VM",
        [dev(A, vm="running", host_free=20000), dev(B, host_free=40000)],
        B,
        8000,
    ),
    (
        "free host RAM within one VM: the running VM wins",
        [dev(A, vm="running", host_free=33000), dev(B, host_free=40000)],
        A,
        2500,
    ),
    (
        "a runner that reports no host RAM ranks after one that has free RAM",
        [dev(A, vm="running"), dev(B, host_free=16384)],
        B,
        8000,
    ),
    ("no free slot but a VM in another state: kept", [dev(A, free=0, vm="other"), dev(B, free=0)], A, 8000),
    ("offline device is never chosen", [dev(A, online=False, vm="running"), dev(B, free=1)], B, 8000),
    ("only offline devices", [dev(A, online=False), dev(B, online=False, vm="running")], "device_offline", None),
    ("no devices at all", [], "device_offline", None),
    ("every online device skipped", [dev(A, free=0), dev(B, online=False, free=8)], "capacity_exhausted", None),
    (
        "after a refusal a stopped VM needs a slot",
        [dev(A, free=0, vm="stopped", refused=True), dev(B, free=1)],
        B,
        8000,
    ),
    # HOT-32: the runner measured the running VM full and refused; a device with a free slot takes the session
    (
        "after a refusal a running VM needs a slot",
        [dev(A, free=0, vm="running", refused=True), dev(B, free=8)],
        B,
        8000,
    ),
    (
        "after a refusal a running VM: a device with a free slot, not with a running VM",
        [dev(A, free=0, vm="running", refused=True), dev(B, free=1), dev(C, free=0, vm="other", refused=True)],
        B,
        8000,
    ),
    ("after a refusal a running VM with a slot", [dev(A, free=1, vm="running", refused=True), dev(B, free=8)], A, 2500),
    ("after a refusal a running VM with a pool VM", [dev(A, free=0, pool=1, vm="running", refused=True)], A, 3000),
    # no device can do better: the refused device's running VM is asked again (its room may be back)
    ("after a refusal a running VM is the last resort", [dev(A, free=0, vm="running", refused=True)], A, 2500),
    (
        "after a refusal the last resort loses to any other level",
        [dev(A, free=0, vm="running", refused=True), dev(B, free=0, vm="stopped")],
        B,
        6500,
    ),
    ("after a refusal a stopped VM with a slot", [dev(A, free=1, vm="stopped", refused=True), dev(B, free=8)], A, 6500),
    (
        "after a refusal another state needs a slot",
        [dev(A, free=0, vm="other", refused=True)],
        "capacity_exhausted",
        None,
    ),
]

V1, V2, V3 = "vm-0000000a", "vm-0000000b", "vm-0000000c"

# ADR-075 section 3: room of the VMs (an older runner's `sessions_per_vm`), pending sessions, new VMs, keys and disk;
# no fixed number of VMs per workgroup (ADR-075 addendum 2)
VM_TABLE: list[tuple[str, list[Candidate], str, int | None]] = [
    ("full running VM: a new VM on the same device", [dev(A, per_vm=2, vms=(Vm(V1, "running", 2),))], A, 8000),
    (
        "full running VM: a device with room wins",
        [dev(A, per_vm=2, vms=(Vm(V1, "running", 2),)), dev(B, per_vm=2, vms=(Vm(V2, "running", 1),), free=1)],
        B,
        2500,
    ),
    (
        "full running VM and no slot: skipped",
        [dev(A, per_vm=2, free=0, vms=(Vm(V1, "running", 2),)), dev(B, free=1)],
        B,
        8000,
    ),
    (
        "pending sessions use the room first",
        [dev(A, per_vm=3, free=0, vms=(Vm(V1, "running", 1),), pending=2)],
        "capacity_exhausted",
        None,
    ),
    ("room left after pending", [dev(A, per_vm=3, free=0, vms=(Vm(V1, "running", 1),), pending=1)], A, 2500),
    (
        "pending beyond the room take a slot: the device with more slots left wins",
        [dev(A, per_vm=2, free=1, vms=(Vm(V1, "running", 2),), pending=1), dev(B, free=1)],
        B,
        8000,
    ),
    (
        "pending beyond the room take the last slot",
        [dev(A, per_vm=2, free=1, vms=(Vm(V1, "running", 2),), pending=2), dev(B, free=1)],
        B,
        8000,
    ),
    ("a stopped VM with room", [dev(A, per_vm=2, free=0, vms=(Vm(V1, "running", 2), Vm(V2, "stopped", 0)))], A, 6500),
    ("a stopped VM without room", [dev(A, per_vm=1, free=0, vms=(Vm(V1, "stopped", 1),))], "capacity_exhausted", None),
    (
        "any number of VMs of the workgroup",
        [dev(A, per_vm=1, vms=tuple(Vm(f"vm-{n:08x}", "running", 1) for n in range(50)))],
        A,
        8000,
    ),
    ("keys missing: skipped", [dev(A, keys=False, vm="running"), dev(B, free=1)], B, 8000),
    ("keys missing on the only device with room", [dev(A, keys=False, free=4), dev(B, free=0)], "keys_pending", None),
    ("keys missing and no room anywhere", [dev(A, keys=False, free=0)], "capacity_exhausted", None),
    ("disk too full for a new VM", [dev(A, disk=1000), dev(B, free=1, disk=20480)], B, 8000),
    (
        "the booting VM of a pending session",
        [dev(A, per_vm=2, free=0, vms=(Vm(V1, "running", 2),), pending=0)],
        "capacity_exhausted",
        None,
    ),
    ("pending session on a fresh device", [dev(A, per_vm=2, free=1, pending=1), dev(B, free=1)], B, 8000),
    ("disk too full but a running VM", [dev(A, disk=0, vm="running")], A, 2500),
    (
        "no free slot but a ready pool VM: a new VM",
        [dev(A, per_vm=1, free=0, pool=1, vms=(Vm(V1, "running", 1),))],
        A,
        3000,
    ),
    (
        "running VM most room is not needed for the device order",
        [dev(B, per_vm=4, vms=(Vm(V1, "running", 3),)), dev(A, per_vm=4, vms=(Vm(V2, "running", 0),))],
        A,
        2500,
    ),
    (
        "a current runner reports no number: a running VM has room",
        [dev(A, free=0, vms=(Vm(V1, "running", 40),))],
        A,
        2500,
    ),
]


@pytest.mark.parametrize(("name", "candidates", "expected", "estimate"), VM_TABLE, ids=[row[0] for row in VM_TABLE])
def test_vm_table(name: str, candidates: list[Candidate], expected: str, estimate: int | None) -> None:
    decision = choose(candidates)
    if estimate is None:
        assert decision == NoPlacement(expected), name
    else:
        assert isinstance(decision, Placement), name
        assert (decision.device_id, decision.estimate_ms) == (expected, estimate), name


def test_the_fit_names_a_new_vm() -> None:
    assert dev(A, per_vm=1, vms=(Vm(V1, "running", 1),)).fit().new_vm is True
    assert dev(A, vm="running").fit().new_vm is False


def test_a_chosen_vm_counts_alone() -> None:
    vms = (Vm(V1, "running", 2), Vm(V2, "running", 0))
    assert choose([dev(A, per_vm=2, vms=vms, pinned_vm=V2)], pinned=True) == Placement(A, 2500)
    assert choose([dev(A, per_vm=2, vms=vms, pinned_vm=V1)], pinned=True) == NoPlacement("placement_full")
    # a chosen VM never gets a new VM, also not for pending sessions beyond its room
    assert choose([dev(A, per_vm=2, vms=vms, pinned_vm=V1, pending=3)], pinned=True) == NoPlacement("placement_full")
    assert choose([dev(A, online=False, vm="running")], pinned=True) == NoPlacement("placement_offline")
    assert choose([dev(A, vm="running", keys=False)], pinned=True) == NoPlacement("keys_pending")


def test_order_with_vms_does_not_depend_on_the_input_order() -> None:
    candidates = [
        dev(A, per_vm=2, vms=(Vm(V1, "running", 2),)),
        dev(B, per_vm=2, vms=(Vm(V2, "running", 1), Vm(V3, "stopped", 0))),
        dev(C, per_vm=2, free=1),
    ]
    decisions = {choose(list(permutation)) for permutation in itertools.permutations(candidates)}
    assert decisions == {Placement(device_id=B, estimate_ms=2500)}
    assert [item.device_id for item in order(candidates)] == [B, A, C]


def test_a_device_catching_up_goes_after_every_device_with_room() -> None:
    """The incident of a newly added device: its inbox still pages through the workgroup's events, so a prompt placed
    there would wait behind them; another device with room goes first, however good the first one's fit is."""
    behind = dev(A, vm="running", free=8)
    caught_up = replace(behind, device_id=B, catching_up=False)
    assert choose([replace(behind, catching_up=True), dev(B, free=1)]) == Placement(B, 8000)
    assert choose([replace(behind, catching_up=True), replace(caught_up, vms=())]) == Placement(B, 8000)
    assert [item.device_id for item in order([replace(behind, catching_up=True), dev(B, vm="stopped", free=1)])] == [
        B,
        A,
    ]
    # it is still chosen when it is the only device with room: no waiting reason, the task starts there
    assert choose([replace(behind, catching_up=True)]) == Placement(A, 2500)
    assert choose([replace(behind, catching_up=True), dev(B, free=0)]) == Placement(A, 2500)
    # and before a device that refused the workgroup and has no free slot (level 4: no room measured)
    refused = dev(B, vm="running", free=0, refused=True)
    assert choose([refused, replace(dev(A, free=1), catching_up=True)]) == Placement(A, 8000)
    # among devices that all catch up, the ordinary order decides
    assert choose([replace(dev(A, free=1), catching_up=True), replace(dev(B, free=5), catching_up=True)]) == Placement(
        B, 8000
    )


def test_the_place_of_the_work_queue_key() -> None:
    """A device whose work starts wait (`work_waits`) ranks right after the level-4 key and before the catch-up, the CPU
    over its bound and the memory warning of ADR-626 (03-api.md section 4.6.2, ADR-471 addendum of 2026-12-07): each
    case fails if the key moves behind the one it is compared with."""
    waiting = replace(dev(A, free=8), work_waits=True)
    # after a device still catching up (fails with the key after `catching_up`)
    assert [item.device_id for item in order([waiting, replace(dev(B, free=8), catching_up=True)])] == [B, A]
    # before a level-4 device: one that refused the workgroup and has no free slot (fails with the key first)
    refused = dev(B, vm="running", free=0, refused=True)
    assert [item.device_id for item in order([waiting, refused])] == [A, B]
    # after a device over its CPU bound with room (fails with the key after `cpu_over`)
    busy = replace(
        dev(B, free=8), capacity=replace(cap(free=8), optional={"cpu_load_pct": 120, "cpu_load_max_pct": 94})
    )
    assert busy.cpu_over
    assert not busy.capacity.memory_short
    assert [item.device_id for item in order([waiting, busy])] == [B, A]
    # after a device short of memory with room (fails with the key after `memory_short`)
    short = dev(B, vm="running", free=0)
    assert short.capacity.memory_short
    assert not short.cpu_over
    assert [item.device_id for item in order([waiting, short])] == [B, A]
    # the placement log names the key a waiting device lost on
    found = choose([waiting, dev(B, free=1)])
    assert isinstance(found, Placement)
    assert found.device_id == B
    assert found.detail.endswith(f"passed_over={A}:work_waits")


def test_categories_cover_every_waiting_reason() -> None:
    assert set(CATEGORIES.values()) == {
        "waiting_for_capacity",
        "waiting_for_device",
        "waiting_for_credit",
        "interrupted",  # ADR-087: the main session's device failed
    }
    assert {"capacity_exhausted", "wg_vm_limit", "no_device", "platform_access_required"} <= set(CATEGORIES)


@pytest.mark.parametrize(("name", "candidates", "expected", "estimate"), TABLE, ids=[row[0] for row in TABLE])
def test_scheduler_table(name: str, candidates: list[Candidate], expected: str, estimate: int | None) -> None:
    decision = choose(candidates)
    if estimate is None:
        assert decision == NoPlacement(expected), name
    else:
        assert decision == Placement(device_id=expected, estimate_ms=estimate), name


def test_the_decision_does_not_depend_on_the_input_order() -> None:
    candidates = [dev(A, free=4), dev(B, free=4), dev(C, free=4, vm="stopped"), dev("0" * 8, online=False)]
    decisions = {choose(list(permutation)) for permutation in itertools.permutations(candidates)}
    assert decisions == {Placement(device_id=C, estimate_ms=6500)}
    assert [item.device_id for item in order(reversed(candidates))] == [C, A, B]


@pytest.mark.parametrize(
    ("capacity", "low"),
    [
        ({"vm_slots_total": 10, "vm_slots_free": 1}, False),
        ({"vm_slots_total": 10, "vm_slots_free": 0}, True),
        ({"vm_slots_total": 56, "vm_slots_free": 5}, True),
        ({"vm_slots_total": 56, "vm_slots_free": 6}, False),
        ({"vm_slots_total": 0, "vm_slots_free": 0}, True),
    ],
)
def test_capacity_low_below_ten_percent(capacity: dict[str, int], low: bool) -> None:
    """A runner that reports no free memory: its VM slots, named as `slots`."""
    found = Capacity.of(capacity)
    assert found.low is low
    assert found.warning() == {"capacity_low": low, "capacity_reasons": ["slots"] if low else []}


GIB = 1024
BUSY_HOST = {"vm_memory_budget_mib": 488 * GIB, "vm_slots_total": 59, "vm_slots_free": 0, "cpus": 36}
"""A host of the finding of 2026-12-02 (placeholder numbers): 488 GiB above the reserve, 36 cores, no VM slot free."""


@pytest.mark.parametrize(
    ("reported", "cpu", "memory"),
    [
        # the CPU over its bound (load 60 of 36 cores, bound 34): low by the CPU alone, 259 GiB are free
        ({"memory_free_mib": 259 * GIB, "cpu_load_pct": 167, "cpu_load_max_pct": 94}, True, False),
        # on the bound: not over it
        ({"memory_free_mib": 259 * GIB, "cpu_load_pct": 94, "cpu_load_max_pct": 94}, False, False),
        # under a tenth of the RAM above the reserve free (exact integer form: 49971 MiB is the tenth)
        ({"memory_free_mib": 49971, "cpu_load_pct": 50, "cpu_load_max_pct": 94}, False, True),
        ({"memory_free_mib": 49972, "cpu_load_pct": 50, "cpu_load_max_pct": 94}, False, False),
        # both
        ({"memory_free_mib": 0, "cpu_load_pct": 200, "cpu_load_max_pct": 94}, True, True),
        # a load without its bound is no CPU verdict
        ({"memory_free_mib": 259 * GIB, "cpu_load_pct": 200}, False, False),
    ],
)
def test_capacity_low_follows_the_inputs_the_runner_reports(reported: dict[str, int], cpu: bool, memory: bool) -> None:
    """DEVICE-CPU: a runner that reports its free memory and CPU load is judged by its own rule - the CPU over the
    admission's bound or under 10 % of the RAM above the reserve free - not by the VM slots it derives from them (no
    slot is free while its CPU is over the bound, so the slots could not tell the two apart). A runner before
    CAPACITY-STATE reports one memory figure: short, it is named `memory`."""
    capacity = Capacity.of({**BUSY_HOST, **reported})
    reasons = [*(["cpu"] if cpu else []), *(["memory"] if memory else [])]
    assert (capacity.cpu_short, list(capacity.reasons), capacity.low) == (cpu, reasons, cpu or memory)
    assert capacity.json() == {"vm_memory_used_mib": 0, "pool_ready": 0, **BUSY_HOST, **reported}


def test_a_device_without_ram_above_its_reserve_is_short_of_memory() -> None:
    capacity = Capacity.of({"memory_free_mib": 0, "cpu_load_pct": 0, "cpu_load_max_pct": 94})
    assert (capacity.cpu_short, capacity.reasons, capacity.low) == (False, ("memory",), True)
    measured = Capacity.of({"memory_free_mib": 0, "memory_measured_free_mib": 0, "memory_queued_mib": 0})
    assert measured.reasons == ("memory",)

    # no RAM: no share of it in use; the reasons name the memory, the CPU is not short
    assert capacity.fields() == {
        "capacity": capacity.json(),
        "capacity_low": True,
        "capacity_reasons": ["memory"],
        "memory_use": {"used_mib": 0, "budget_mib": 0, "share": 0, "short": True, "low_below_mib": 0},
        "cpu_use": {
            "load_pct": 0,
            "bound_pct": 94,
            "short": False,
            "share": 0,
            "cores": None,
            "load_cores": None,
            "bound_cores": None,
        },
        "session_limit": None,
    }


@pytest.mark.parametrize(
    ("reported", "reasons"),
    [
        ({"memory_free_mib": 259 * GIB, "cpu_load_pct": 167, "cpu_load_max_pct": 94}, ["cpu"]),
        ({"memory_free_mib": 0, "cpu_load_pct": 200, "cpu_load_max_pct": 94}, ["cpu", "memory"]),
        ({"memory_free_mib": 49971, "cpu_load_pct": 50, "cpu_load_max_pct": 94}, ["memory"]),
        ({"memory_free_mib": 49972, "cpu_load_pct": 50, "cpu_load_max_pct": 94}, []),
        # an older runner without `memory_free_mib`: short by its VM slots (none of 59 free)
        ({}, ["slots"]),
        ({"vm_slots_free": 6}, []),
    ],
)
def test_the_reasons_of_the_capacity_warning(reported: dict[str, int], reasons: list[str]) -> None:
    """M6: `reasons` names what makes `low` true, in the order cpu, memory, slots; empty exactly when not low, and the
    served `memory_use` is short exactly by the really free memory or the slots."""
    capacity = Capacity.of({**BUSY_HOST, **reported})
    assert capacity.reasons == tuple(reasons)
    assert capacity.memory_use()["short"] is bool({"memory", "slots"} & set(reasons))
    assert capacity.low is bool(reasons)


def test_the_cpu_and_memory_figures_and_the_session_limit() -> None:
    """M6: the CPU in cores needs the reported cores (60.12 of 36 cores against a bound of 33.84), the busy share is at
    most 1; the memory in use is at most the budget; an older runner's session limit per VM is served, 0 is none."""
    load = {"cpu_load_pct": 167, "cpu_load_max_pct": 94}
    capacity = Capacity.of({**BUSY_HOST, "vm_memory_used_mib": 600 * GIB, **load, "sessions_per_vm": 4})
    assert capacity.cpu_use() == {
        "load_pct": 167,
        "bound_pct": 94,
        "short": True,
        "share": 1,
        "cores": 36,
        "load_cores": 60.12,
        "bound_cores": 33.84,
    }
    assert capacity.memory_use()["used_mib"] == capacity.memory_use()["budget_mib"] == 488 * GIB
    assert capacity.memory_use()["share"] == 1
    assert capacity.session_limit == 4
    assert Capacity.of({**BUSY_HOST, "sessions_per_vm": 0}).session_limit is None
    assert Capacity.of(BUSY_HOST).cpu_use() is None


M6 = {
    "vm_memory_budget_mib": 28672,
    "vm_memory_used_mib": 16853,
    "vm_slots_total": 3,
    "vm_slots_free": 1,
    "pool_ready": 0,
    "cpus": 12,
    "cpu_load_pct": 17,
    "cpu_load_max_pct": 92,
}
"""The Mac mini of the owner's report (2026-12-04): 28 GiB above the reserve, 16.5 GiB in use, 11.5 GiB really free,
one VM slot free, the CPU at 2 of 12 cores (the tenth of the RAM above the reserve is 2867.2 MiB)."""


@pytest.mark.parametrize(
    ("memory", "reasons", "host_free"),
    [
        # what the M6 really had: 11.5 GiB free, two work VMs of 8 GiB waiting in its queue - not "memory", the queue
        (
            {"memory_free_mib": 11818, "memory_measured_free_mib": 11818, "memory_queued_mib": 16384, "vms_queued": 2},
            ["queued"],
            0,
        ),
        # the queue leaves more than a tenth: nothing is short, the device still ranks by what the queue leaves
        (
            {"memory_free_mib": 11818, "memory_measured_free_mib": 11818, "memory_queued_mib": 8192, "vms_queued": 1},
            [],
            3626,
        ),
        # on the tenth: 2868 MiB left is not short, 2867 MiB is (exact integer form)
        ({"memory_free_mib": 11818, "memory_measured_free_mib": 11818, "memory_queued_mib": 8950}, [], 2868),
        ({"memory_free_mib": 11818, "memory_measured_free_mib": 11818, "memory_queued_mib": 8951}, ["queued"], 2867),
        # really short of memory (measured) with VMs waiting: both are named (the queue's verdict is never a guess)
        (
            {"memory_free_mib": 1000, "memory_measured_free_mib": 1000, "memory_queued_mib": 8192, "vms_queued": 1},
            ["memory", "queued"],
            0,
        ),
        # really short of memory, nothing waits: `memory` alone
        ({"memory_free_mib": 1000, "memory_measured_free_mib": 1000, "memory_queued_mib": 0}, ["memory"], 1000),
        # the RAM is free, but every place is promised: the promise room is the smaller one
        ({"memory_free_mib": 0, "memory_measured_free_mib": 11818, "memory_queued_mib": 0}, ["promised"], 0),
        # every place promised and VMs waiting: both
        (
            {"memory_free_mib": 0, "memory_measured_free_mib": 11818, "memory_queued_mib": 8192, "vms_queued": 1},
            ["promised", "queued"],
            0,
        ),
        # both the measured RAM and, below it, the promise
        (
            {"memory_free_mib": 500, "memory_measured_free_mib": 2000, "memory_queued_mib": 0},
            ["memory", "promised"],
            500,
        ),
        # the promise binds, but leaves more than a tenth: not short
        ({"memory_free_mib": 5000, "memory_measured_free_mib": 11818, "memory_queued_mib": 0}, [], 5000),
        # a runner that does not report its queue: none is subtracted
        ({"memory_free_mib": 11818, "memory_measured_free_mib": 11818}, [], 11818),
    ],
)
def test_the_reasons_name_what_is_short(memory: dict[str, int], reasons: list[str], host_free: int) -> None:
    """CAPACITY-STATE: the hub names what is really short - the measured RAM, the promise or the queue - instead of
    calling a queue "memory"; the warning itself and the placement order stay what they were (the RAM less the queue,
    `host_free_mib`)."""
    capacity = Capacity.of({**M6, **memory})
    assert capacity.warning() == {"capacity_low": bool(reasons), "capacity_reasons": reasons}
    assert capacity.host_free_mib == host_free
    # the same warning as the one figure of a runner before CAPACITY-STATE (its `memory_free_mib` less its queue)
    old = Capacity.of({**M6, "memory_free_mib": max(memory["memory_free_mib"] - memory.get("memory_queued_mib", 0), 0)})
    assert old.low is capacity.low
    assert old.host_free_mib == capacity.host_free_mib


def test_every_reason_is_in_the_contract() -> None:
    """The reasons the hub names are the contract's enum, in its order (contracts/common.json)."""
    schema = json.loads((ROOT / "contracts" / "common.json").read_text())["$defs"]["capacity_reasons"]
    assert tuple(schema["items"]["enum"]) == CAPACITY_REASONS
    assert schema["maxItems"] == len(CAPACITY_REASONS)
    both = Capacity.of({**M6, "cpu_load_pct": 99, "memory_free_mib": 0, "memory_measured_free_mib": 0})
    assert both.reasons == ("cpu", "memory")


def test_the_memory_bar_is_short_only_when_the_host_itself_is() -> None:
    """M6 with CAPACITY-STATE: RAM promised or queued for leaves the served memory bar not short (its badge is amber);
    the really free memory short makes it short."""
    queued = Capacity.of(
        {**M6, "memory_free_mib": 11818, "memory_measured_free_mib": 11818, "memory_queued_mib": 16384}
    )
    assert (queued.reasons, queued.memory_use()["short"]) == (("queued",), False)
    promised = Capacity.of({**M6, "memory_free_mib": 0, "memory_measured_free_mib": 11818})
    assert (promised.reasons, promised.memory_use()["short"]) == (("promised",), False)
    short = Capacity.of({**M6, "memory_free_mib": 1000, "memory_measured_free_mib": 1000, "memory_queued_mib": 0})
    assert (short.reasons, short.memory_use()["short"]) == (("memory",), True)


@pytest.mark.parametrize(
    "stored",
    [None, [], {"vm_slots_free": True}, {"vm_slots_free": "3"}, {"vm_slots_free": -4}, {"vm_slots_free": 1.5}],
)
def test_malformed_capacity_counts_as_zero(stored: Any) -> None:
    capacity = Capacity.of(stored)
    assert capacity.vm_slots_free == 0
    assert capacity.json() == {
        "vm_memory_budget_mib": 0,
        "vm_memory_used_mib": 0,
        "vm_slots_total": 0,
        "vm_slots_free": 0,
        "pool_ready": 0,
    }


def test_optional_counters_and_settings_are_kept() -> None:
    stored = {
        "vm_memory_budget_mib": 8,
        "vm_memory_used_mib": 0,
        "vm_slots_total": 1,
        "vm_slots_free": 1,
        "pool_ready": 0,
        "sessions_per_vm": 16,
        "disk_free_mib": 30000,
        "cpus": 18,
    }
    capacity = Capacity.of(stored)
    assert (capacity.sessions_per_vm, capacity.disk_free_mib) == (16, 30000)
    assert capacity.json() == stored
    assert capacity.room(15) == 1
    assert capacity.room(20) == 0


def busy(
    device_id: str,
    load: int | None,
    *,
    bound: int = 94,
    cpus: int | None = 36,
    starting: int = 0,
    vm: str | None = None,
    host_free: int = 200 * GIB,
    budget: int = 488 * GIB,
) -> Candidate:
    """A device of the case of 2026-12-04 (ADR-626) with its CPU load, bound and starts in flight."""
    optional = {"memory_free_mib": host_free, "cpu_load_max_pct": bound}
    if load is not None:
        optional["cpu_load_pct"] = load
    if cpus is not None:
        optional["cpus"] = cpus
    capacity = Capacity(vm_memory_budget_mib=budget, vm_slots_total=59, vm_slots_free=8, optional=optional)
    return Candidate(
        device_id=device_id,
        online=True,
        capacity=capacity,
        vms=(Vm("vm-0000000a", vm),) if vm is not None else (),
        starting=starting,
    )


CPU_TABLE: list[tuple[str, list[Candidate], str]] = [
    # ADR-626: level 1 does not win on a device over its CPU bound while another is under it
    ("over the bound: the running VM loses", [busy(A, 97, vm="running"), busy(B, 72)], B),
    ("over the bound: also to a stopped VM elsewhere", [busy(A, 97, vm="running"), busy(B, 90, vm="stopped")], B),
    ("on the bound is not over it", [busy(A, 94, vm="running"), busy(B, 80)], A),
    # within one step of CPU headroom from the best device the level decides (no flapping for a few points)
    ("headroom within one step: the running VM wins", [busy(A, 80, vm="running"), busy(B, 61)], A),
    ("headroom one step apart: the device with more", [busy(A, 80, vm="running"), busy(B, 60)], B),
    (
        "the idle small device first, its RAM notwithstanding",
        [busy(A, 70, vm="running"), busy(C, 12, bound=92, cpus=12, host_free=8400, budget=28672)],
        C,
    ),
    # starts in flight count: 3 starting sessions add 7 points on 36 cores (3 x 75 / 36, rounded up)
    ("starts in flight push a device over", [busy(A, 88, vm="running", starting=3), busy(B, 50)], B),
    ("starts in flight keep a device within", [busy(A, 87, vm="running", starting=1), busy(B, 75)], A),
    ("starts without cores add nothing", [busy(A, 90, vm="running", starting=40, cpus=None), busy(B, 75)], A),
    ("a device without a load report counts as on its bound", [busy(A, None, vm="running"), busy(B, 80)], A),
    ("a device without a load report after one with a step more", [busy(A, None, vm="running"), busy(B, 70)], B),
    # every device over its bound: the one least over its own bound, a step ahead of the others
    ("all over: the least over", [busy(A, 140, vm="running"), busy(B, 99), busy(C, 120, bound=92, cpus=12)], B),
    # every device over its bound and within one step: the CPU step ties them, the level decides
    ("all over within one step: the running VM wins", [busy(A, 99, vm="running"), busy(B, 96)], A),
    # the CPU over its bound ranks after a device short of memory
    (
        "CPU over before memory short",
        [busy(A, 97, vm="running"), busy(B, 50, host_free=1000)],
        B,
    ),
    ("memory short after a device that is not", [busy(A, 50, host_free=1000, vm="running"), busy(B, 55)], B),
    # the steps are measured within the devices that tie on the keys before them: an idle device that already lost on
    # memory or the catch-up does not split two close devices into two steps
    (
        "an idle device short of memory does not move the CPU step",
        [
            busy(A, 54, vm="running"),
            busy(B, 53),
            busy(C, 12, bound=92, cpus=12, host_free=1000, budget=28672),
        ],
        A,
    ),
    (
        "an idle device catching up does not move the CPU step",
        [busy(A, 54, vm="running"), busy(B, 53), replace(busy(C, 12, bound=92, cpus=12), catching_up=True)],
        A,
    ),
    (
        "a device catching up does not move the RAM step",
        [
            busy(A, 50, vm="running", host_free=100 * GIB),
            busy(B, 50, host_free=101 * GIB),
            replace(busy(C, 50, host_free=108 * GIB + GIB // 2), catching_up=True),
        ],
        A,
    ),
    (
        "a device a CPU step behind does not move the RAM step",
        [
            busy(A, 50, vm="running", host_free=100 * GIB),
            busy(B, 52, host_free=105 * GIB),
            busy(C, 90, host_free=200 * GIB),
        ],
        A,
    ),
]


@pytest.mark.parametrize(("name", "candidates", "expected"), CPU_TABLE, ids=[row[0] for row in CPU_TABLE])
def test_the_cpu_order(name: str, candidates: list[Candidate], expected: str) -> None:
    decision = choose(candidates)
    assert isinstance(decision, Placement), name
    assert decision.device_id == expected, name
    assert {choose(list(permutation)) for permutation in itertools.permutations(candidates)} == {decision}


def test_the_projected_load() -> None:
    assert busy(A, 88, starting=3).cpu_load_pct() == 95
    assert busy(A, 88, starting=3).cpu_headroom_pct() == -1
    assert busy(A, 88, starting=3).cpu_over is True
    assert busy(A, 88, starting=3, cpus=None).cpu_load_pct() == 88
    assert busy(A, 88, cpus=0, starting=3).cpu_load_pct() == 88
    assert busy(A, None).cpu_load_pct() is None
    assert busy(A, None).cpu_headroom_pct() == 0
    assert busy(A, None).cpu_over is False
    # a load without its bound is no CPU figure either
    no_bound = Candidate(A, True, Capacity(optional={"cpu_load_pct": 50, "cpus": 4}), starting=2)
    assert (no_bound.cpu_load_pct(), no_bound.cpu_headroom_pct(), no_bound.cpu_over) == (None, 0, False)


def test_the_placement_names_its_reasons() -> None:
    """The placement log (ADR-626): the chosen device's facts and, per other device, the first key it lost on."""
    decision = choose(
        [
            busy(A, 97, vm="running"),
            busy(B, 60, starting=2),
            busy(C, 40, bound=92, cpus=12, host_free=8400, budget=28672),
            busy("01900000-0000-7000-8000-00000000000d", None),
        ]
    )
    assert isinstance(decision, Placement)
    assert decision.device_id == C
    assert decision.detail == (
        "level=3 new_vm=yes cpu=40+0/92 starting=0 memory_free_mib=8400"
        f" passed_over={B}:cpu_step,01900000-0000-7000-8000-00000000000d:cpu_step,{A}:cpu_over"
    )
    alone = choose([busy(A, None, vm="running")])
    assert isinstance(alone, Placement)
    assert alone.detail == "level=1 new_vm=no cpu=unreported starting=0 memory_free_mib=204800 passed_over=-"
    # the text is no part of the decision
    assert alone == Placement(A, 2500)


def test_capacity_counters_are_capped_and_memory_never_negative() -> None:
    capacity = Capacity.of({"vm_memory_budget_mib": 2**60, "vm_memory_used_mib": 2**61})
    assert capacity.vm_memory_budget_mib == 2**53 - 1
    assert capacity.free_memory_mib == 0
