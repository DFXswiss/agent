"""Free disk inside a workgroup VM and its alarm (ADR-539, 08-monitoring.md section 1.1, 05-runner.md section 3.3.1).

On 2026-12-03 the root file system of two workgroup VMs was full (0 bytes free): the ended sessions' workspaces were
kept for seven days, the placement measured RAM and load but not the disk, and 116 session starts and resumes failed
`sandbox_failed` within hours. The host value of a VM (`agent_runner_vm_disk_used_bytes`, the allocated blocks of its
disk file) says nothing about it: deleting files inside the VM does not shrink the file.

The guest reports its root file system in every `GET /v1/metrics` (`disk_used_bytes`, `disk_total_bytes`, the
used blocks against the size). Free is the difference. The minimum is `VM_DISK_FREE_MIN_MIB`, the same value the
placement keeps free (`vm.room.judge`: a VM below it takes no session, passed over as `disk`). `Watch.judge` logs
`runner.alert vm_disk_low ...` when a VM falls below the minimum and `runner.metrics vm_disk_ok ...` when it is above
again - normally because the guest removed ended sessions whose final state the host holds
(`agent_guest.sessions`, by disk pressure first); the gauge `agent_runner_vm_disk_low` feeds the alert rule
`agent-runner-vm-disk-low`, which fires when that did not happen within 5 minutes.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

MIB = 1024 * 1024


@dataclass(frozen=True)
class Judged:
    """The free disk of one VM against the minimum."""

    free_bytes: int
    total_bytes: int
    min_bytes: int

    @property
    def low(self) -> bool:
        return self.free_bytes < self.min_bytes


def judge(vm: Mapping[str, int], min_mib: int) -> Judged:
    """The free disk of the guest's answer `vm` (its `vm` object) against `min_mib`."""
    total = vm["disk_total_bytes"]
    return Judged(max(total - vm["disk_used_bytes"], 0), total, min_mib * MIB)


class Watch:
    """Judges every VM of a round and logs a change once: `runner.alert vm_disk_low ...` when the VM falls below the
    minimum, `runner.metrics vm_disk_ok ...` when it is above it again."""

    def __init__(self, line: Callable[[str], None]) -> None:
        self.line = line
        self.low: set[str] = set()

    def judge(self, vm_id: str, wg_id: str | None, vm: Mapping[str, int] | None, min_mib: int) -> Judged | None:
        """The free disk of the guest's answer `vm` against `min_mib` (`VM_DISK_FREE_MIN_MIB`); None without one."""
        if vm is None:
            return None
        found = judge(vm, min_mib)
        if found.low and vm_id not in self.low:
            self.line(
                f"alert vm_disk_low vm_id={vm_id} wg_id={wg_id or 'none'} disk_free_mib={found.free_bytes // MIB}"
                f" disk_total_mib={found.total_bytes // MIB} min_mib={min_mib}"
            )
            self.low.add(vm_id)
        elif not found.low and vm_id in self.low:
            self.line(f"metrics vm_disk_ok vm_id={vm_id} disk_free_mib={found.free_bytes // MIB}")
            self.low.discard(vm_id)
        return found

    def forget(self, live: set[str]) -> None:
        """Drop the VMs that are gone."""
        self.low &= live
