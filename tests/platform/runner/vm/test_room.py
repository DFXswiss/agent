"""Room for one more session on a running workgroup VM, measured on the VM (`vm.room`; no fixed number of sessions
per VM and no fixed need per session: the measured use of its sessions decides)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.config import VM_DISK_FREE_MIN_MIB_DEFAULT
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError
from agent_runner.metrics.parsers import GuestMetrics, GuestSession
from agent_runner.vm import room

MIB = 1024 * 1024
GIB = 1024 * MIB
ROW: Any = SimpleNamespace(id="vm-0000000a", cpus=4)


MB = 1000 * 1000


FREE_MIB = 15 * 1024
"""The free disk of `measured` VMs: 15 GiB of 20, far above `VM_DISK_FREE_MIN_MIB`."""


def measured(
    used_gib: float, load1: float, sessions: dict[str, int] | list[int] | None = None, *, disk_free_mib: int = FREE_MIB
) -> GuestMetrics:
    found = sessions or {}
    pairs = list(found.items()) if isinstance(found, dict) else [("working", memory) for memory in found]
    listed = tuple(
        GuestSession(f"0193000a-0000-7000-8000-0000000000{index:02d}", state, {"mem_current_bytes": memory})
        for index, (state, memory) in enumerate(pairs)
    )
    vm = {
        "mem_total_bytes": 8 * GIB,
        "mem_used_bytes": int(used_gib * GIB),
        "disk_total_bytes": 20 * GIB,
        "disk_used_bytes": 20 * GIB - disk_free_mib * MIB,
    }
    return GuestMetrics(vm, load1, listed)


def test_one_more_session_fits_while_the_vms_ram_and_cpu_last() -> None:
    # no measured session yet: only the guest's own share stays free
    found = room.judge(measured(2, 1.0), cpus=4, load_max=0.85)
    assert found == room.Room(True, 6 * 1024, 0, 0.25, 0.25, disk_free_mib=FREE_MIB)
    # the largest task that has not ended is what one more needs (no fixed number); without known tasks every session
    # is a task of its own; its CPU share is the load per open session (1.0 / 2) times its sessions
    busy = measured(5, 1.0, {"working": 2 * GIB, "idle": 1 * GIB, "stopped": 3 * GIB})
    found = room.judge(busy, cpus=4, load_max=0.85)
    assert found == room.Room(True, 3 * 1024, 2048, 0.25, 0.375, disk_free_mib=FREE_MIB)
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
    found = room.judge(vm, cpus=4, load_max=0.85, tasks={reported: "a"})
    assert found == room.Room(True, 3072, 1024, 0.25, 0.5, disk_free_mib=FREE_MIB)
    one = room.judge(vm, cpus=4, load_max=0.85, tasks={reported: "a", starting[0]: "b"})
    assert one == room.Room(True, 2048, 1024, 0.5, 0.75, 1, disk_free_mib=FREE_MIB)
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
        "disk_used_bytes": 5 * GIB,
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
    check = room.checker(env, load_max=0.85, tasks_of=tasks_of, disk_min_mib=VM_DISK_FREE_MIN_MIB_DEFAULT)
    found = asyncio.run(check(ROW))
    assert (found.fits, found.measured) == (True, True)
    assert asyncio.run(check(ROW)) == room.Room(False)  # not measured: no room
    assert not room.Room(False).measured
    assert logs == [
        # the VM's own 4 vCPUs, not the 16 of a new VM: 0.5 / 4
        ("vm.session_room", {"vm_id": "vm-0000000a", "fits": "yes", "available_mib": 6144, "need_mib": 0,
                             "load_pct": 12, "after_pct": 12, "disk_free_mib": FREE_MIB}),
        ("vm.session_room", {"vm_id": "vm-0000000a", "fits": "unknown"}),
    ]  # fmt: skip


def test_the_finding_of_2026_11_27_is_full() -> None:
    """11 sessions in one VM of 4 vCPU and 8 GiB, load 4.3: 108 % per vCPU is above `VM_LOAD_MAX_PERCENT` 85, so the
    next session goes to another VM - even with RAM left."""
    found = room.judge(measured(5, 4.3, [450 * MB] * 11), cpus=4, load_max=0.85)
    assert found.fits is False
    assert found.fields() == {
        "fits": "no",
        "available_mib": 3072,
        "need_mib": 429,
        "load_pct": 108,
        "after_pct": 117,
        "disk_free_mib": FREE_MIB,
    }
    assert found.result == "full"
    # the same use in a VM of 16 vCPUs: 27 % per vCPU, and that VM's RAM decides
    assert room.judge(measured(5, 4.3, [450 * MB] * 11), cpus=16, load_max=0.85).fits is True


def test_a_vm_whose_disk_is_short_has_no_room_whatever_its_ram_and_load() -> None:
    """ADR-539, the incident of 2026-12-03: a VM whose root file system was full (0 bytes free) kept taking sessions,
    because only RAM and load were measured, and each failed `sandbox_failed`. Below `VM_DISK_FREE_MIN_MIB` free a VM
    has no room; at the minimum it has."""
    idle = room.judge(measured(1, 0.0, disk_free_mib=0), cpus=4, load_max=0.85)
    assert (idle.fits, idle.disk_low, idle.result) == (False, True, "disk")
    assert idle.fields() == {
        "fits": "no",
        "available_mib": 7168,
        "need_mib": 0,
        "load_pct": 0,
        "after_pct": 0,
        "disk_free_mib": 0,
        "disk": "low",
    }
    edge = VM_DISK_FREE_MIN_MIB_DEFAULT  # the default of the setting, also `judge`'s when a caller names none
    assert room.judge(measured(1, 0.0, disk_free_mib=edge - 1), cpus=4, load_max=0.85).result == "disk"
    assert room.judge(measured(1, 0.0, disk_free_mib=edge), cpus=4, load_max=0.85).fits is True
    # the minimum is a setting (`VM_DISK_FREE_MIN_MIB`)
    assert room.judge(measured(1, 0.0, disk_free_mib=edge), cpus=4, load_max=0.85, disk_min_mib=edge + 1).disk_low
    # a VM full by RAM is `full`, not `disk`; an unmeasured one is `unmeasured`
    assert room.judge(measured(7.5, 0.0), cpus=4, load_max=0.85).result == "full"
    assert room.UNMEASURED.result == "unmeasured"


def test_the_checker_uses_the_configured_minimum() -> None:
    logs: list[tuple[str, dict[str, Any]]] = []

    async def client(_row: Any) -> Client:
        return Client(GUEST_ANSWER)  # 15 GiB free

    async def tasks_of(_row: Any) -> dict[str, str]:
        return {}

    env = SimpleNamespace(client=client, log=lambda n, f: logs.append((n, f)))
    check = room.checker(env, load_max=0.85, tasks_of=tasks_of, disk_min_mib=16 * 1024)
    found = asyncio.run(check(ROW))
    assert (found.fits, found.result) == (False, "disk")
    assert logs[0][1]["disk"] == "low"
