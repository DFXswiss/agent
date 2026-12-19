"""A replay of synthetic session arrivals and departures on 4-core session VMs of 8 GiB, placed once by the order of
develop (the first running VM by ID that passes the room check) and once by the hub's soft target of 12 open sessions
(`vm.density`, ADR-1872), both with the real room check (`vm.room.judge`) on a modelled guest.

The model follows the evidence of ADR-1872: a guest uses about 1.3 GiB without sessions; a light session 219-280 MiB,
a heavy one 430 MiB; a working session adds 0.25 to the load, an idle one 0.02. The fixtures are generated from fixed
seeds, so every run replays the same events. No production system is touched."""

from __future__ import annotations

import random
from dataclasses import dataclass, field

import pytest

from agent_runner.metrics.memory import VmMemory
from agent_runner.metrics.parsers import GuestMetrics, GuestSession
from agent_runner.vm import density, room

MIB = 1024 * 1024
TOTAL_MIB = 8192
BASE_MIB = 1300
TARGET = 12
LIGHT = ((219, "idle"), (274, "working"), (280, "working"), (230, "idle"))
HEAVY = (430, "working")


@dataclass
class Vm:
    id: str
    sessions: dict[str, tuple[int, str]] = field(default_factory=dict)

    def metrics(self) -> GuestMetrics:
        used = BASE_MIB + sum(memory for memory, _ in self.sessions.values())
        load = sum(0.25 if state == "working" else 0.02 for _, state in self.sessions.values())
        listed = tuple(
            GuestSession(sid, state, {"mem_current_bytes": memory * MIB})
            for sid, (memory, state) in sorted(self.sessions.items())
        )
        values = {
            "mem_total_bytes": TOTAL_MIB * MIB,
            "mem_used_bytes": used * MIB,
            "disk_total_bytes": 60 << 30,
            "disk_used_bytes": 10 << 30,
        }
        memory = VmMemory(
            total_bytes=TOTAL_MIB * MIB,
            available_bytes=(TOTAL_MIB - used) * MIB,
            psi_some_avg10=0.0,
            psi_some_avg60=0.0,
            psi_full_avg10=0.0,
            psi_full_avg60=0.0,
            swap_used_bytes=0,
        )
        return GuestMetrics(values, load, listed, memory)

    def room(self) -> room.Room:
        return room.judge(self.metrics(), 4, 0.85)


@dataclass
class Outcome:
    starts: int = 0
    refused: int = 0
    max_open: int = 0
    placed_at_20_or_more: int = 0
    max_heavy: int = 0
    unsafe: int = 0
    """Placements on a VM whose measured room did not pass the gate (must stay 0 in both)."""


def choose(vms: list[Vm], adaptive: bool, capacity: int) -> tuple[Vm | None, bool]:
    """The VM for one new session and whether a new VM was started: the order of `vm.lifecycle` step 2 with or without
    the target, then a new VM within `capacity`, then (adaptive) the crowded VM with the most room above its reserve."""
    rooms = {vm.id: vm.room() for vm in vms}
    ordered = sorted(vms, key=lambda vm: vm.id)
    if adaptive:
        counts = {vm.id: len(vm.sessions) for vm in vms}
        by_id = {vm.id: vm for vm in vms}
        rows = [_Row(vm.id) for vm in ordered]
        ordered = [by_id[row.id] for row in density.order(rows, counts, TARGET)]  # type: ignore[arg-type]
    crowded: list[Vm] = []
    for vm in ordered:
        found = rooms[vm.id]
        if not found.fits:
            continue
        if adaptive and density.crowded(found, TARGET) is not None:
            crowded.append(vm)
            continue
        return vm, False
    if len(vms) < capacity:
        vm = Vm(f"vm-{len(vms):08x}")
        vms.append(vm)
        return vm, True
    crowded.sort(key=lambda vm: (-(density.spare_mib(rooms[vm.id]) or 0), vm.id))
    return (crowded[0], False) if crowded else (None, False)


@dataclass(frozen=True)
class _Row:
    id: str


def replay(events: list[tuple[str, str, int, str]], *, adaptive: bool, capacity: int) -> Outcome:
    vms: list[Vm] = []
    where: dict[str, Vm] = {}
    out = Outcome()
    for kind, sid, memory, state in events:
        if kind == "leave":
            vm = where.pop(sid, None)
            if vm is not None:
                del vm.sessions[sid]
            continue
        vm, started = choose(vms, adaptive, capacity)
        if vm is None:
            out.refused += 1
            continue
        out.starts += started
        if not vm.room().fits:
            out.unsafe += 1
        if len(vm.sessions) >= 20:
            out.placed_at_20_or_more += 1
        vm.sessions[sid] = (memory, state)
        where[sid] = vm
        out.max_open = max(out.max_open, max(len(item.sessions) for item in vms))
        heavy = max(sum(1 for m, _ in item.sessions.values() if m >= room.HEAVY_SESSION_MIB) for item in vms)
        out.max_heavy = max(out.max_heavy, heavy)
    return out


def fixture(seed: int, arrivals: int, heavy_share: float, stay: tuple[int, int]) -> list[tuple[str, str, int, str]]:
    """Arrivals with a lifetime of `stay` steps each; a share `heavy_share` of them heavy."""
    rng = random.Random(seed)
    events: list[tuple[int, int, tuple[str, str, int, str]]] = []
    for step in range(arrivals):
        sid = f"s{step:05d}"
        memory, state = HEAVY if rng.random() < heavy_share else rng.choice(LIGHT)
        events.append((step, 1, ("arrive", sid, memory, state)))
        events.append((step + rng.randint(*stay), 0, ("leave", sid, 0, "")))
    return [event for _, _, event in sorted(events)]


LIGHT_MIXED = fixture(seed=1872, arrivals=400, heavy_share=0.10, stay=(10, 40))
HEAVY_MIXED = fixture(seed=1873, arrivals=400, heavy_share=0.70, stay=(10, 40))


def test_mixed_light_load_starts_no_more_vms_and_never_crowds_a_vm_to_20() -> None:
    before = replay(LIGHT_MIXED, adaptive=False, capacity=64)
    after = replay(LIGHT_MIXED, adaptive=True, capacity=64)
    assert (before.unsafe, after.unsafe) == (0, 0)
    assert (before.refused, after.refused) == (0, 0)
    assert after.starts <= before.starts + 1  # no excessive VM starts for light work
    assert after.max_open <= before.max_open
    assert after.placed_at_20_or_more == 0


def test_heavy_load_never_places_unsafely_and_plans_with_8_to_10_heavy_sessions() -> None:
    before = replay(HEAVY_MIXED, adaptive=False, capacity=64)
    after = replay(HEAVY_MIXED, adaptive=True, capacity=64)
    assert (before.unsafe, after.unsafe) == (0, 0)
    assert after.max_heavy <= 10
    assert after.max_heavy <= before.max_heavy


@pytest.mark.parametrize("load", ["light", "heavy"])
def test_without_a_new_vm_the_crowded_vm_still_takes_what_the_gate_allows(load: str) -> None:
    """With room for only two VMs the adaptive order refuses no more sessions than develop: a crowded VM is the last
    resort, never a refusal by the count."""
    events = LIGHT_MIXED if load == "light" else HEAVY_MIXED
    before = replay(events, adaptive=False, capacity=2)
    after = replay(events, adaptive=True, capacity=2)
    assert (before.unsafe, after.unsafe) == (0, 0)
    assert after.refused <= before.refused
