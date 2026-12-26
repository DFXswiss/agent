"""The disk of a device as both sides compute it (ADR-2928, contracts/changes/DISK-FREE.md): the hub's placement
(`agent_hub.scheduler.diskroom`) and the runner's last physical check (`agent_runner.vm.diskfit`) charge a new VM and
keep a reserve with the same numbers, without a database.

Production, 2026-12-26: sessions waited while devices had hundreds of GiB of disk, hundreds of GiB of RAM and most of
their CPU free, because the room was the free space less what every disk could take at most.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from agent_hub.scheduler import diskroom, reschedule
from agent_hub.scheduler.core import Candidate, Capacity, NoPlacement
from agent_runner.vm import diskfit
from agent_runner.vm.diskfit import GIB, Disk

MIB_PER_GIB = 1024
SESSION = Disk(60 * GIB, 13 * GIB, work_volume=False, shared_bytes=4 * GIB)
"""A session VM of 4 cores that wrote 9 GiB beside its golden."""


def test_both_sides_charge_and_keep_the_same() -> None:
    """So neither refuses what the hub granted nor leaves the device closed."""
    assert diskfit.START_GIB * MIB_PER_GIB == diskroom.START_MIB
    for size in (0, 199, 200, 228, 926, 7400):
        assert diskfit.reserve_mib(size * MIB_PER_GIB) == diskroom.reserve_mib(size * MIB_PER_GIB)


@pytest.mark.parametrize("sessions", [0, 6, 25])
def test_the_figures_of_the_runner_give_the_room_of_what_is_really_free(sessions: int) -> None:
    """The figures the runner reports, judged by the hub: 512 GiB of 926 free are 419 GiB of room, however many disks
    could still grow by however much; at the reserve nothing new fits."""

    def device(free_gib: int) -> Candidate:
        found = diskfit.figures(free_gib * GIB, None, [SESSION] * sessions, 926 * GIB)
        assert found is not None
        capacity = Capacity.of(found.heartbeat())
        return Candidate("d", True, capacity, session_cpus=4, session_disk_mib=60 * MIB_PER_GIB)

    assert diskroom.session_room_mib(device(512).capacity.optional) == 512 * MIB_PER_GIB - 926 * MIB_PER_GIB // 10
    assert device(109).fit().level > 0
    assert device(108).fit().short == f"disk need_mib=16384 free_mib={108 * MIB_PER_GIB - 94822}"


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
