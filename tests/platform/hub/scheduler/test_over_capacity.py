"""U-HUB-scheduler (a loaded device, ADR-819): the case of the addendum of ADR-626 of 2026-12-07 under the owner's rule.

The finding: a small device (12 cores, 32 GB) at 95 % CPU and without free memory kept its sessions and took new
ones, because the workgroup's running VM stood there, while the large devices ran at 36 to 38 %. ADR-626 answered it
with further keys (`cpu_over`, `memory_short`, a last resort) and a refusal by the runner. Under ADR-819 none of them
exists: the device with the lowest stored score takes the session, the smallest device ID among equal scores, and a
device is either eligible or not (03-api.md section 4.6.2).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple

from agent_hub.scheduler.core import RUNNING, Candidate, Capacity, Load, NoPlacement, Placement, Vm, choose, score

SMALL = "01900000-0000-7000-8000-00000000000a"
LARGE = "01900000-0000-7000-8000-00000000000b"
OTHER = "01900000-0000-7000-8000-00000000000c"
NOW = datetime(2026, 12, 7, 12, 0, 0, tzinfo=UTC)


class Reported(NamedTuple):
    """What a device reported in a heartbeat: its capacity and its load measurement (CPU use and RAM use)."""

    capacity: Capacity
    cpu_use_pct: int
    memory_use_pct: int


def reported(**changes: Any) -> Reported:
    """A small device as it reported itself in the finding of 2026-12-07 (12 cores, 32 GB, the CPU at 95 %, every
    byte above the reserve in use), unless `changes` says otherwise."""
    found: dict[str, Any] = {
        "vm_memory_budget_mib": 28672,
        "vm_memory_used_mib": 28672,
        "vm_slots_total": 3,
        "vm_slots_free": 0,
        "pool_ready": 0,
        "cpus": 12,
        "cpu_use_pct": 95,
        "memory_use_pct": 99,
        "memory_free_mib": 0,
        "memory_measured_free_mib": 0,
    } | changes
    return Reported(Capacity.of(found), found["cpu_use_pct"], found["memory_use_pct"])


def roomy(cpu_use_pct: int = 38) -> Reported:
    """A large device with room: 36 cores at 38 % (or `cpu_use_pct`), RAM free, free slots."""
    return reported(
        vm_memory_budget_mib=516096,
        vm_memory_used_mib=200000,
        vm_slots_total=60,
        vm_slots_free=30,
        cpus=36,
        cpu_use_pct=cpu_use_pct,
        memory_use_pct=36,
        memory_free_mib=300000,
        memory_measured_free_mib=300000,
    )


def device(device_id: str, report: Reported, *, vm: bool = False, age: int = 0, **fields: Any) -> Candidate:
    """An online candidate whose stored score is the one the hub computes from its report, measured `age` seconds
    ago; with a running VM of the workgroup (one session there) when `vm`."""
    vms = (Vm(f"vm-{device_id[-8:]}", RUNNING, 1),) if vm else ()
    value = score(report.cpu_use_pct, report.memory_use_pct)
    load = Load(score=value, measured_at=NOW - timedelta(seconds=age))
    return Candidate(device_id=device_id, online=True, capacity=report.capacity, vms=vms, load=load, **fields)


def chosen(*candidates: Candidate, pinned: bool = False) -> Placement:
    decision = choose(candidates, now=NOW, pinned=pinned)
    assert isinstance(decision, Placement)
    return decision


def test_the_loaded_small_device_loses_to_the_large_one_at_38_percent() -> None:
    small = device(SMALL, reported(), vm=True)
    assert small.load is not None
    assert small.load.score == 99  # the larger of 95 % CPU and 99 % RAM
    assert small.fit().level == 1  # it has room: the workgroup's running VM is there
    decision = chosen(small, device(LARGE, roomy()))
    assert decision.device_id == LARGE  # a new VM there, although the running VM is on the small device
    assert decision.detail == f"score=38 new_vm=yes pinned=no candidates={LARGE}:38,{SMALL}:99 not_eligible=-"


def test_between_36_and_38_percent_the_lower_one_wins() -> None:
    decision = chosen(
        device(SMALL, reported(), vm=True), device(LARGE, roomy(38)), device(OTHER, roomy(cpu_use_pct=30))
    )
    # OTHER: 30 % CPU and 36 % RAM make 36, LARGE: 38
    assert decision.device_id == OTHER
    assert decision.detail.startswith(f"score=36 new_vm=yes pinned=no candidates={OTHER}:36,{LARGE}:38,{SMALL}:99")


def test_the_ram_alone_loads_a_device_as_much_as_the_cpu() -> None:
    """The memory in use counts like the CPU: the scarcer resource is the score."""
    small = device(SMALL, reported(cpu_use_pct=10), vm=True)
    assert small.load is not None
    assert small.load.score == 99
    assert chosen(small, device(LARGE, roomy())).device_id == LARGE
    idle = device(SMALL, reported(cpu_use_pct=10, memory_use_pct=20), vm=True)
    assert chosen(idle, device(LARGE, roomy())).device_id == SMALL


def test_the_capacity_warning_is_no_part_of_the_order() -> None:
    """A device whose warning is on (no free memory for a new VM) but whose score is the lowest and which has room for
    the session - its running VM - takes it: the warning shows room for a VM and orders nothing."""
    small = device(SMALL, reported(cpu_use_pct=10, memory_use_pct=20), vm=True)
    assert small.capacity.low is True
    assert small.capacity.reasons == ("memory",)
    decision = chosen(small, device(LARGE, roomy()))
    assert (decision.device_id, decision.estimate_ms) == (SMALL, 2500)


def test_every_device_loaded_the_lowest_score_still_takes_the_session() -> None:
    """There is no bound a device must stay under: with every device at a high score the lowest one takes the session,
    and two at 100 are ordered by their ID."""
    assert chosen(device(SMALL, reported(), vm=True), device(LARGE, roomy(cpu_use_pct=100))).device_id == SMALL
    full = reported(cpu_use_pct=100, memory_use_pct=100)
    assert chosen(device(LARGE, full, vm=True), device(SMALL, full, vm=True)).device_id == SMALL


def test_there_is_no_last_resort() -> None:
    """A device that refused the workgroup since its last report, or without room, takes no session also when it is
    the only one: the session waits for the next report."""
    refused = device(SMALL, reported(), vm=True, refused=True)
    assert choose([refused], now=NOW) == NoPlacement("capacity_exhausted")
    without_room = device(SMALL, reported())
    assert without_room.fit().level == 0
    assert choose([without_room], now=NOW) == NoPlacement("capacity_exhausted")
    # with another eligible device the session goes there, whatever its score
    assert chosen(refused, device(LARGE, roomy(cpu_use_pct=100))).device_id == LARGE


def test_a_stale_score_keeps_the_idle_device_out() -> None:
    """A device whose measurement is older than 30 seconds is no candidate, also with the lowest number."""
    idle = device(OTHER, roomy(cpu_use_pct=1), age=31)
    decision = chosen(idle, device(SMALL, reported(), vm=True))
    assert decision.device_id == SMALL
    assert decision.detail.endswith(f"not_eligible={OTHER}:stale(31)")


def test_a_chosen_device_keeps_its_rule() -> None:
    """A device a person chose is the only candidate: its score decides nothing."""
    decision = chosen(device(SMALL, reported(), vm=True), pinned=True)
    assert decision.device_id == SMALL
    assert decision.detail == f"score=99 new_vm=no pinned=yes candidates={SMALL}:99 not_eligible=-"
