"""Room for one more session on a running workgroup VM, measured on the VM (`vm.room`; no fixed number of sessions
per VM and no fixed need per session: the measured use of its sessions decides)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError
from agent_runner.metrics.parsers import GuestMetrics, GuestSession
from agent_runner.vm import room

MIB = 1024 * 1024
GIB = 1024 * MIB
ROW: Any = SimpleNamespace(id="vm-0000000a", cpus=4)


MB = 1000 * 1000


DISK = room.DiskRoom(11 * 1024, 3072)
"""A 20 GiB guest disk with 11 GiB free: it keeps 2 GiB for a session and a checkpoint staging plus 1 GiB (5 %)."""


def measured(
    used_gib: float, load1: float, sessions: dict[str, int] | list[int] | None = None, *, disk_used_gib: float = 9
) -> GuestMetrics:
    found = sessions or {}
    pairs = list(found.items()) if isinstance(found, dict) else [("working", memory) for memory in found]
    listed = tuple(
        GuestSession(f"0193000a-0000-7000-8000-0000000000{index:02d}", state, {"mem_current_bytes": memory})
        for index, (state, memory) in enumerate(pairs)
    )
    vm = {"mem_total_bytes": 8 * GIB, "mem_used_bytes": int(used_gib * GIB), "disk_total_bytes": 20 * GIB}
    return GuestMetrics(vm | {"disk_used_bytes": int(disk_used_gib * GIB)}, load1, listed)


def test_one_more_session_fits_while_the_vms_ram_and_cpu_last() -> None:
    # no measured session yet: only the guest's own share stays free
    assert room.judge(measured(2, 1.0), cpus=4, load_max=0.85) == room.Room(True, 6 * 1024, 0, 0.25, 0.25, disk=DISK)
    # the largest task that has not ended is what one more needs (no fixed number); without known tasks every session
    # is a task of its own; its CPU share is the load per open session (1.0 / 2) times its sessions
    busy = measured(5, 1.0, {"working": 2 * GIB, "idle": 1 * GIB, "stopped": 3 * GIB})
    assert room.judge(busy, cpus=4, load_max=0.85) == room.Room(True, 3 * 1024, 2048, 0.25, 0.375, disk=DISK)
    # 1.5 GiB free, 2 GiB needed: no more session on this VM
    assert room.judge(measured(6.5, 1.0, {"working": 2 * GIB}), cpus=4, load_max=0.85).fits is False
    assert room.judge(measured(2, 3.6), cpus=4, load_max=0.85).fits is False  # 90 % load per vCPU
    assert room.judge(measured(9, 0.0), cpus=0, load_max=0.85).available_mib == 0


def test_a_new_task_keeps_the_reserve_for_the_subagents_of_the_tasks_there() -> None:
    """HOT-32: subagents start on their parent's VM while it has room (ADR-075 addendum 9) and are never refused, so
    the room is kept when a new task is placed - one more task as large as the largest one there, its subagents
    included, must still fit."""
    ids = [f"0193000a-0000-7000-8000-0000000000{index:02d}" for index in range(4)]
    # four sessions of 1 GiB at a load of 2.0 on 4 vCPUs (50 %)
    four = measured(5, 2.0, [GIB] * 4)
    alone = room.judge(four, cpus=4, load_max=0.85)  # four tasks of one session each
    assert (alone.fits, alone.need_mib, alone.fields()["after_pct"]) == (True, 1024, 62)
    # the same four sessions are one task: a main session and three subagents - that task's size is the reserve
    one_task = dict.fromkeys(ids, "task-a")
    grouped = room.judge(four, cpus=4, load_max=0.85, tasks=one_task)
    assert (grouped.fits, grouped.need_mib, grouped.fields()["after_pct"]) == (False, 4096, 100)
    # two tasks of two sessions: the larger one by memory decides
    two = {ids[0]: "task-a", ids[1]: "task-a", ids[2]: "task-b", ids[3]: "task-b"}
    split = room.judge(measured(4, 2.0, [GIB, GIB, GIB, 2 * GIB]), cpus=4, load_max=0.85, tasks=two)
    assert (split.fits, split.need_mib, split.fields()["after_pct"]) == (True, 3072, 75)


def test_a_session_the_guest_does_not_report_yet_holds_one_more_largest_task() -> None:
    """Review of HOT-32: a session booked on the VM but not started by its guest yet uses nothing measurable; it holds
    the size of the largest task, at least `PENDING_MIB` and `PENDING_LOAD`, so a burst does not fill one VM."""
    reported = "0193000a-0000-7000-8000-000000000000"
    starting = ["0193000a-0000-7000-8000-0000000000aa", "0193000a-0000-7000-8000-0000000000bb"]
    vm = measured(5, 1.0, [GIB])  # 3 GiB available, one task of 1 GiB
    alone = room.judge(vm, cpus=4, load_max=0.85, tasks={reported: "a"})
    assert alone == room.Room(True, 3072, 1024, 0.25, 0.5, disk=DISK)
    one = room.judge(vm, cpus=4, load_max=0.85, tasks={reported: "a", starting[0]: "b"})
    assert one == room.Room(True, 2048, 1024, 0.5, 0.75, 1, DISK)
    assert one.fields()["pending"] == 1
    # two starting hold 2 GiB: the next 1 GiB would leave nothing of the 0.8 GiB the guest keeps (and 100 % load)
    two = room.judge(vm, cpus=4, load_max=0.85, tasks={reported: "a", starting[0]: "b", starting[1]: "c"})
    assert (two.fits, two.available_mib, two.pending) == (False, 1024, 2)
    # an empty VM: the starting sessions hold at least 512 MiB and a load of 0.5 each, here the CPU decides
    empty = measured(1, 0.0)
    many = {f"0193000a-0000-7000-8000-0000000001{index:02d}": f"t{index}" for index in range(7)}
    assert room.judge(empty, cpus=4, load_max=0.85, tasks=dict(list(many.items())[:6])).fits is True
    assert room.judge(empty, cpus=4, load_max=0.85, tasks=many).fits is False
    assert room.judge(empty, cpus=4, load_max=0.85, tasks=many).available_mib == 7 * 1024 - 7 * 512


def test_the_disk_a_vm_must_keep_is_one_session_and_a_checkpoint_staging_plus_the_root_reserve() -> None:
    """ADR-541: 2 GiB for one more session's workspace and the staging of one checkpoint export or restore (a session
    of the DFX workgroup held 300-560 MB on 2026-12-03), plus 5 % of the file system that only root may write."""
    assert room.disk_need_mib(19 * 1024) == 2048 + 973  # vm-293647c4: `/dev/vda1 19G`
    assert room.disk_need_mib(20 * 1024) == 3072
    assert room.disk_need_mib(0) == 2048
    assert room.DiskRoom(3071, 3072).short is True
    assert room.DiskRoom(3072, 3072).short is False
    assert room.DiskRoom(5, 6).fields() == {"disk_free_mib": 5, "disk_need_mib": 6}


def test_disk_room_reads_free_as_total_less_used() -> None:
    assert room.disk_room(measured(2, 0.1, disk_used_gib=9)) == DISK
    over = measured(2, 0.1, disk_used_gib=21)  # more used than total (a report that raced a resize): nothing free
    assert room.disk_room(over) == room.DiskRoom(0, 3072)


def test_a_vm_whose_disk_is_short_has_no_room_whatever_its_ram_and_cpu() -> None:
    """The finding of 2026-12-03: `/dev/vda1 19G 19G 0 100% /` on a VM with 4.9 GB of RAM free and a load of 1 %: the
    placement saw room (`fits=yes available_mib=4973`) and every start failed. Now it is passed over as `disk`."""
    full = room.judge(measured(3, 0.04, [466 * MIB], disk_used_gib=20), cpus=12, load_max=0.85)
    assert (full.fits, full.measured, full.disk_short, full.result) == (False, True, True, "disk")
    assert full.fields()["fits"] == "no"
    assert (full.fields()["disk_free_mib"], full.fields()["disk_need_mib"]) == (0, 3072)
    # just above what it must keep: room again
    edge = room.judge(measured(3, 0.04, [466 * MIB], disk_used_gib=17), cpus=12, load_max=0.85)
    assert (edge.fits, edge.disk_short, edge.result) == (True, False, "room")


def test_the_result_of_a_room_check() -> None:
    assert room.Room(True, 1, 0, 0.1, disk=DISK).result == "room"
    assert room.Room(False, 1, 0, 0.1, disk=room.DiskRoom(0, 1)).result == "disk"
    assert room.Room(False, 1, 0, 0.1, disk=DISK).result == "full"
    assert room.Room(False, 1, 0, 0.1).result == "full"  # no disk measured (a Room made by hand)
    assert room.UNMEASURED.result == "unmeasured"
    assert room.UNMEASURED.disk_short is False
    assert room.Room(False, 1, 0, 0.1).fields() == {"fits": "no", "available_mib": 1, "need_mib": 0, "load_pct": 10}


SESSIONS = [350 * MB, 380 * MB, 410 * MB, 430 * MB, 450 * MB, 480 * MB, 510 * MB]
"""The DFX workgroup VM on 2026-11-26, 18:34: 7 sessions of 350-510 MB, about 3 % of a CPU each."""


def test_the_measurement_of_the_dfx_workgroup_vm() -> None:
    """4 vCPU, 8 GiB: 7 sessions use 3.6 GB (4.3 GB available), load 1.4. One more fits; at the same measured use per
    session the VM's memory runs short at about 13-15 sessions - then the next session goes to a further VM of the
    workgroup (the existing order), the VM does not grow."""
    used = 8 * GIB - 4300 * MB  # 4.3 GB available
    now = room.judge(measured(used / GIB, 1.4, SESSIONS), cpus=4, load_max=0.85)
    assert (now.fits, now.need_mib, now.fields()["load_pct"]) == (True, 486, 35)  # 510 MB, the largest session
    per_session = sum(SESSIONS) // len(SESSIONS)
    fitting = [
        n
        for n in range(7, 30)
        if room.judge(
            measured((used + (n - 7) * per_session) / GIB, 1.4, [*SESSIONS, *[per_session] * (n - 7)]), 4, 0.85
        ).fits
    ]
    assert 13 <= max(fitting) + 1 <= 15  # the last VM state that still takes one more, plus that one


class Client:
    def __init__(self, answer: Any) -> None:
        self.answer = answer
        self.closed = False

    async def metrics(self) -> Any:
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    async def aclose(self) -> None:
        self.closed = True


GUEST_ANSWER = {
    "vm": {
        "cpu_usage_usec": 1,
        "mem_used_bytes": 2 * GIB,
        "mem_total_bytes": 8 * GIB,
        "disk_used_bytes": 9 * GIB,
        "disk_total_bytes": 20 * GIB,
        "net_rx_bytes": 0,
        "net_tx_bytes": 0,
        "uptime_seconds": 5,
        "load1": 0.5,
    },
    "sessions": [],
}


@pytest.mark.parametrize(
    ("answer", "found"),
    [(GUEST_ANSWER, True), (GuestError("guest_unreachable", "metrics"), False), ({"vm": []}, False)],
)
def test_measure_reads_the_guest_and_closes_it(answer: Any, found: bool) -> None:
    client = Client(answer)

    async def client_for(_row: Any) -> Client:
        return client

    metrics = asyncio.run(room.measure(client_for, ROW))
    assert (metrics is not None) is found
    assert client.closed


def test_measure_without_a_client() -> None:
    async def client_for(_row: Any) -> Client:
        raise RunnerError("vm_token_missing", "metrics")

    assert asyncio.run(room.measure(client_for, ROW)) is None


def test_the_checker_logs_its_judgement_and_an_unmeasured_vm_has_no_room() -> None:
    """HOT-32: first look whether there is room. A guest that does not answer its metrics within 2 s (the overloaded VM
    of 2026-11-27) is not measured, and an unmeasured VM is no VM with room."""
    logs: list[tuple[str, dict[str, Any]]] = []
    answers = [GUEST_ANSWER, GuestError("guest_unreachable", "metrics")]

    async def client(_row: Any) -> Client:
        return Client(answers.pop(0))

    async def tasks_of(_row: Any) -> dict[str, str]:
        return {}

    env = SimpleNamespace(client=client, settings=SimpleNamespace(cpus=16), log=lambda n, f: logs.append((n, f)))
    check = room.checker(env, load_max=0.85, tasks_of=tasks_of)
    found = asyncio.run(check(ROW))
    assert (found.fits, found.measured) == (True, True)
    assert asyncio.run(check(ROW)) == room.Room(False)  # not measured: no room
    assert not room.Room(False).measured
    assert logs == [
        # the VM's own 4 vCPUs, not the 16 of a new VM: 0.5 / 4
        ("vm.session_room", {"vm_id": "vm-0000000a", "fits": "yes", "available_mib": 6144, "need_mib": 0,
                             "load_pct": 12, "after_pct": 12, "disk_free_mib": 11264, "disk_need_mib": 3072}),
        ("vm.session_room", {"vm_id": "vm-0000000a", "fits": "unknown"}),
    ]  # fmt: skip


def test_the_finding_of_2026_11_27_is_full() -> None:
    """11 sessions in one VM of 4 vCPU and 8 GiB, load 4.3: 108 % per vCPU is above `VM_LOAD_MAX_PERCENT` 85, so the
    next session goes to another VM - even with RAM left."""
    found = room.judge(measured(5, 4.3, [450 * MB] * 11), cpus=4, load_max=0.85)
    assert (found.fits, found.result) == (False, "full")
    assert found.fields() == {
        "fits": "no", "available_mib": 3072, "need_mib": 429, "load_pct": 108, "after_pct": 117,
        "disk_free_mib": 11264, "disk_need_mib": 3072,
    }  # fmt: skip
    # the same use in a VM of 16 vCPUs: 27 % per vCPU, and that VM's RAM decides
    assert room.judge(measured(5, 4.3, [450 * MB] * 11), cpus=16, load_max=0.85).fits is True
