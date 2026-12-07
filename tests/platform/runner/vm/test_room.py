"""Room for one more session on a running workgroup VM, measured on the VM (`vm.room`; no fixed number of sessions
per VM and no fixed need per session: the measured use of its sessions decides)."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.config import VM_DISK_FREE_MIN_MIB_DEFAULT
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError
from agent_runner.metrics.memory import VmMemory
from agent_runner.metrics.parsers import GuestMetrics, GuestSession
from agent_runner.vm import room

MIB = 1024 * 1024
GIB = 1024 * MIB
ROW: Any = SimpleNamespace(id="vm-0000000a", cpus=4)


MB = 1000 * 1000


FREE_MIB = 15 * 1024
"""The free disk of `measured` VMs: 15 GiB of 20, far above `VM_DISK_FREE_MIN_MIB`."""


def measured(
    used_gib: float,
    load1: float,
    sessions: dict[str, int] | list[int] | None = None,
    *,
    total_gib: float = 8,
    pressure: tuple[float, float] | None = None,
    swap_used_mib: int | None = None,
    disk_free_mib: int = FREE_MIB,
) -> GuestMetrics:
    """A guest answer: `pressure` is `(some avg60, full avg60)` in percent (None: an older guest without PSI),
    `swap_used_mib` the swap in use (None: not reported), `disk_free_mib` the free space of its 20 GiB root file
    system."""
    found = sessions or {}
    pairs = list(found.items()) if isinstance(found, dict) else [("working", memory) for memory in found]
    listed = tuple(
        GuestSession(f"0193000a-0000-7000-8000-0000000000{index:02d}", state, {"mem_current_bytes": memory})
        for index, (state, memory) in enumerate(pairs)
    )
    total, used = int(total_gib * GIB), int(used_gib * GIB)
    some, full = pressure if pressure is not None else (None, None)
    memory = VmMemory(
        total_bytes=total,
        available_bytes=max(total - used, 0),
        psi_some_avg10=some,
        psi_some_avg60=some,
        psi_full_avg10=full,
        psi_full_avg60=full,
        swap_used_bytes=None if swap_used_mib is None else swap_used_mib * MIB,
    )
    vm = {
        "mem_total_bytes": total,
        "mem_used_bytes": used,
        "disk_total_bytes": 20 * GIB,
        "disk_used_bytes": 20 * GIB - disk_free_mib * MIB,
    }
    return GuestMetrics(vm, load1, listed, memory)


def test_one_more_session_fits_while_the_vms_ram_and_cpu_last() -> None:
    # no measured session yet: only the reserve stays available (2 GiB of 8 GiB, ADR-364 addendum 1)
    found = room.judge(measured(2, 1.0), cpus=4, load_max=0.85)
    assert found == room.Room(True, 6 * 1024, 0, 0.25, 0.25, 0, 2048, disk_free_mib=FREE_MIB)
    # the largest task that has not ended is what one more needs (no fixed number); without known tasks every session
    # is a task of its own; its CPU share is the load per open session (1.0 / 2) times its sessions
    busy = measured(4, 1.0, {"working": 2 * GIB, "idle": 1 * GIB, "stopped": 3 * GIB})
    found = room.judge(busy, cpus=4, load_max=0.85)
    assert found == room.Room(True, 4 * 1024, 2048, 0.25, 0.375, 0, 2048, disk_free_mib=FREE_MIB)
    # 3 GiB available, 2 GiB needed: 1 GiB would be left, less than the reserve
    assert room.judge(measured(5, 1.0, {"working": 2 * GIB}), cpus=4, load_max=0.85).fits is False
    # 1.5 GiB free, 2 GiB needed: no more session on this VM
    assert room.judge(measured(6.5, 1.0, {"working": 2 * GIB}), cpus=4, load_max=0.85).fits is False
    assert room.judge(measured(2, 3.6), cpus=4, load_max=0.85).fits is False  # 90 % load per vCPU
    assert room.judge(measured(9, 0.0), cpus=0, load_max=0.85).available_mib == 0


def test_a_new_task_keeps_the_reserve_for_the_subagents_of_the_tasks_there() -> None:
    """HOT-32: new subagents prefer the VM of their task and are never refused, so the room is kept when a new task is
    placed - one more task as large as the largest one there, its subagents included, must still fit."""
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
    split = room.judge(measured(3, 2.0, [GIB, GIB, GIB, 2 * GIB]), cpus=4, load_max=0.85, tasks=two)
    assert (split.fits, split.need_mib, split.fields()["after_pct"]) == (True, 3072, 75)


def test_a_session_the_guest_does_not_report_yet_holds_one_more_largest_task() -> None:
    """Review of HOT-32: a session booked on the VM but not started by its guest yet uses nothing measurable; it holds
    the size of the largest task, at least `PENDING_MIB` and `PENDING_LOAD`, so a burst does not fill one VM."""
    reported = "0193000a-0000-7000-8000-000000000000"
    starting = ["0193000a-0000-7000-8000-0000000000aa", "0193000a-0000-7000-8000-0000000000bb"]
    vm = measured(4, 1.0, [GIB])  # 4 GiB available, one task of 1 GiB
    alone = room.judge(vm, cpus=4, load_max=0.85, tasks={reported: "a"})
    assert alone == room.Room(True, 4096, 1024, 0.25, 0.5, 0, 2048, disk_free_mib=FREE_MIB)
    one = room.judge(vm, cpus=4, load_max=0.85, tasks={reported: "a", starting[0]: "b"})
    assert one == room.Room(True, 3072, 1024, 0.5, 0.75, 1, 2048, disk_free_mib=FREE_MIB)
    assert one.fields()["pending"] == 1
    # two starting hold 2 GiB: the next 1 GiB would leave 1 GiB, less than the reserve of 2 GiB (and 100 % load)
    two = room.judge(vm, cpus=4, load_max=0.85, tasks={reported: "a", starting[0]: "b", starting[1]: "c"})
    assert (two.fits, two.available_mib, two.pending) == (False, 2048, 2)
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
    session the VM keeps its reserve of 2 GiB up to about 11 sessions (13-15 before the reserve, which left the guest
    0.8 GiB) - then the next session goes to a further VM of the workgroup (the existing order), the VM does not
    grow."""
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
    assert 10 <= max(fitting) + 1 <= 12  # the last VM state that still takes one more, plus that one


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

    env = SimpleNamespace(
        client=client, settings=SimpleNamespace(cpus=16), log=lambda n, f: logs.append((n, f)), held={}, clock=lambda: 0
    )
    check = room.checker(env, load_max=0.85, tasks_of=tasks_of, disk_min_mib=VM_DISK_FREE_MIN_MIB_DEFAULT)
    found = asyncio.run(check(ROW))
    assert (found.fits, found.measured) == (True, True)
    assert asyncio.run(check(ROW)) == room.Room(False)  # not measured: no room
    assert not room.Room(False).measured
    assert logs == [
        # the VM's own 4 vCPUs, not the 16 of a new VM: 0.5 / 4
        ("vm.session_room", {"vm_id": "vm-0000000a", "fits": "yes", "available_mib": 6144, "need_mib": 0,
                             "load_pct": 12, "reserve_mib": 2048, "after_pct": 12, "disk_free_mib": FREE_MIB}),
        ("vm.session_room", {"vm_id": "vm-0000000a", "fits": "unknown"}),
    ]  # fmt: skip


