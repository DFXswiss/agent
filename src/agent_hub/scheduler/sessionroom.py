"""Whether a session VM has room for one more session (ADR-3028, 05-runner.md section 3.3.1).

The one formula of the hub and the runner: `takes` judges the figures the hub keeps of a VM as the runner's check before
the placement judges what it measures (`agent_runner.vm.room.judge`), with the same constants;
`tests/platform/hub/scheduler/test_sessionroom.py` compares both over a grid of figures. One more task as large as the
largest task on the VM still leaves the reserve, its load stays below the bound, and the VM reports no memory pressure.
A session placed there that no sample holds yet keeps room of its own. No number of sessions decides.

Two figures of the runner's check are not in the hub's samples: the swap a VM uses and the free space of its own disk.
The runner judges them when the session arrives; its refusal comes back to the hub (`agent_hub.scheduler.sessionvms`).

This module imports nothing of the hub, so the reservations of a device (`agent_hub.scheduler.diskroom`) and the
placement both use it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache

RESERVE_FRACTION = 0.25
RESERVE_MIB = 2048
"""What stays available in a VM after a placement: the larger of a quarter of its RAM and 2 GiB (the runner's
`RESERVE_FRACTION` and `RESERVE_MIB`)."""
PRESSURE_SOME = 0.1
"""`some avg60` of the VM's memory pressure in percent above which it takes no session (`PRESSURE_SOME_THRESHOLD`)."""
PENDING_MIB = 512
PENDING_LOAD = 0.5
"""The RAM and the load a session keeps at least that no sample holds yet (the runner's constants)."""
OPEN_TARGETS: Mapping[tuple[int, int], int] = {(4, 8192): 12}
"""Open sessions per running session VM by its package (cores, MiB of RAM), the soft target of ADR-1872: only a measured
package has one. It orders the VMs that have room and never says whether one has."""
LOAD_MAX = 0.85
"""The load per vCPU after one more task (the default of the runner's `VM_LOAD_MAX_PERCENT`)."""


@dataclass(frozen=True)
class Figures:
    """What is known of one running VM: its size, what its newest sample says and what is placed there since."""

    cpus: int
    memory_mib: int
    available_mib: int
    load1: float = 0.0
    pressure_some: float = 0.0
    pressure_full: float = 0.0
    tasks: Mapping[str, tuple[int, int]] = field(default_factory=dict)
    """Per task the RAM its sampled sessions use together, in MiB, and their number."""
    pending: int = 0
    """The sessions placed there that the sample does not hold yet, or that still start."""


def reserve_mib(memory_mib: int) -> int:
    """The RAM that stays available in a VM of `memory_mib` after a placement."""
    return max(int(memory_mib * RESERVE_FRACTION), RESERVE_MIB)


def takes(vm: Figures) -> bool:
    """Whether one more session fits on the VM (module docstring)."""
    if vm.pressure_some > PRESSURE_SOME or vm.pressure_full > 0:
        return False
    largest, count = max(vm.tasks.values(), default=(0, 0))
    sampled = sum(number for _used, number in vm.tasks.values())
    share = 0.0 if sampled == 0 else vm.load1 / sampled * count
    available = max(vm.available_mib - vm.pending * max(largest, PENDING_MIB), 0)
    after = (vm.load1 + vm.pending * max(share, PENDING_LOAD) + share) / max(vm.cpus, 1)
    return available - largest >= reserve_mib(vm.memory_mib) and after <= LOAD_MAX


def unsampled(cpus: int, memory_mib: int, pending: int) -> Figures:
    """A VM of that size without a sample - just made, or still being made - with `pending` sessions placed there."""
    return Figures(cpus=cpus, memory_mib=memory_mib, available_mib=memory_mib, pending=pending)


@lru_cache(maxsize=1024)
def burst(cpus: int, memory_mib: int) -> int:
    """How many sessions placed at once a new VM of that size takes before any of them is measured, by `takes`; at least
    one. It bounds no VM: one with a sample is judged by what it really has free. The answer of a size
    never changes, so it is kept: a placement asks for every device."""
    placed = 0
    while takes(unsampled(cpus, memory_mib, placed)):
        placed += 1
    return max(placed, 1)


def vms_for(sessions: int, cpus: int, memory_mib: int) -> int:
    """The new VMs of that size `sessions` placed sessions without a VM wait for."""
    return -(-sessions // burst(cpus, memory_mib))
