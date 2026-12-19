"""The hub's soft target of open sessions per session VM of one package, applied to the order of running VMs
(ADR-1872, 05-runner.md section 3.3.3).

The hub decides the target and sends it in the device state (`session_vm_open_targets`: `[{cpus, memory_mib, open}]`,
today `{4, 8192, 12}`, `agent_hub.placement.density`); the runner has no default and no setting of its own (rule
E-78 point 3). Without the field - an older hub - and for a VM of any other package the order of step 2 stays as
before: the first running VM by ID with room (`vm.lifecycle`).

The target never refuses a session and never decides alone. Every gate of `vm.room` stays as it is and decides first:
the reserve after one more largest task, pressure, swap, load, disk, pending starts and held resumes, an unmeasured
guest. Among the running VMs of the package that pass them, the target only orders and holds back:

1. **Order** (`order`): one statement of the runner store counts the open sessions of each VM of the workgroup
   (`records.open_counts`: every main session and subagent that has neither ended nor been suspended, each counted on
   its own). VMs below the target come first, the fullest of them first, so a VM is filled toward the target before
   another one is opened; then VMs at or above the target, the least full first. Ties go by VM ID. The VMs are
   measured in that order, as before one after the other, and the first one that passes is taken - the number of
   guests measured is never larger than with the order by ID.
2. **Crowded** (`crowded`): a VM that passes the gates of `vm.room` is still held back when its measured state says it
   is crowded - by measurement, never by the count alone:
   - `dense`: it has the target or more open sessions (measured: `Room.open`, the open sessions its guest reports, the
     sessions placed there it does not report yet and the resumes held there - each once) and less than
     `CROWD_STEP_MIB` per session from the target on left above the reserve after one more largest task. At 20 open
     that asks 576 MiB more than the reserve; the VM of 2026-12-19 with 20 open and about 2.6 GiB available had about
     300 MiB.
   - `heavy`: `HEAVY_PLAN` or more of its open sessions use `room.HEAVY_SESSION_MIB` or more each (`Room.heavy`), and less than one more
     largest task is left above the reserve after one more largest task: a VM full of heavy work keeps room for one of
     them to grow, whatever its CPU says.
   - `load`: it has the target or more open sessions and its load per vCPU after one more largest task's share would
     exceed `SOFT_LOAD`.
   A crowded VM is passed over as `crowded` and kept as a last resort: the order of `vm.lifecycle` goes on with the
   other running VMs, a stopped VM and a new VM - without stopping an idle VM of another workgroup for it (no
   eviction for a soft reason) -, and only when none can be had does the crowded VM with the most room left above its
   reserve take the session, measured again (`vm.placement ... density=crowded_fallback`).

So a VM of the 4-core package takes sessions toward 12 while it has room, more (15 to 18 when they are light) while
its measured memory allows, and fewer when they are heavy; none of these numbers is a limit.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from agent_runner.vm.records import VmRow
from agent_runner.vm.room import Room

FIELD = "session_vm_open_targets"
"""The field of the device state that names the targets (`contracts/api/device-state.response.json`)."""
CROWD_STEP_MIB = 64
"""Room above the reserve a VM at or above the target keeps per open session from the target on, after one more
largest task (`dense`). Measured on 4-core VMs of 8 GiB (2026-11-29 to 2026-12-19): 13-14 open had 3.36 GiB available
in the median, 15-16 had 3.05 GiB, 17-22 had 2.60 GiB, with a largest task of 300-450 MiB: 16 open keep 675 MiB above
the reserve (320 asked), 17-22 open about 200 MiB (384-704 asked)."""
HEAVY_PLAN = 8
"""From this many heavy sessions on a VM keeps room for one of them to grow (`heavy`): plan with 8 to 10 heavy
sessions on a 4-core VM."""
SOFT_LOAD = 0.70
"""Load per vCPU after one more task above which a VM at or above the target is held back (`load`); the gate of
`vm.room` stays at `VM_LOAD_MAX_PERCENT`."""


@dataclass(frozen=True)
class Target:
    """The hub's soft target of open sessions for a session VM of `cpus` cores and `memory_mib` MiB."""

    cpus: int
    memory_mib: int
    open: int


def targets(desired: Mapping[str, Any] | None) -> tuple[Target, ...]:
    """The targets of the device state (`FIELD`); none without it (an older hub). A malformed entry is left out: the
    target only orders, so a missing one keeps the order by ID."""
    listed = None if desired is None else desired.get(FIELD)
    if not isinstance(listed, list):
        return ()
    found: list[Target] = []
    for item in listed:
        if not isinstance(item, Mapping):
            continue
        values = (item.get("cpus"), item.get("memory_mib"), item.get("open"))
        if all(isinstance(value, int) and not isinstance(value, bool) and value > 0 for value in values):
            found.append(Target(*values))  # type: ignore[arg-type]
    return tuple(found)


def target_of(found: Sequence[Target], cpus: int, memory_mib: int) -> int | None:
    """The target for a VM of `cpus` cores and `memory_mib` MiB; None for any other package."""
    for target in found:
        if (target.cpus, target.memory_mib) == (cpus, memory_mib):
            return target.open
    return None


def order(rows: Sequence[VmRow], counts: Mapping[str, int], target: int) -> list[VmRow]:
    """The running VMs in the order they are measured (module docstring, point 1): below the target the fullest
    first, then at or above it the least full first, ties by VM ID."""

    def key(row: VmRow) -> tuple[int, int, str]:
        open_ = counts.get(row.id, 0)
        return (0, -open_, row.id) if open_ < target else (1, open_, row.id)

    return sorted(rows, key=key)


def spare_mib(room: Room) -> int | None:
    """What stays available above the reserve after one more largest task; None when not measured."""
    if room.available_mib is None or room.need_mib is None or room.reserve_mib is None:
        return None
    return room.available_mib - room.need_mib - room.reserve_mib


def crowded(room: Room, target: int) -> str | None:
    """Why a VM that passes the gates of `vm.room` is held back (`dense`, `heavy`, `load`; module docstring, point 2),
    None when it is not; None as well for a VM without room (the gates decided already)."""
    spare = spare_mib(room)
    if not room.fits or spare is None:
        return None
    need = room.need_mib or 0
    if room.heavy >= HEAVY_PLAN and spare < need:
        return "heavy"
    if room.open >= target:
        if spare < (room.open + 1 - target) * CROWD_STEP_MIB:
            return "dense"
        if room.after is not None and room.after > SOFT_LOAD:
            return "load"
    return None
