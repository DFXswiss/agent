"""A device whose work storage holds no work VM is strained for a new session (`STRAIN_DISK`, WORK-DISK.md).

The review of 3c13644: a new session must be steered to a capable device (the operator's M5 Studios, which report no
disk figure) while the local work storage of a mini is full, not only refused later at its work start.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from agent_hub.capacity import disk
from agent_hub.scheduler.core import (
    NOT_STRAINED,
    STRAIN_DISK,
    STRAIN_MEMORY,
    WORK_DISK_MIN_MIB,
    Candidate,
    Capacity,
    Load,
    Placement,
    choose,
    strain_key,
)

NOW = datetime(2026, 12, 18, 4, 0, tzinfo=UTC)
ROOM = {
    "vm_memory_budget_mib": 32768,
    "vm_memory_used_mib": 8192,
    "vm_slots_total": 8,
    "vm_slots_free": 7,
    "pool_ready": 2,
    "memory_free_mib": 40000,
}
FULL_DISK = {**ROOM, disk.ROOM: 8 * 1024, disk.RECLAIM: 0, disk.MAX: 188 * 1024}


def candidate(device: str, capacity: dict[str, int], score: int) -> Candidate:
    return Candidate(device, True, Capacity.of(capacity), load=Load(score, NOW))


@pytest.mark.parametrize(
    ("figures", "strained"),
    [
        ({}, False),  # no figure (an M5 Studio, an older runner): never strained by its disk
        ({disk.ROOM: WORK_DISK_MIN_MIB}, False),
        ({disk.ROOM: WORK_DISK_MIN_MIB - 1}, True),
        ({disk.ROOM: 8 * 1024, disk.RECLAIM: 15 * 1024}, False),  # the ready work VM pool gives its disk back
        ({disk.ROOM: 68 * 1024}, False),  # dfx26001: a VM of up to 4 cores still fits
        # a warm agent pool is no headroom for a new session: a device that would have to evict it is strained
        ({disk.ROOM: 8 * 1024, disk.POOL: 60 * 1024}, True),
    ],
)
def test_the_disk_strain(figures: dict[str, int], strained: bool) -> None:
    assert (STRAIN_DISK in Capacity.of({**ROOM, **figures}).strain()) is strained


def test_a_disk_strain_ranks_behind_a_memory_strain() -> None:
    assert strain_key(Capacity.of(FULL_DISK)) == (0, 1, 0)
    assert strain_key(Capacity.of(ROOM)) == NOT_STRAINED
    assert STRAIN_MEMORY != STRAIN_DISK


def test_a_new_session_goes_to_the_studio_while_the_minis_work_storage_is_full() -> None:
    """The mini is the least loaded, but no work VM fits its disk: the Studio, which reports no disk figure, takes
    the session; the placement log names why the mini was left."""
    found = choose([candidate("mini", FULL_DISK, 5), candidate("studio", ROOM, 60)], now=NOW)
    assert isinstance(found, Placement)
    assert found.device_id == "studio"
    assert "mini:strained(disk)" in found.detail


def test_a_session_still_finds_a_device_when_every_disk_is_full() -> None:
    """Nothing waits that waited not before: when every device is strained, all stay eligible (ADR-910)."""
    found = choose([candidate("mini", FULL_DISK, 5), candidate("other", FULL_DISK, 60)], now=NOW)
    assert isinstance(found, Placement)
    assert found.device_id == "mini"


def test_a_chosen_mini_whose_disk_is_full_is_left_for_the_studio() -> None:
    """A chosen device is a preference (rule E-78): strained by its disk while the Studio is not, it is left."""
    found = choose([candidate("mini", FULL_DISK, 5), candidate("studio", ROOM, 60)], now=NOW, preferred="mini")
    assert isinstance(found, Placement)
    assert found.device_id == "studio"
    assert "preferred=mini:strained(disk)" in found.detail
