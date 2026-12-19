"""The disk figures of a device as measured, for the hub to judge every VM start by (owner order of 2026-12-19, #1855;
rule E-76: the device measures and reports, the hub alone decides).

Production 2026-12-19: the six M6 devices (APFS container 228.225 GiB) had only 110.2 to 133.4 GiB really free, and even
that plus all the disk of their VMs was 165.8 to 174.8 GiB - while the former model (volume less 40 GiB less the nominal
disks) promised 188 GiB, and some of them already held 180 GiB of sparse disks. A promise must come from what is there.

The figures, for every class of device, from three measurements:

- `free_gib`: the free space of the VM storage now (the smaller of the container of the agent account's Lima home and
  of the work volume, which also shows a quota of that volume as its real limit until the volume is migrated);
- every disk of every VM that is not deleted (`Disk`): its nominal size (what it may grow to), what it holds on the
  volume now (`allocated_gib`) and the part of that shared with its clone base (`shared_gib`: an APFS clone shares the
  blocks of its base until it writes them, so those blocks are counted once, with the base);
- the host reserve (`reserve_gib`, the physical safety of the host: macOS, its updates, the runner's own files).

`growth_gib` is what the disks may still take: each disk's nominal size less what it holds privately, counted exactly
once per disk; a disk that was not measured counts with its whole nominal size, so nothing is promised that a disk may
still take. `room_gib` is what a new VM may still be promised now: the free space less the reserve, less that growth,
less the disk of the starts in flight that no row shows yet. `most_gib` is the most one VM could ever get here: the free
space and the private disk of every VM, less the reserve. Nothing here decides: the hub compares a start's disk (15 GiB
per core, or the larger clone base it is cloned from) with these figures.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class Disk:
    """One VM disk that is not deleted (module docstring)."""

    nominal_gib: int
    """The size it may grow to (its virtual size)."""
    allocated_gib: int | None
    """What it holds on the volume now; None: not measured."""
    shared_gib: int = 0
    """Of `allocated_gib`, the blocks it still shares with its clone base (counted with the base)."""

    @property
    def private_gib(self) -> int:
        """What it holds on its own (0 when not measured)."""
        if self.allocated_gib is None:
            return 0
        return max(self.allocated_gib - self.shared_gib, 0)

    @property
    def growth_gib(self) -> int:
        """What it may still take: its nominal size less what it holds on its own."""
        return max(self.nominal_gib - self.private_gib, 0)


def growth_gib(disks: Iterable[Disk]) -> int:
    """What the disks may still take, each counted once (module docstring)."""
    return sum(disk.growth_gib for disk in disks)


def room_gib(free_gib: int | None, reserve_gib: int, disks: Iterable[Disk], in_flight_gib: int = 0) -> int | None:
    """What a new VM may still be promised now (module docstring); negative when more is promised than there is; None
    when the free space is not known."""
    if free_gib is None:
        return None
    return free_gib - reserve_gib - growth_gib(disks) - in_flight_gib


def most_gib(free_gib: int | None, reserve_gib: int, disks: Iterable[Disk]) -> int | None:
    """The most disk one VM could ever get on the device (module docstring); None when the free space is not known."""
    if free_gib is None:
        return None
    return free_gib + sum(disk.private_gib for disk in disks) - reserve_gib
