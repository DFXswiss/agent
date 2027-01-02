"""The measured disk figures of a device (`agent_runner.vm.diskfit`, #1855 and its review of 2026-12-19): raw free space
per volume and the growth of the disks on each, exact bytes rounded conservatively; and the room of the device's last
check, by the hub's formula with the hub's constants (ADR-2928)."""

from __future__ import annotations

import pytest

from agent_hub.scheduler import diskroom
from agent_runner.vm import capacity
from agent_runner.vm.diskfit import (
    MIB,
    RESERVE_DIVISOR,
    RESERVE_MIN_MIB,
    START_GIB,
    Disk,
    figures,
    reserve_mib,
    session_disks,
    start_gib,
)
from tests.platform.contracts.harness import ID_BASE, Contracts, StrictValidator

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
        "disk_container_starting_mib": 0,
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
        "disk_container_starting_mib": 0,
        "disk_work_free_mib": 85 * 1024,
        "disk_work_growth_mib": 100 * 1024,
    }
    assert found.room_mib() == (85 - 20) * 1024  # the work volume binds: 85 less its reserve, whatever may still grow


def test_a_migrated_device_reports_the_container_alone_and_rounding_never_promises_a_byte() -> None:
    found = figures(15 * GIB + MIB - 1, None, [Disk(MIB + 1, None, work_volume=True)])
    assert found is not None
    assert found.heartbeat() == {
        "disk_container_free_mib": 15 * 1024,
        "disk_container_growth_mib": 2,
        "disk_container_starting_mib": 0,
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
        "disk_container_starting_mib": 0,
        "disk_container_size_mib": 228 * 1024 + 225,
    }
    unread = figures(110 * GIB, None, [])
    assert unread is not None
    assert unread.container_size_mib is None
    assert "disk_container_size_mib" not in unread.heartbeat()


def test_the_runner_and_the_hub_reckon_with_the_same_constants() -> None:
    """ADR-2928: the runner's last check before a VM uses the hub's formula and constants, so it neither refuses what
    the hub granted on the same measurement nor starts what the hub would not."""
    assert START_GIB * 1024 == diskroom.START_MIB
    assert (RESERVE_DIVISOR, RESERVE_MIN_MIB) == (diskroom.RESERVE_DIVISOR, diskroom.RESERVE_MIN_MIB)
    for size in (0, 199, 200, 228, 926, 7400):
        assert reserve_mib(size * 1024) == diskroom.reserve_mib(size * 1024)
    assert reserve_mib(None) == diskroom.reserve_mib()


@pytest.mark.parametrize(("disk_gib", "charged"), [(15, 15), (16, 16), (60, 16), (180, 16)])
def test_a_start_is_charged_what_it_takes_not_what_it_could_reach(disk_gib: int, charged: int) -> None:
    assert start_gib(disk_gib) == charged


def test_the_room_is_the_free_space_less_the_reserve_and_the_vms_being_started() -> None:
    """ADR-2928 (2026-12-26: devices with hundreds of GiB free took nothing): what the disks may still grow to decides
    nothing; the reserve is a tenth of the container, at least 20 GiB, and a start in flight counts where it lies."""
    grown = [Disk(60 * GIB, None, work_volume=False)] * 60
    found = figures(512 * GIB, None, grown, 926 * GIB)
    assert found is not None
    assert found.room_mib() == 512 * 1024 - 926 * 1024 // 10
    starting = figures(512 * GIB, None, grown, 926 * GIB, [(16, False), (16, True)])
    assert starting is not None
    assert starting.room_mib() == found.room_mib() - 32 * 1024
    # reported, so the hub counts the same starts
    assert starting.heartbeat()["disk_container_starting_mib"] == 32 * 1024
    limited = figures(512 * GIB, 60 * GIB, [], 926 * GIB, [(16, False), (15, True)])
    assert limited is not None
    assert limited.room_mib() == (60 - 20 - 15) * 1024  # the session VM does not lie on the work volume
    touched = figures(19 * GIB, None, [])
    assert touched is not None
    assert touched.room_mib() == -1024


@pytest.mark.parametrize("work_free", [None, 80 * GIB])
def test_the_contract_takes_every_figure_the_device_reports(work_free: int | None) -> None:
    """The hub refuses a heartbeat whose `capacity` names a counter the contract does not know, so a device must report
    none (ADR-2928: what the disks are expected to take is no figure of the contract)."""
    disks = [Disk(60 * GIB, 30 * GIB, work_volume=False), Disk(60 * GIB, 30 * GIB, work_volume=True)]
    found = figures(300 * GIB, work_free, disks, 926 * GIB, [(16, False), (16, True)])
    assert found is not None
    slots = capacity.compute(physical_mib=65536, reserve_mib=8192, vm_memory_mib=8192, vms=[]).heartbeat()
    schema = {"$ref": f"{ID_BASE}common.json#/$defs/capacity"}
    contract = StrictValidator(schema, registry=Contracts.load().registry)
    contract.validate({**slots, **found.heartbeat()})
    assert not contract.is_valid({**slots, **found.heartbeat(), "disk_container_expected_mib": 0})
