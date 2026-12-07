"""U-HUB-scheduler (over capacity, ADR-626 addendum 2026-12-07): a device over its capacity - its CPU load with its
starts in flight over the admission's bound (`Candidate.cpu_over`) or short of memory (`Capacity.memory_short`) - gets
no new session while another usable device is not (and is neither the last resort, nor waiting with work starts, nor
catching up), also when it is the only one with a running VM of the workgroup (level 1); with every usable device over
its capacity the order still places the session (the last resort), and a chosen device keeps its rule (03-api.md
section 4.6.2)."""

from __future__ import annotations

from typing import Any

from agent_hub.scheduler.core import RUNNING, Candidate, Capacity, Placement, Vm, choose

SMALL = "01900000-0000-7000-8000-00000000000a"
LARGE = "01900000-0000-7000-8000-00000000000b"
OTHER = "01900000-0000-7000-8000-00000000000c"


def reported(**changes: Any) -> Capacity:
    """A small device as it reported itself in the finding of 2026-12-07 (12 cores, 32 GB), unless `changes` says
    otherwise."""
    found: dict[str, Any] = {
        "vm_memory_budget_mib": 28672,
        "vm_memory_used_mib": 28672,
        "vm_slots_total": 3,
        "vm_slots_free": 0,
        "pool_ready": 0,
        "cpus": 12,
        "cpu_load_pct": 95,
        "cpu_load_max_pct": 92,
        "memory_free_mib": 0,
        "memory_measured_free_mib": 0,
    }
    return Capacity.of(found | changes)


def roomy() -> Capacity:
    """A large device with room: 36 cores at 38 %, RAM free, free slots."""
    return reported(
        vm_memory_budget_mib=516096,
        vm_memory_used_mib=200000,
        vm_slots_total=60,
        vm_slots_free=30,
        cpus=36,
        cpu_load_pct=38,
        cpu_load_max_pct=94,
        memory_free_mib=300000,
        memory_measured_free_mib=300000,
    )


def device(device_id: str, capacity: Capacity, *, vm: bool = False, starting: int = 0) -> Candidate:
    """An online candidate, with a running VM of the workgroup (one session there) when `vm`."""
    vms = (Vm(f"vm-{device_id[-8:]}", RUNNING, 1),) if vm else ()
    return Candidate(device_id=device_id, online=True, capacity=capacity, vms=vms, starting=starting)


def chosen(*candidates: Candidate, pinned: bool = False) -> Placement:
    decision = choose(candidates, pinned=pinned)
    assert isinstance(decision, Placement)
    return decision


def test_a_device_over_its_cpu_and_memory_loses_even_with_the_workgroups_running_vm() -> None:
    small = device(SMALL, reported(), vm=True)
    assert (small.cpu_over, small.capacity.memory_short, small.capacity.low) == (True, True, True)
    assert small.fit().level == 1  # the room of a running VM is unbounded: level 1 without a free slot
    decision = chosen(small, device(LARGE, roomy()))
    assert decision.device_id == LARGE  # a new VM there (level 3) before the running VM on the device over capacity
    assert f"passed_over={SMALL}:cpu_over" in decision.detail


def test_a_device_short_of_memory_alone_loses_as_well() -> None:
    small = device(SMALL, reported(cpu_load_pct=40), vm=True)
    assert (small.cpu_over, small.capacity.memory_short) == (False, True)
    decision = chosen(small, device(LARGE, roomy()))
    assert decision.device_id == LARGE
    assert f"passed_over={SMALL}:memory_short" in decision.detail


def test_the_starts_in_flight_put_a_device_over_its_cpu_bound() -> None:
    # 85 % reported, two starts in flight add 13 points on 12 cores: 98 over the bound of 92
    capacity = reported(cpu_load_pct=85, memory_free_mib=20000, memory_measured_free_mib=20000)
    assert (capacity.cpu_short, capacity.memory_short) == (False, False)
    small = device(SMALL, capacity, vm=True, starting=2)
    assert small.cpu_over
    decision = chosen(small, device(LARGE, roomy()))
    assert decision.device_id == LARGE
    assert f"passed_over={SMALL}:cpu_over" in decision.detail


def test_with_every_device_over_its_capacity_the_session_is_still_placed() -> None:
    """The last resort: the order places the session on the device that is least over (memory before CPU, ADR-626);
    the runner there admits it once it refused the task's earlier attempt (05-runner.md section 3.3)."""
    cpu_only = device(OTHER, reported(memory_free_mib=20000, memory_measured_free_mib=20000), vm=True)
    both = device(SMALL, reported(), vm=True)
    decision = chosen(both, cpu_only)
    assert decision.device_id == OTHER
    assert f"passed_over={SMALL}:memory_short" in decision.detail
    assert chosen(both).device_id == SMALL  # alone over its capacity: still placed, the platform never stops


def test_only_the_first_keys_rank_after_a_device_over_its_capacity() -> None:
    """The last resort, a device whose work starts wait and a device catching up rank after it (keys 1-3)."""
    small = device(SMALL, reported(), vm=True)
    waits = Candidate(device_id=LARGE, online=True, capacity=roomy(), work_waits=True)
    late = Candidate(device_id=OTHER, online=True, capacity=roomy(), catching_up=True)
    decision = chosen(small, waits, late)
    assert decision.device_id == SMALL
    assert f"passed_over={OTHER}:catching_up,{LARGE}:work_waits" in decision.detail


def test_a_chosen_device_over_its_capacity_keeps_its_rule() -> None:
    assert chosen(device(SMALL, reported(), vm=True), pinned=True).device_id == SMALL