def test_a_placed_resume_holds_room_until_its_guest_runs_it() -> None:
    """Review of ADR-364 addendum 1: concurrent resumes all saw the same room. A resume placed on a VM (`VmEnv.held`)
    holds one more largest task there until its guest reports it in a state other than `suspended` (its memory is
    measured then) or `HOLD_S` passed; the held room counts as `pending`."""
    sid = "0193000a-0000-7000-8000-000000000000"
    now = [1000.0]
    env = SimpleNamespace(held={"vm-0000000a": {sid: 1000.0, "gone": 1000.0 - room.HOLD_S}}, clock=lambda: now[0])
    suspended = measured(4, 1.0, {"suspended": 0})
    assert room.held(env, "vm-0000000a", suspended) == 1  # the old one expired, the suspended one holds
    with_hold = room.judge(suspended, cpus=4, load_max=0.85, held=1)
    assert (with_hold.pending, with_hold.available_mib) == (1, 4 * 1024 - 512)
    assert room.held(env, "vm-0000000b", suspended) == 0
    running = measured(4, 1.0, {"working": GIB})
    assert room.held(env, "vm-0000000a", running) == 0  # its guest runs it now
    assert env.held == {}
    env.held = {"vm-0000000a": {sid: 1000.0}}
    now[0] += room.HOLD_S
    assert room.held(env, "vm-0000000a", suspended) == 0


