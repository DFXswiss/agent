"""The disk of a device as measured, for the hub to judge every VM start by (owner order of 2026-12-19, #1855; rule
E-76: the device measures and reports, the hub alone decides).

Production 2026-12-19: the six M6 devices (APFS container 228.225 GiB) had only 110.2 to 133.4 GiB really free, while
the former model (volume size less 40 GiB less the nominal disks) promised 188 GiB. A promise must come from what is
there.

The device reports measurements only, per volume, never a room or a reserve of its own:

- the free bytes of the APFS container of the VM storage (`container_free`): measured free space, so everything the host
  already holds - macOS, images, the runner's store, every VM's written blocks - is already out of it; nothing of that
  is subtracted again;
- the free bytes of the work volume (`work_free`) while it is a volume of its own with a limit of its own (a legacy
  APFS quota until the volume is migrated): None once the work VMs' disks lie on the container without a limit;
- of every VM disk that is not deleted, what it may still take (`Disk.growth`), summed per volume: once for the
  container (every disk lies in it) and once more for the work volume (the disks that lie on it). A disk takes at most
  its nominal size; what it already wrote is out of the free space, but only blocks it holds on its own. APFS shares the
  blocks of a clone with its base until the clone writes them, and the allocated blocks of a file do not tell which of
  them are its own - so while that is not known (`private_known` false) the whole nominal size counts as growth: never
  a promise of blocks a disk may still claim.

Bytes are exact; the reported MiB round free space down and growth up, so no rounding promises a byte that is not
there. The hub computes the binding room per volume from these figures and its own reservations and headroom
(`agent_hub.capacity.disk`).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

MIB = 1024 * 1024


@dataclass(frozen=True)
class Disk:
    """One VM disk that is not deleted (module docstring)."""

    nominal_bytes: int
    """The size it may grow to (its virtual size)."""
    allocated_bytes: int | None
    """The blocks allocated to it now; None: not measured."""
    work_volume: bool
    """It lies on the work volume (a work, test, CI or browser VM or a pool entry of the work VMs); false: in the
    container outside it (a session VM)."""
    private_known: bool = False
    """`allocated_bytes` are blocks of this disk alone (no shared clone blocks): only then are they deducted."""

    @property
    def growth_bytes(self) -> int:
        """What it may still take on its volume (module docstring)."""
        own = self.allocated_bytes if self.private_known and self.allocated_bytes is not None else 0
        return max(self.nominal_bytes - own, 0)


@dataclass(frozen=True)
class Figures:
    """The disk figures of one heartbeat (MiB; free rounded down, growth rounded up)."""

    container_free_mib: int
    container_growth_mib: int
    work_free_mib: int | None
    work_growth_mib: int

    def heartbeat(self) -> dict[str, int]:
        """The heartbeat's capacity keys (contracts/changes/DISK-MEASURED.md); the work volume's only while it has
        a limit of its own."""
        found = {
            "disk_container_free_mib": self.container_free_mib,
            "disk_container_growth_mib": self.container_growth_mib,
        }
        if self.work_free_mib is not None:
            found |= {"disk_work_free_mib": self.work_free_mib, "disk_work_growth_mib": self.work_growth_mib}
        return found


def _down(value: int) -> int:
    return max(value, 0) // MIB


def _up(value: int) -> int:
    return -(-max(value, 0) // MIB)


def figures(container_free: int | None, work_free: int | None, disks: Iterable[Disk]) -> Figures | None:
    """The figures of the module docstring from measured bytes; None when the container's free space is not known (the
    device then reports none of these figures, like a runner before them)."""
    if container_free is None:
        return None
    every = list(disks)
    on_work = [disk for disk in every if disk.work_volume]
    return Figures(
        container_free_mib=_down(container_free),
        container_growth_mib=_up(sum(disk.growth_bytes for disk in every)),
        work_free_mib=None if work_free is None else _down(work_free),
        work_growth_mib=_up(sum(disk.growth_bytes for disk in on_work)),
    )
