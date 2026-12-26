"""The measured disk figures of a device (`agent_runner.vm.diskfit`, #1855 and its review of 2026-12-19): raw free space
per volume and the growth of the disks on each, exact bytes rounded conservatively, never a reserve or a room of the
device's own."""

from __future__ import annotations

from agent_runner.vm.diskfit import MIB, Disk, figures, session_disks

GIB = 1024 * MIB


def test_unknown_sharing_counts_the_whole_nominal_size() -> None:
    """APFS shares a clone's blocks with its base: while it is not known how many blocks it may share, none is
    deducted from its growth; a disk of its own (nothing shared) deducts all it wrote."""
    clone = Disk(nominal_bytes=50 * GIB, allocated_bytes=6 * GIB, work_volume=True)
    assert clone.growth_bytes == 50 * GIB
    own = Disk(nominal_bytes=50 * GIB, allocated_bytes=6 * GIB, work_volume=True, shared_bytes=0)
    assert (own.own_bytes, own.growth_bytes) == (6 * GIB, 44 * GIB)
    assert Disk(15 * GIB, None, work_volume=False, shared_bytes=0).growth_bytes == 15 * GIB
    assert Disk(10 * GIB, 30 * GIB, work_volume=True, shared_bytes=0).growth_bytes == 0
    assert Disk(10 * GIB, 3 * GIB, work_volume=True, shared_bytes=5 * GIB).growth_bytes == 10 * GIB


def test_written_bytes_count_once_beside_the_free_space() -> None:
    """Review 1 of #1855: a session VM wrote 9 GiB on its own beside the 4 GiB it shares with its golden (13 GiB
    allocated). Those 9 GiB are out of the measured free space already, so its growth is its nominal size less them -
    never both. Every shared block is a block of the golden, so the golden's allocated bytes bound the sharing; a clone
    of a golden that is gone, a stopped VM and an unreadable instance keep the safe side."""
    allocated = {"golden-a": 4 * GIB, "vm-1": 13 * GIB, "vm-2": 2 * GIB, "vm-old": 20 * GIB, "vm-stopped": 30 * GIB}
    rows = [
        {"lima_name": "vm-1", "state": "running", "gib": 40, "golden_version": "a"},
        {"lima_name": "vm-2", "state": "pool", "gib": 40, "golden_version": "a"},
        {"lima_name": "vm-old", "state": "running", "gib": 40, "golden_version": "gone"},
        {"lima_name": "vm-stopped", "state": "stopped", "gib": 40, "golden_version": "a"},
        {"lima_name": "vm-unread", "state": "running", "gib": 40, "golden_version": "a"},
    ]
    asked: list[str] = []

    def measure(name: str) -> int | None:
        asked.append(name)
        return allocated.get(name)

    disks = session_disks(rows, {"a": "golden-a", "gone": "golden-gone"}, measure, GIB)
    assert [disk.growth_bytes // GIB for disk in disks] == [31, 40, 40, 40]
    assert asked.count("golden-a") == 1  # each golden measured once
    found = figures(100 * GIB, None, disks)
    assert found is not None
    assert found.heartbeat() == {
        "disk_container_free_mib": 100 * 1024,
        "disk_container_growth_mib": 151 * 1024,
        "disk_container_expected_mib": (8 + 8 + 8 + 40) * 1024,  # the unreadable one counts whole
    }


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
        "disk_container_expected_mib": 56 * 1024,
        "disk_work_expected_mib": 16 * 1024,
    }
    assert found.room_mib() == 69 * 1024  # the work volume binds: 85 less 16
    assert found.room_mib(reserve=True) == 49 * 1024


def test_a_migrated_device_reports_the_container_alone_and_rounding_never_promises_a_byte() -> None:
    found = figures(15 * GIB + MIB - 1, None, [Disk(MIB + 1, None, work_volume=True)])
    assert found is not None
    assert found.heartbeat() == {
        "disk_container_free_mib": 15 * 1024,
        "disk_container_growth_mib": 2,
        "disk_container_expected_mib": 2,
    }
    assert figures(None, None, []) is None
    empty = figures(-5, 0, [])
    assert empty is not None
    assert (empty.container_free_mib, empty.work_free_mib) == (0, 0)


def test_the_container_size_is_reported_as_measured_rounded_down() -> None:
    """ML-21 (FREE-FIGURE.md, ADR-2020 D-2020-15): the container's size from the same read as its free space, rounded
    down like the free space, so the hub's disk share never relates the room to more than is there; without a read
    size the key is absent (the hub then serves no free figure)."""
    found = figures(110 * GIB, None, [], 228 * GIB + 225 * MIB + MIB - 1)
    assert found is not None
    assert found.container_size_mib == 228 * 1024 + 225
    assert found.heartbeat() == {
        "disk_container_free_mib": 110 * 1024,
        "disk_container_growth_mib": 0,
        "disk_container_size_mib": 228 * 1024 + 225,
        "disk_container_expected_mib": 0,
    }
    unread = figures(110 * GIB, None, [])
    assert unread is not None
    assert unread.container_size_mib is None
    assert "disk_container_size_mib" not in unread.heartbeat()