def test_a_session_that_has_not_loaded_its_agent_yet_holds_its_room() -> None:
    """Fifth review of ADR-364 addendum 1: the guest reports a starting session from `sandbox_ready` on, before its
    agent's unit uses memory. Reported in a start state below `PENDING_MIB` it still holds its room (`pending`); once it
    uses that much, or works, its measured memory counts instead."""
    loading = measured(4, 1.0, {"sandbox_ready": 0, "agent_starting": 100 * MIB})
    judged = room.judge(loading, cpus=4, load_max=0.85)
    assert (judged.pending, judged.available_mib) == (2, 4 * 1024 - 2 * 512)
    loaded = measured(4, 1.0, {"agent_starting": 600 * MIB, "working": 100 * MIB})
    assert room.judge(loaded, cpus=4, load_max=0.85).pending == 0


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
        "reserve_mib": 2048,
        "after_pct": 117,
        "disk_free_mib": FREE_MIB,
    }
    assert found.result == "full"
    # the same use in a VM of 16 vCPUs: 27 % per vCPU, and that VM's RAM decides
    assert room.judge(measured(5, 4.3, [450 * MB] * 11), cpus=16, load_max=0.85).fits is True


PLACED_2026_12_01 = [2983, 2782, 2383, 2093, 1899, 1839]
"""`available_mib` of the VM of 2026-12-01 at the placements that filled it (`reason=preferred fits=yes`), with a
largest task of `need_mib` 986; afterwards it had 1.0 of 7.7 GiB available and memory pressure."""


def test_the_reserve_rule_would_have_kept_the_vm_of_2026_12_01_out_of_pressure() -> None:
    """ADR-364 addendum 1: after a placement the larger of 25 % and 2 GiB stays available. The VM that ran into
    pressure took six more sessions at 1.8-2.9 GiB available; with the reserve it takes none of them."""
    total = 7.7
    for available in PLACED_2026_12_01:
        vm = measured(total - available / 1024, 1.0, [986 * MIB], total_gib=total)
        found = room.judge(vm, cpus=12, load_max=0.85)
        assert (found.fits, found.need_mib, found.reserve_mib) == (False, 986, 2048)
    # with 3.1 GiB available the same task still fits and leaves the reserve
    assert room.judge(measured(total - 3.1, 1.0, [986 * MIB], total_gib=total), cpus=12, load_max=0.85).fits is True


def test_the_reserve_is_a_quarter_of_a_larger_vm() -> None:
    """The larger of `RESERVE_FRACTION` of the RAM and `RESERVE_MIB`: 2 GiB up to 8 GiB of RAM, 8 GiB of 32 GiB."""
    assert room.reserve_bytes(4 * GIB) == 2 * GIB
    assert room.reserve_bytes(8 * GIB) == 2 * GIB
    assert room.reserve_bytes(32 * GIB) == 8 * GIB
    large = room.judge(measured(22, 1.0, [GIB], total_gib=32), cpus=16, load_max=0.85)  # 10 GiB available
    assert (large.fits, large.reserve_mib) == (True, 8192)
    assert room.judge(measured(24, 1.0, [GIB], total_gib=32), cpus=16, load_max=0.85).fits is False  # 8 - 1 < 8


@pytest.mark.parametrize(
    ("pressure", "fits"),
    [
        (None, True),  # an older guest without PSI: the memory alone decides
        ((0.0, 0.0), True),  # a VM with room shows no pressure
        ((0.1, 0.0), True),  # at the bound
        ((0.13, 0.0), False),  # the VM at the limit of 2026-12-01
        ((0.0, 0.01), False),  # every task stalled at times: never a new session there
    ],
)
def test_a_vm_under_memory_pressure_takes_no_new_session(pressure: tuple[float, float] | None, fits: bool) -> None:
    """PSI of the guest (`/proc/pressure/memory`): pressure means its tasks already wait for memory, whatever the
    numbers say. The log names it (`pressure_pct`)."""
    found = room.judge(measured(2, 1.0, pressure=pressure), cpus=4, load_max=0.85)
    assert found.fits is fits
    assert found.fields().get("pressure_pct") == (None if pressure is None else f"{pressure[0]:.2f}")


def test_a_partial_set_of_pressure_values_is_no_reading() -> None:
    """Only all four PSI values (`some`/`full`, `avg10`/`avg60`) are a reading; part of them counts as no PSI, like an
    older guest: the memory alone decides and the log names no pressure."""
    full = measured(2, 1.0, pressure=(5.0, 1.0))
    memory = full.memory
    assert memory is not None
    for partial_memory in (
        replace(memory, psi_some_avg10=None),
        replace(memory, psi_some_avg60=None),
        replace(memory, psi_full_avg10=None),
        replace(memory, psi_full_avg60=None),
    ):
        judged = room.judge(replace(full, memory=partial_memory), cpus=4, load_max=0.85)
        assert (judged.fits, judged.stalled, judged.pressure) == (True, False, None), partial_memory
        assert "pressure_pct" not in judged.fields()
    assert room.judge(full, cpus=4, load_max=0.85).fits is False


