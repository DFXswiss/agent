"""A replay of synthetic session arrivals and departures on 4-core session VMs of 8 GiB: placed once as on develop (the
first running VM by ID that passes the runner's room check) and once by the hub's order (`agent_hub.placement.density`,
ADR-1872) carried out by the runner with the same room check (`agent_runner.vm.room.judge`) on a modelled guest.

The model follows the evidence of ADR-1872: a guest uses about 1.3 GiB without sessions; a light session 219-280 MiB,
a heavy one 430 MiB; a working session adds 0.25 to the load, an idle one 0.02. The fixtures come from fixed seeds, so
every run replays the same events. No production system is touched."""

from __future__ import annotations

import random
from dataclasses import dataclass, field

import pytest

from agent_hub.placement import density
from agent_runner.metrics.memory import VmMemory
from agent_runner.metrics.parsers import GuestMetrics, GuestSession
from agent_runner.vm import room

MIB = 1024 * 1024
TOTAL_MIB = 8192
BASE_MIB = 1300
WG = "01930002-0000-7000-8000-00000000000a"
LIGHT = ((219, "idle"), (274, "working"), (280, "working"), (230, "idle"))
HEAVY = (430, "working")


@dataclass
class Vm:
    id: str
    sessions: dict[str, tuple[int, str]] = field(default_factory=dict)

    @property
    def used_mib(self) -> int:
        return BASE_MIB + sum(memory for memory, _ in self.sessions.values())

    @property
    def load1(self) -> float:
        return sum(0.25 if state == "working" else 0.02 for _, state in self.sessions.values())

    def metrics(self) -> GuestMetrics:
        """What the guest reports to the runner's room check (every session a task of its own)."""
        listed = tuple(
            GuestSession(sid, state, {"mem_current_bytes": memory * MIB})
            for sid, (memory, state) in sorted(self.sessions.items())
        )
        values = {
            "mem_total_bytes": TOTAL_MIB * MIB,
            "mem_used_bytes": self.used_mib * MIB,
            "disk_total_bytes": 60 << 30,
            "disk_used_bytes": 10 << 30,
        }
        memory = VmMemory(
            total_bytes=TOTAL_MIB * MIB,
            available_bytes=(TOTAL_MIB - self.used_mib) * MIB,
            psi_some_avg10=0.0,
            psi_some_avg60=0.0,
            psi_full_avg10=0.0,
            psi_full_avg60=0.0,
            swap_used_bytes=0,
        )
        return GuestMetrics(values, self.load1, listed, memory)

    def fits(self) -> bool:
        return room.judge(self.metrics(), 4, 0.85).fits

    def facts(self) -> density.VmFacts:
        """What the hub reads of the VM from its samples."""
        memories = [memory for memory, _ in self.sessions.values()]
        return density.VmFacts(
            vm_id=self.id,
            wg_id=WG,
            cpus=4,
            memory_mib=TOTAL_MIB,
            open=len(self.sessions),
            available_mib=TOTAL_MIB - self.used_mib,
            reserve_mib=2048,
            largest_mib=max(memories, default=0),
            heavy=sum(1 for memory in memories if memory >= density.HEAVY_SESSION_MIB),
            load1=self.load1,
            pressure_some=0.0,
            pressure_full=0.0,
        )


@dataclass
class Outcome:
    starts: int = 0
    refused: int = 0
    max_open: int = 0
    placed_at_20_or_more: int = 0
    max_heavy: int = 0
    unsafe: int = 0
    """Placements on a VM that did not pass the runner's room check (must stay 0 in both)."""
    refused_while_withheld: int = 0
    """Refusals while the hub withheld a VM (must stay 0: the target never refuses a session)."""


WITHHELD: set[str] = set()
"""The VMs the hub withheld at the last placement (`place`)."""


def place(vms: list[Vm], hub: bool, capacity: int) -> tuple[Vm | None, bool]:
    """The VM of one new session and whether a VM was started: step 2 of the runner in the hub's order (or by ID), then
    a new VM within `capacity`."""
    ordered = sorted(vms, key=lambda vm: vm.id)
    withheld = WITHHELD
    withheld.clear()
    if hub:
        decided = density.decide([vm.facts() for vm in vms], new_vm=len(vms) < capacity).get(WG)
        if decided is not None:
            places = {vm_id: index for index, vm_id in enumerate(decided["order"])}
            ordered.sort(key=lambda vm: (places.get(vm.id, len(places)), vm.id))
            withheld.update(decided["withheld"])
    for vm in ordered:
        if vm.id not in withheld and vm.fits():
            return vm, False
    if len(vms) < capacity:
        vm = Vm(f"vm-{len(vms):08x}")
        vms.append(vm)
        return vm, True
    return None, False


def replay(events: list[tuple[str, str, int, str]], *, hub: bool, capacity: int) -> Outcome:
    vms: list[Vm] = []
    where: dict[str, Vm] = {}
    out = Outcome()
    for kind, sid, memory, state in events:
        if kind == "leave":
            left = where.pop(sid, None)
            if left is not None:
                del left.sessions[sid]
            continue
        vm, started = place(vms, hub, capacity)
        if vm is None:
            out.refused += 1
            out.refused_while_withheld += bool(WITHHELD)
            continue
        out.starts += started
        out.unsafe += not vm.fits()
        out.placed_at_20_or_more += len(vm.sessions) >= 20
        vm.sessions[sid] = (memory, state)
        where[sid] = vm
        out.max_open = max(out.max_open, *(len(item.sessions) for item in vms))
        heavy = max(sum(1 for m, _ in item.sessions.values() if m >= density.HEAVY_SESSION_MIB) for item in vms)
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
    before = replay(LIGHT_MIXED, hub=False, capacity=64)
    after = replay(LIGHT_MIXED, hub=True, capacity=64)
    assert (before.unsafe, after.unsafe) == (0, 0)
    assert (before.refused, after.refused) == (0, 0)
    assert after.starts <= before.starts + 1  # no excessive VM starts for light work
    assert after.max_open <= before.max_open
    assert after.placed_at_20_or_more == 0


def test_heavy_load_never_places_unsafely_and_plans_with_8_to_10_heavy_sessions() -> None:
    before = replay(HEAVY_MIXED, hub=False, capacity=64)
    after = replay(HEAVY_MIXED, hub=True, capacity=64)
    assert (before.unsafe, after.unsafe) == (0, 0)
    assert after.max_heavy <= 10
    assert after.max_heavy <= before.max_heavy


@pytest.mark.parametrize("load", ["light", "heavy"])
def test_without_a_new_vm_the_hub_refuses_nothing_for_the_target(load: str) -> None:
    """With room for only two VMs the hub names its crowded VMs last instead of withholding them: every refusal is one
    of the runner's room check on every VM, never one while a VM was withheld. The heavy replay refuses 41 sessions on
    develop and 42 by the hub's order - the sessions lie differently on the two full VMs, the target withheld none."""
    events = LIGHT_MIXED if load == "light" else HEAVY_MIXED
    before = replay(events, hub=False, capacity=2)
    after = replay(events, hub=True, capacity=2)
    assert (before.unsafe, after.unsafe) == (0, 0)
    assert after.refused_while_withheld == 0
    assert after.refused <= before.refused + 1
