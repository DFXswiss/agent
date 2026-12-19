"""The measured disk figures of a device (`agent_runner.vm.diskfit`, #1855 and its review of 2026-12-19): raw free space
per volume and the growth of the disks on each, exact bytes rounded conservatively, never a reserve or a room of the
device's own."""

from __future__ import annotations

from agent_runner.vm.diskfit import MIB, Disk, figures

GIB = 1024 * MIB


def test_unknown_sharing_counts_the_whole_nominal_size() -> None:
    """APFS shares a clone's blocks with its base: while it is not known which blocks are a disk's own, none is
    deducted from its growth."""
    clone = Disk(nominal_bytes=50 * GIB, allocated_bytes=6 * GIB, work_volume=True)
    assert clone.growth_bytes == 50 * GIB
    own = Disk(nominal_bytes=50 * GIB, allocated_bytes=6 * GIB, work_volume=True, private_known=True)
    assert own.growth_bytes == 44 * GIB
    assert Disk(15 * GIB, None, work_volume=False, private_known=True).growth_bytes == 15 * GIB
    assert Disk(10 * GIB, 30 * GIB, work_volume=True, private_known=True).growth_bytes == 0


def test_free_space_is_reported_raw_per_volume_without_a_reserve() -> None:
    """What the host holds is already out of the measured free space: the device reports it as measured, with no 40 GiB
    taken off and no minimum of two volumes taken before the hub's deductions."""
    session = Disk(40 * GIB, None, work_volume=False)
    work = [Disk(50 * GIB, 8 * GIB, work_volume=True), Disk(50 * GIB, 7 * GIB, work_volume=True)]
    found = figures(357 * GIB, 85 * GIB, [session, *work])
    assert found is not None
    assert found.heartbeat() == {
        "disk_container_free_mib": 357 * 1024,
        "disk_container_growth_mib": 140 * 1024,
        "disk_work_free_mib": 85 * 1024,
        "disk_work_growth_mib": 100 * 1024,
    }


def test_a_migrated_device_reports_the_container_alone_and_rounding_never_promises_a_byte() -> None:
    found = figures(15 * GIB + MIB - 1, None, [Disk(MIB + 1, None, work_volume=True)])
    assert found is not None
    assert found.heartbeat() == {"disk_container_free_mib": 15 * 1024, "disk_container_growth_mib": 2}
    assert figures(None, None, []) is None
    empty = figures(-5, 0, [])
    assert empty is not None
    assert (empty.container_free_mib, empty.work_free_mib) == (0, 0)