def test_a_guest_without_a_memory_section_is_judged_by_its_ram_alone() -> None:
    """An older guest sends no memory section (no PSI, no swap): no pressure, no stall, and the RAM decides."""
    bare = replace(measured(2, 1.0), memory=None)
    assert room.psi(bare) is None
    judged = room.judge(bare, cpus=4, load_max=0.85)
    assert (judged.fits, judged.stalled, judged.pressure) == (True, False, None)
    assert room.judge(replace(measured(6.5, 1.0, [2 * GIB]), memory=None), cpus=4, load_max=0.85).fits is False


@pytest.mark.parametrize(
    ("swap_used_mib", "fits"),
    [
        (None, True),  # an older guest without swap values: the memory alone decides
        (0, True),
        (256, True),  # at the bound: a little stays from an earlier peak
        (257, False),  # part of the work sits in swap: no new task, whatever `MemAvailable` says
    ],
)
def test_a_vm_using_its_swap_takes_no_new_task(swap_used_mib: int | None, fits: bool) -> None:
    """Review of ADR-364 addendum 1: background reclaim moves cold pages to zram without stalls, so PSI stays low and
    `MemAvailable` rises while part of the work sits in swap - swap is a net, not room (`SWAP_USED_MIB`). Those pages
    stay until their process ends, so swap bars new tasks only: a resume of a task there ignores it."""
    found = measured(2, 1.0, pressure=(0.0, 0.0), swap_used_mib=swap_used_mib)
    judged = room.judge(found, cpus=4, load_max=0.85)
    assert judged.fits is fits
    assert judged.takes_resume() is True


def test_a_resume_tied_to_its_vm_needs_room_for_itself_only() -> None:
    """Review of ADR-364 addendum 1 point 7: a task's three subagents use 3.5 GiB of an 8 GiB VM with 3.5 GiB left. A
    new task does not fit (3.5 - 3.5 leaves less than the 2 GiB reserve), but the resume of that task's main session
    needs room for itself only (`PENDING_MIB` above the reserve) - judging it like a new task would count its own task
    twice and keep it from its own subagents until the watchdog ends it. Pressure keeps it out; so does no
    measurement."""
    ids = [f"0193000a-0000-7000-8000-0000000000{index:02d}" for index in range(3)]
    busy = measured(4.5, 1.0, [int(3.5 * GIB / 3)] * 3)
    judged = room.judge(busy, cpus=4, load_max=0.85, tasks=dict.fromkeys(ids, "task-a"))
    assert (judged.fits, judged.takes_resume()) == (False, True)
    tight = room.judge(measured(5.6, 1.0, [GIB]), cpus=4, load_max=0.85)  # 2.4 GiB: 2.4 - 0.5 < 2
    assert tight.takes_resume() is False
    stalled = room.judge(measured(2, 1.0, [GIB], pressure=(0.5, 0.0)), cpus=4, load_max=0.85)
    assert (stalled.stalled, stalled.takes_resume()) == (True, False)
    assert room.UNMEASURED.takes_resume() is False


def test_a_vm_whose_disk_is_short_has_no_room_whatever_its_ram_and_load() -> None:
    """ADR-539, the incident of 2026-12-03: a VM whose root file system was full (0 bytes free) kept taking sessions,
    because only RAM and load were measured, and each failed `sandbox_failed`. Below `VM_DISK_FREE_MIN_MIB` free a VM
    has no room; at the minimum it has."""
    idle = room.judge(measured(1, 0.0, disk_free_mib=0), cpus=4, load_max=0.85)
    assert (idle.fits, idle.disk_low, idle.result) == (False, True, "disk")
    assert idle.takes_resume() is False  # a resume tied to it waits as well: its sandbox could not start there
    assert idle.fields() == {
        "fits": "no",
        "available_mib": 7168,
        "need_mib": 0,
        "load_pct": 0,
        "reserve_mib": 2048,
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

    env = SimpleNamespace(client=client, log=lambda n, f: logs.append((n, f)), held={}, clock=lambda: 0)
    check = room.checker(env, load_max=0.85, tasks_of=tasks_of, disk_min_mib=16 * 1024)
    found = asyncio.run(check(ROW))
    assert (found.fits, found.result) == (False, "disk")
    assert logs[0][1]["disk"] == "low"
