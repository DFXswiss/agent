"""The disk of a device as its VMs are expected to use it (ADR-2928, contracts/changes/DISK-EXPECTED.md): the runner's
figures (`agent_runner.vm.diskfit`) judged by the hub's placement (`agent_hub.scheduler`), without a database.

Production, 2026-12-26: sessions waited while devices had hundreds of GiB of disk, hundreds of GiB of RAM and most of
their CPU free, because the room was the free space less what every disk could take at most.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.scheduler import diskroom, reschedule
from agent_hub.scheduler.core import RUNNING, STOPPED, Candidate, Capacity, NoPlacement, Vm, free_share
from agent_hub.scheduler.diskroom import Reserved
from agent_runner.vm import diskfit
from agent_runner.vm.diskfit import GIB, Disk

MIB_PER_GIB = 1024
ROOM = {
    "vm_memory_budget_mib": 512 * MIB_PER_GIB,
    "vm_memory_used_mib": 0,
    "vm_slots_total": 8,
    "vm_slots_free": 8,
    "pool_ready": 0,
    "memory_free_mib": 319 * MIB_PER_GIB,
}
SESSION = Disk(60 * GIB, 13 * GIB, work_volume=False, shared_bytes=4 * GIB)
"""A session VM of 4 cores that wrote 9 GiB beside its golden."""
WORK = Disk(15 * GIB, 12 * GIB, work_volume=True, shared_bytes=12 * GIB)
"""A work VM of 1 core: the blocks of its image fill most of its disk, none of them is known to be its own."""


def heartbeat(free_gib: int, size_gib: int, sessions: int, works: int, *, expected: bool = True) -> dict[str, int]:
    """The capacity a device with these VMs reports; without `expected` as a runner before DISK-EXPECTED.md."""
    found = diskfit.figures(free_gib * GIB, None, [SESSION] * sessions + [WORK] * works, size_gib * GIB)
    assert found is not None
    figures = found.heartbeat()
    if not expected:
        del figures["disk_container_expected_mib"]
    return {**ROOM, **figures}


def new_session(capacity: dict[str, int], *, pending: int = 0, **fields: Any) -> Candidate:
    """The device as a candidate for a new session of a workgroup whose session VM has 4 cores; each placed session
    lets expect one work VM of 1 core."""
    known: dict[str, Any] = {
        "session_cpus": 4,
        "session_disk_mib": 60 * MIB_PER_GIB,
        "work_disk_mib": 15 * MIB_PER_GIB,
        "work_memory_mib": 2 * MIB_PER_GIB,
    }
    return Candidate("d", True, Capacity.of(capacity), pending=pending, **{**known, **fields})


def test_a_device_with_free_disk_takes_the_sessions_the_worst_case_refused() -> None:
    """512 GiB of 926 free, 6 session VMs and 10 work VMs: by the worst case 56 GiB of room, the figure of a device
    that took no session on 2026-12-26; by what the disks really hold it takes them, also with ten more pending."""
    before = heartbeat(512, 926, 6, 10, expected=False)
    assert diskroom.session_room_mib(before) == 56 * MIB_PER_GIB
    refused = new_session(before).fit(expect_work=True)
    assert (refused.level, refused.short) == (0, f"disk need_mib={75 * MIB_PER_GIB} free_mib={56 * MIB_PER_GIB}")
    now = heartbeat(512, 926, 6, 10)
    assert new_session(now).fit(expect_work=True).level > 0
    assert new_session(now, pending=10).fit(expect_work=True).level > 0


def test_a_disk_that_really_runs_short_takes_no_new_session() -> None:
    """The room of the same device shrinks with the free space: a tenth of the container stays free, a new session VM
    and its work VM are charged, and one MiB below that nothing new is placed - whatever RAM and CPU are free."""
    expected = 6 * 8 + 10 * 3
    need = expected + 16 + 15  # the new session VM and its work VM
    size = 1000
    assert new_session(heartbeat(need + size // 10, size, 6, 10)).fit(expect_work=True).level > 0
    short = new_session(heartbeat(need + size // 10 - 1, size, 6, 10)).fit(expect_work=True)
    assert short.level == 0
    assert short.short.startswith("disk ")
    # also beside a running VM of the workgroup: the session's work VM needs its disk
    running = {"vms": (Vm("vm-1", RUNNING, 3),)}
    assert new_session(heartbeat(expected + size // 10 + 14, size, 6, 10), **running).fit(expect_work=True).level == 0
    assert new_session(heartbeat(expected + size // 10 + 15, size, 6, 10), **running).fit(expect_work=True).level == 1


def test_what_the_hub_promised_since_the_measurement_is_counted() -> None:
    capacity = heartbeat(512, 926, 6, 10)
    room = diskroom.session_room_mib(capacity)
    assert isinstance(room, int)
    assert new_session(capacity, reserved=Reserved(work_mib=room - 31 * MIB_PER_GIB)).fit(expect_work=True).level > 0
    assert (
        new_session(capacity, reserved=Reserved(work_mib=room - 31 * MIB_PER_GIB + 1)).fit(expect_work=True).level == 0
    )


def test_a_restart_is_charged_like_a_start() -> None:
    size = 100
    stopped = {"vms": (Vm("vm-1", STOPPED, 0, 60 * MIB_PER_GIB),)}
    assert new_session(heartbeat(36, size, 0, 0), **stopped).fit().level == 2
    assert new_session(heartbeat(35, size, 0, 0), **stopped).fit().level == 0


@pytest.mark.parametrize(
    ("disk", "expected"),
    [
        (SESSION, 8),  # it wrote 9 GiB: at least 8 more
        (Disk(60 * GIB, 34 * GIB, work_volume=False, shared_bytes=4 * GIB), 15),  # it wrote 30: half as much again
        (Disk(60 * GIB, 57 * GIB, work_volume=False, shared_bytes=4 * GIB), 3),  # no more than is left of it
        (Disk(60 * GIB, 60 * GIB, work_volume=False, shared_bytes=4 * GIB), 2),  # shared blocks it writes again
        (Disk(60 * GIB, 60 * GIB, work_volume=False, shared_bytes=0), 0),  # all of it is its own: it takes nothing more
        (WORK, 3),
        (Disk(15 * GIB, None, work_volume=True), 15),  # not measured: the whole disk
    ],
)
def test_what_a_disk_is_expected_to_take(disk: Disk, expected: int) -> None:
    assert disk.expected_bytes == expected * GIB
    assert disk.expected_bytes <= disk.growth_bytes


def test_both_sides_charge_and_keep_the_same() -> None:
    """The runner's last check and its pass that gives space back use the hub's numbers, so neither refuses what the
    hub granted nor leaves the device closed."""
    assert diskfit.START_GIB * MIB_PER_GIB == diskroom.START_MIB
    for size in (0, 199, 200, 228, 926, 7400):
        assert diskfit.reserve_mib(size * MIB_PER_GIB) == diskroom.reserve_mib(size * MIB_PER_GIB)
    capacity = heartbeat(512, 926, 6, 10)
    found = diskfit.figures(512 * GIB, None, [SESSION] * 6 + [WORK] * 10, 926 * GIB)
    assert found is not None
    assert found.room_mib(reserve=True) == diskroom.session_room_mib(capacity)
    assert found.room_mib() == found.room_mib(reserve=True) + diskfit.reserve_mib(926 * MIB_PER_GIB)


def test_the_free_figure_shows_the_room_a_placement_uses() -> None:
    capacity = heartbeat(500, 1000, 0, 0)
    assert free_share(10, 10, capacity).disk_milli == 400
    del capacity["disk_container_expected_mib"]
    assert free_share(10, 10, capacity).disk_milli == 500


def test_the_log_names_why_a_session_still_waits(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """One line at the first pass, at a changed reason and every `LOG_EVERY`, with what each device was short of; a
    pass in between writes none."""
    monkeypatch.setattr(reschedule, "_LOGGED", {})
    session, start = UUID(int=1), datetime(2026, 12, 26, 13, 30, tzinfo=UTC)
    full = NoPlacement("capacity_exhausted", "not_eligible=d:full(disk need_mib=16384 free_mib=0)")
    soon = timedelta(seconds=10)
    with caplog.at_level(logging.INFO, reschedule.LOG.name):
        reschedule._log_waiting(session, full, start)
        reschedule._log_waiting(session, full, start + soon)
        reschedule._log_waiting(session, NoPlacement("no_device_online"), start + 2 * soon)
        reschedule._log_waiting(session, NoPlacement("no_device_online"), start + 2 * soon + reschedule.LOG_EVERY)
    lines = [record.getMessage() for record in caplog.records]
    assert lines[0] == f"scheduler.waiting session={session} reason=capacity_exhausted {full.detail}"
    assert [line.split()[2] for line in lines] == [
        "reason=capacity_exhausted",
        "reason=no_device_online",
        "reason=no_device_online",
    ]
