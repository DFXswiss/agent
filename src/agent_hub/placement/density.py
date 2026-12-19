"""The hub's soft target of open sessions per session VM of one package (ADR-1872, 05-runner.md section 3.3.3).

The hub decides it and names it in the device state (`session_vm_open_targets`, `agent_hub.sessions.device_state`);
the runner orders the running VMs of the package by it and holds back a crowded one (`agent_runner.vm.density`). It is
a constant of the hub, the same for every device and workgroup - no setting of a device, no database statement.

Only the package of a session VM of 4 cores and 8 GiB (`OPEN_TARGETS`) has one: 12 open sessions, from 21 days of
8474 sessions on 146 such VMs (2026-11-29 to 2026-12-19; ADR-1872). Every other package keeps the order by VM ID.
The target is no limit: the runner's room check decides first, and the hub's own fit of a device
(`agent_hub.scheduler.core.Candidate.fit`) counts no open sessions against it - the room of a running VM stays
unbounded there, so no device is passed over and no VM started for the count alone.
"""

from __future__ import annotations

from typing import Any

from agent_hub import vm_size

FIELD = "session_vm_open_targets"
OPEN_TARGETS: dict[tuple[int, int], int] = {(4, 8192): 12}
"""Open sessions per session VM by its package (cores, MiB of RAM): only a package measured has a target."""


def targets(vm_class: str | None) -> list[dict[str, Any]]:
    """The targets for a device of the class `vm_class` (`FIELD`): each package of `OPEN_TARGETS` whose row the
    class's table holds with exactly that RAM; none for a device without a class (it gets no new VM)."""
    found: list[dict[str, Any]] = []
    entry = None if vm_class is None else vm_size.CLASSES.get(vm_class)
    if entry is None:
        return found
    for (cpus, memory_mib), open_ in sorted(OPEN_TARGETS.items()):
        size = entry.size(cpus)
        if size is not None and size.memory_mib == memory_mib:
            found.append({"cpus": cpus, "memory_mib": memory_mib, "open": open_})
    return found
