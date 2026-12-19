"""The measured disk figures of a device (`agent_runner.vm.diskfit`, #1855), with the figures measured on the platform's
runners on 2026-12-19: the M6 devices (APFS container 228.225 GiB) had 110.2 to 133.4 GiB really free, and free plus
all their VM disk was at most 165.8 to 174.8 GiB; the former model promised 188 GiB."""

from __future__ import annotations

from agent_runner.vm.diskfit import Disk, growth_gib, most_gib, room_gib

RESERVE = 40
"""`vm.capacity.HOST_DISK_RESERVE_GIB`."""


def test_a_measured_m6_never_promises_the_former_188_gib() -> None:
    """The worst M6 of 2026-12-19: 110 GiB free, its VMs hold 55 GiB on their own. A 12-core VM (180 GiB) never fits
    there, and the room is what is free less the reserve less what the disks may still take."""
    disks = [Disk(60, 20), Disk(60, 15), Disk(30, 20)]
    assert growth_gib(disks) == 40 + 45 + 10
    assert room_gib(110, RESERVE, disks) == 110 - 40 - 95
    assert most_gib(110, RESERVE, disks) == 110 + 55 - 40  # 125 GiB < 180: never a 12-core VM
    assert most_gib(110, RESERVE, disks) < 180


def test_a_full_fit_and_a_no_fit_m6() -> None:
    """An idle M6 with 133 GiB free takes a 60 GiB VM (4 cores) and not a 120 GiB one (8 cores) beside it; a third
    15 GiB VM after two of 60 GiB that hold 5 GiB each fits only where the room is."""
    assert room_gib(133, RESERVE, []) == 93
    two = [Disk(60, 5), Disk(60, 5)]
    assert room_gib(133, RESERVE, two) == 93 - 110  # both may still grow: nothing is left
    assert room_gib(250, RESERVE, two) == 100  # a device with room: a third start fits


def test_the_2_x_50_gib_case_of_dfx02_leaves_room_for_a_third_start() -> None:
    """dfx02 (M5) on 2026-12-19: about 357 GiB free in its container and two VMs of 50 GiB nominal holding 15 GiB
    together, while the former quota of 100 GiB counted them in full and refused every further start. Measured, a third
    VM of 4 cores (60 GiB) fits."""
    disks = [Disk(50, 8), Disk(50, 7)]
    room = room_gib(357, RESERVE, disks)
    assert room == 357 - 40 - (42 + 43)
    assert room is not None
    assert room >= 60


def test_the_quota_of_an_unmigrated_work_volume_is_the_real_limit() -> None:
    """Until its volume is migrated, a device's work volume shows its quota (100 GiB, 15 used) as its free space: the
    figures report that limit, so the hub never grants what the device cannot hold."""
    disks = [Disk(50, 8), Disk(50, 7)]
    assert room_gib(85, RESERVE, disks) == 85 - 40 - 85


def test_shared_blocks_of_a_clone_base_count_once() -> None:
    """A clone of a legacy 50 GiB base: APFS reports the shared blocks with the clone as well; they are the base's, so
    the clone may still take its nominal size less only what it wrote itself."""
    clone = Disk(nominal_gib=50, allocated_gib=6, shared_gib=4)
    assert (clone.private_gib, clone.growth_gib) == (2, 48)
    small = Disk(nominal_gib=15, allocated_gib=3, shared_gib=3)
    assert (small.private_gib, small.growth_gib) == (0, 15)


def test_an_unmeasured_disk_counts_in_full_and_an_unknown_volume_has_no_figures() -> None:
    disk = Disk(30, None)
    assert (disk.private_gib, disk.growth_gib) == (0, 30)
    assert room_gib(None, RESERVE, [disk]) is None
    assert most_gib(None, RESERVE, [disk]) is None
    assert room_gib(100, RESERVE, [disk], in_flight_gib=15) == 100 - 40 - 30 - 15
    assert Disk(10, 30).growth_gib == 0  # a disk never takes back what it holds beyond its size
