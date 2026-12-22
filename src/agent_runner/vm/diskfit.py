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
  its nominal size; what it already wrote on its own is out of the free space and counts no second time (review 1 of
  #1855: growth exactly once). APFS shares the blocks of a clone with its base until the clone writes them, and the
  allocated blocks of a file do not tell which of them are its own; but every shared block is a block of the base, so
  `allocated - base allocated` are its own at least (`Disk.shared_bytes`, the base's allocated bytes). While that bound
  is not known - the base is gone, or the disk lies in a home the runner may not read - the whole nominal size counts
  as growth: never a promise of blocks a disk may still claim.

Bytes are exact; the reported MiB round free space down and growth up, so no rounding promises a byte that is not
there. The hub computes the binding room per volume from these figures and its own reservations and headroom
(`agent_hub.capacity.disk`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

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
    shared_bytes: int | None = None
    """At most this many of `allocated_bytes` are shared with another file: the allocated bytes of the base it was
    cloned from (0: a disk of its own); None: not known, nothing is deducted."""

    @property
    def own_bytes(self) -> int:
        """The bytes it provably wrote on its own (`allocated - shared`, never below 0; 0 while either is unknown):
        they are out of the measured free space already."""
        if self.allocated_bytes is None or self.shared_bytes is None:
            return 0
        return max(self.allocated_bytes - self.shared_bytes, 0)

    @property
    def growth_bytes(self) -> int:
        """What it may still take on its volume (module docstring): its nominal size less its own written bytes."""
        return max(self.nominal_bytes - self.own_bytes, 0)


def session_disks(
    rows: Iterable[Mapping[str, Any]], goldens: Mapping[str, str], allocated: Callable[[str], int | None], gib: int
) -> list[Disk]:
    """The disks of the session VM rows (`vm.records.disks`: `lima_name`, `state`, `gib`, `golden_version`) that are
    not stopped - a stopped one cannot grow, and its restart books its disk as in flight. Each lies in the container
    beside its golden (`goldens`: version to Lima name, the same Lima home), measured by `allocated` (Lima name to
    allocated bytes of its instance directory, None when unreadable); the golden's own allocated bytes bound what the
    clone shares (`Disk.shared_bytes`), each golden measured once. `gib` is the bytes of one GiB."""
    bases: dict[str, int | None] = {}

    def base(version: str) -> int | None:
        if version not in bases:
            name = goldens.get(version)
            bases[version] = None if name is None else allocated(name)
        return bases[version]

    return [
        Disk(
            int(row["gib"]) * gib,
            allocated(str(row["lima_name"])),
            work_volume=False,
            shared_bytes=base(str(row.get("golden_version") or "")),
        )
        for row in rows
        if row["state"] != "stopped"
    ]


@dataclass(frozen=True)
class Figures:
    """The disk figures of one heartbeat (MiB; free rounded down, growth rounded up)."""

    container_free_mib: int
    container_growth_mib: int
    work_free_mib: int | None
    work_growth_mib: int
    container_size_mib: int | None = None
    """The size of the container (rounded down; contracts/changes/FREE-FIGURE.md), None when not read: the whole the
    hub relates the disk share of the device's free figure to (ADR-2020 D-2020-15)."""

    def heartbeat(self) -> dict[str, int]:
        """The heartbeat's capacity keys (contracts/changes/DISK-MEASURED.md, FREE-FIGURE.md); the container's size
        while it was read, the work volume's only while it has a limit of its own."""
        found = {
            "disk_container_free_mib": self.container_free_mib,
            "disk_container_growth_mib": self.container_growth_mib,
        }
        if self.container_size_mib is not None:
            found["disk_container_size_mib"] = self.container_size_mib
        if self.work_free_mib is not None:
            found |= {"disk_work_free_mib": self.work_free_mib, "disk_work_growth_mib": self.work_growth_mib}
        return found


def _down(value: int) -> int:
    return max(value, 0) // MIB


def _up(value: int) -> int:
    return -(-max(value, 0) // MIB)


def figures(
    container_free: int | None, work_free: int | None, disks: Iterable[Disk], container_size: int | None = None
) -> Figures | None:
    """The figures of the module docstring from measured bytes; None when the container's free space is not known (the
    device then reports none of these figures, like a runner before them). `container_size`: the container's total
    bytes from the same read as its free space (statfs of the volume), None when not read."""
    if container_free is None:
        return None
    every = list(disks)
    on_work = [disk for disk in every if disk.work_volume]
    return Figures(
        container_free_mib=_down(container_free),
        container_growth_mib=_up(sum(disk.growth_bytes for disk in every)),
        work_free_mib=None if work_free is None else _down(work_free),
        work_growth_mib=_up(sum(disk.growth_bytes for disk in on_work)),
        container_size_mib=None if container_size is None else _down(container_size),
    )
