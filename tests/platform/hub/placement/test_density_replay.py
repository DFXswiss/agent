"""A replay of synthetic session arrivals and departures on 4-core session VMs of 8 GiB: placed once as on develop (the
first running VM by ID that passes the runner's room check) and once by the hub's order (`agent_hub.placement.density`,
ADR-1872) taken as the runner takes it - the VMs of `order`, then a new VM, then the `withheld` ones -, both with the
runner's own room check (`agent_runner.vm.room.judge`) on a modelled guest.

What it shows is the effect of the hub's decision on the number of VM starts and on how full and how heavy the VMs
get. It does not show the runner's safety: it re-implements only the order of the runner's step 2 to 4 and places only
on a VM whose room check passes, so it cannot place unsafely or refuse a session a VM has room for by construction.
The runner's own path - the room check of every VM, a start that cannot proceed, a failed clone, a VM of an older
golden, the eviction - is tested with the real `VmManager` (`tests/platform/runner/vm/test_density_placement.py`).

The model follows the evidence of ADR-1872: a guest uses about 1.3 GiB without sessions; a light session 219-280 MiB,
a heavy one 430 MiB; a working session adds 0.25 to the load, an idle one 0.02. The hub reads each VM as its samples
show it, with the reserve a real sample names (`mem_reserve_bytes`: the monitoring light's 10 %, 793 MiB), which never
lowers the placement's floor. The fixtures come from fixed seeds (the first two the original ones), so every run
replays the same events. This is a synthetic replay: it shows the policy, it measures no live fleet."""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import dataclass, field

import pytest

from agent_hub.placement import density
from agent_runner.metrics.memory import VmMemory
from agent_runner.metrics.parsers import GuestMetrics, GuestSession
from agent_runner.vm import room

MIB = 1024 * 1024
TOTAL_MIB = 8192
BASE_MIB = 1300
SAMPLE_RESERVE_MIB = 793
"""The `mem_reserve_bytes` of a real sample of a 4-core guest (10 % of 7923 MiB)."""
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
            reserve_mib=SAMPLE_RESERVE_MIB,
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
    max_heavy: int = 0
    starts_with_room: Counter[str] = field(default_factory=Counter)
    """VM starts while a withheld VM still passed the room check, by the hub's reason for withholding it."""


def place(vms: list[Vm], hub: bool, capacity: int, out: Outcome) -> tuple[Vm | None, bool]:
    """The VM of one new session and whether a VM was started (module docstring)."""
    ordered = sorted(vms, key=lambda vm: vm.id)
    withheld: list[str] = []
    if hub:
        decided = density.decide([vm.facts() for vm in vms], new_vm=len(vms) < capacity).get(WG)
        if decided is not None:
            places = {vm_id: index for index, vm_id in enumerate(decided["order"])}
            ordered.sort(key=lambda vm: (places.get(vm.id, len(places)), vm.id))
            withheld = decided["withheld"]
    by_id = {vm.id: vm for vm in vms}
    for vm in ordered:
        if vm.id not in withheld and vm.fits():
            return vm, False
    if len(vms) < capacity:
        for vm_id in withheld:
            if by_id[vm_id].fits():
                out.starts_with_room[str(density.crowded(by_id[vm_id].facts()))] += 1
                break
        vm = Vm(f"vm-{len(vms):08x}")
        vms.append(vm)
        return vm, True
    for vm_id in withheld:
        if by_id[vm_id].fits():
            return by_id[vm_id], False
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
        vm, started = place(vms, hub, capacity, out)
        if vm is None:
            out.refused += 1
            continue
        out.starts += started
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


LIGHT_SEEDS = (1872, 2001, 2002, 2003, 2004, 2005, 2006, 2007)
"""The original seed of the mixed light replay first, then seven more."""
HEAVY_SEEDS = (1873, 3001, 3002, 3003, 3004, 3005, 3006, 3007)


def light(seed: int) -> list[tuple[str, str, int, str]]:
    return fixture(seed=seed, arrivals=400, heavy_share=0.10, stay=(10, 40))


def heavy(seed: int) -> list[tuple[str, str, int, str]]:
    return fixture(seed=seed, arrivals=400, heavy_share=0.70, stay=(10, 40))


@pytest.mark.parametrize("seed", LIGHT_SEEDS)
def test_mixed_light_load_starts_no_more_vms_than_develop(seed: int) -> None:
    """Light work: a VM crowded only by the target is named last, so a running VM with room is used before a cold
    start - no VM starts while a withheld VM still has room, and never more starts than develop."""
    before = replay(light(seed), hub=False, capacity=64)
    after = replay(light(seed), hub=True, capacity=64)
    assert (before.refused, after.refused) == (0, 0)
    assert after.starts <= before.starts, (before, after)
    assert sum(after.starts_with_room.values()) == 0, after
    assert after.max_open <= before.max_open


@pytest.mark.parametrize("seed", HEAVY_SEEDS)
def test_heavy_load_may_start_earlier_only_for_real_pressure(seed: int) -> None:
    """Heavy work: a VM full of heavy sessions is withheld, so a VM may start earlier - only for `heavy`, `full` or
    pressure, never for the count alone - and no VM holds more than 10 heavy sessions while a VM can start."""
    before = replay(heavy(seed), hub=False, capacity=64)
    after = replay(heavy(seed), hub=True, capacity=64)
    assert after.refused == 0
    assert set(after.starts_with_room) <= {"heavy", "full", "pressure", "unmeasured"}, after
    assert after.max_heavy <= 10
    assert after.max_heavy <= before.max_heavy


def aggregate() -> dict[str, dict[str, int]]:
    """The figures of every seed together (printed by `test_the_aggregate_figures`, reported in the pull request)."""
    found: dict[str, dict[str, int]] = {}
    for name, seeds, make in (("light", LIGHT_SEEDS, light), ("heavy", HEAVY_SEEDS, heavy)):
        for capacity in (64, 2):
            for mode in (False, True):
                outcomes = [replay(make(seed), hub=mode, capacity=capacity) for seed in seeds]
                found[f"{name} capacity={capacity} {'hub' if mode else 'develop'}"] = {
                    "starts": sum(item.starts for item in outcomes),
                    "refused": sum(item.refused for item in outcomes),
                    "max_open": max(item.max_open for item in outcomes),
                    "max_heavy": max(item.max_heavy for item in outcomes),
                    "starts_with_room": sum(sum(item.starts_with_room.values()) for item in outcomes),
                }
    return found


def test_the_aggregate_figures() -> None:
    """Every seed together; with room for only two VMs the hub's order refuses no more sessions than develop."""
    found = aggregate()
    for name, figures in found.items():
        print(name, figures)
    for workload in ("light", "heavy"):
        hub = found[f"{workload} capacity=2 hub"]
        develop = found[f"{workload} capacity=2 develop"]
        assert hub["refused"] <= develop["refused"], (workload, hub, develop)
        assert found[f"{workload} capacity=64 hub"]["starts"] <= found[f"{workload} capacity=64 develop"]["starts"]
