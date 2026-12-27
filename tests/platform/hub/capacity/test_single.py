"""U-HUB-capacity (single): one more VM of a size on a device by its own CPU, RAM and disk (ADR-2928), never by a number
of VMs: full by one of the three it takes none, with room for the size it takes it whatever the old count says, and a
VM placed since the measurement holds its three resources beside the new one."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_hub.capacity.single import Placed, short, unmeasured
from agent_hub.scheduler import diskroom
from agent_hub.scheduler.core import Candidate, Capacity, Load

NOW = datetime(2026, 12, 26, 12, 0, 0, tzinfo=UTC)
RESERVE = diskroom.RESERVE_MIN_MIB
ONE = 15 * 1024
"""The disk of a VM of one core, charged whole at its start (below `diskroom.START_MIB`)."""
FITTING = {"cpus": 8, "memory_free_mib": 4096, "disk_container_free_mib": RESERVE + 2 * ONE}
"""The figures of a device that holds two VMs of one core by its RAM and by its disk."""


def device(
    figures: dict[str, int] | None = None, *, used: int | None = 0, slots: int = 0, **capacity: Any
) -> Candidate:
    """A device with the reported `figures`, `used` percent of its CPU in use and the old count `slots`."""
    reported = FITTING if figures is None else figures
    return Candidate(
        device_id="01900000-0000-7000-8000-00000000000a",
        online=True,
        capacity=Capacity.of({"vm_slots_total": slots, "vm_slots_free": slots, **reported, **capacity}),
        cores=reported.get("cpus", 0),
        load=None if used is None else Load(score=used, measured_at=NOW, cpu_use_pct=used),
    )


def test_a_device_with_room_for_the_size_takes_it_although_the_count_says_zero() -> None:
    assert short(device(slots=0), "M6", 1) == ""
    assert short(device(slots=0), "M6", 1, held=[1]) == ""


@pytest.mark.parametrize(
    ("figures", "used", "expected"),
    [
        ({**FITTING}, 88, "cpu need=1 free=0.96"),
        ({**FITTING, "memory_free_mib": 2047}, 0, "memory need_mib=2048 free_mib=2047"),
        ({**FITTING, "memory_queued_mib": 2049}, 0, "memory need_mib=2048 free_mib=2047"),
        ({**FITTING, "disk_container_free_mib": RESERVE + ONE - 1}, 0, "disk"),
        ({**FITTING, "disk_work_free_mib": RESERVE + ONE - 1}, 0, "disk"),
    ],
    ids=["cpu", "memory", "memory-queued", "disk-container", "disk-work-volume"],
)
def test_a_device_full_by_one_resource_takes_nothing_whatever_the_count_says(
    figures: dict[str, int], used: int, expected: str
) -> None:
    assert short(device(figures, used=used, slots=59), "M6", 1) == expected


@pytest.mark.parametrize(
    ("changed", "used", "expected"),
    [
        ({}, 75, ""),  # two cores free: the held one and the new one
        ({}, 76, "cpu need=2 free=1.92"),
        ({"memory_free_mib": 4095}, 0, "memory need_mib=4096 free_mib=4095"),
        ({"disk_container_free_mib": RESERVE + 2 * ONE - 1}, 0, "disk"),
    ],
)
def test_a_vm_placed_since_the_measurement_holds_its_cpu_ram_and_disk(
    changed: dict[str, int], used: int, expected: str
) -> None:
    assert short(device({**FITTING, **changed}, used=used), "M6", 1, held=[1]) == expected


def test_the_promises_of_the_hub_count_against_the_ram_and_the_disk() -> None:
    found = device()
    memory = replace(found, reserved=diskroom.Reserved(work_memory_mib=2049))
    assert short(memory, "M6", 1) == "memory need_mib=2048 free_mib=2047"
    disk = replace(found, reserved=diskroom.Reserved(work_mib=ONE + 1, session_mib=0))
    assert short(disk, "M6", 1) == "disk"


@pytest.mark.parametrize(("vm_class", "cpus"), [(None, 1), ("M99", 1), ("M6", 3), ("M6", 16)])
def test_a_class_that_offers_no_such_size_takes_no_vm(vm_class: str | None, cpus: int) -> None:
    assert short(device({**FITTING, "cpus": 64, "memory_free_mib": 200_000}), vm_class, cpus) == "size"


def test_a_figure_a_device_does_not_report_is_not_judged() -> None:
    """An older runner: no cores, no CPU use, no disk; its RAM is the free part of its VM memory budget."""
    older = {"vm_memory_budget_mib": 10240, "vm_memory_used_mib": 8192}
    assert short(device(older, used=None), "M6", 1) == ""
    assert short(device(older, used=100), "M6", 1) == ""  # a use without the number of cores says no free core
    assert short(device({**older, "cpus": 1}, used=None), "M6", 1) == ""
    assert short(device({**older, "vm_memory_used_mib": 8193}, used=None), "M6", 1) == (
        "memory need_mib=2048 free_mib=2047"
    )


def test_a_vm_is_unmeasured_until_a_measurement_after_the_device_first_sampled_it() -> None:
    """Both times are the device's own: a VM it has not sampled is in no measurement, however late that one is."""
    second = timedelta(seconds=1)
    placed: list[Placed] = [(4, NOW - second), (2, NOW), (1, NOW + second), (8, None)]
    figures = {diskroom.MEASURED_AT: int(NOW.timestamp())}
    assert unmeasured(figures, placed) == [2, 1, 8]
    assert unmeasured({diskroom.MEASURED_AT: int((NOW + timedelta(days=1)).timestamp())}, placed) == [8]
    assert unmeasured({}, placed) == [4, 2, 1, 8]
    assert unmeasured(figures, []) == []


def test_the_cores_of_unmeasured_image_builds_count_against_the_free_cpu() -> None:
    held = replace(device(used=0), reserved=diskroom.Reserved(image_cpus=7))
    assert short(held, "M6", 1) == ""  # eight cores free: the seven promised and the new one
    held = replace(device(used=0), reserved=diskroom.Reserved(image_cpus=8))
    assert short(held, "M6", 1) == "cpu need=9 free=8.00"


def test_the_legacy_disk_room_is_spent_by_each_promise_since_the_report() -> None:
    """A runner before DISK-MEASURED.md reports only the disk it may still promise: every VM placed since takes its
    whole disk from it, so successive placements never spend the same room twice."""
    older = {"cpus": 8, "memory_free_mib": 65536, diskroom.ROOM: 2 * ONE}
    assert short(device(older), "M6", 1) == ""
    assert short(device(older), "M6", 1, held=[1]) == ""
    assert short(device(older), "M6", 1, held=[1, 1]) == "disk"
    promised = replace(device(older), reserved=diskroom.Reserved(work_mib=ONE))
    assert short(promised, "M6", 1) == ""
    assert short(promised, "M6", 1, held=[1]) == "disk"
    reclaims = device({**older, diskroom.RECLAIM: ONE})
    assert short(reclaims, "M6", 1, held=[1, 1]) == ""
