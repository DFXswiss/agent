"""U-RUN-metrics (memory inside a VM, 08-monitoring.md section 1.1): the values of `/proc/meminfo`,
`/proc/pressure/memory` and `/proc/vmstat`, the light (enough reserve, tight, at the limit) from the placement's
reserve, the alarms, the OOM window and the alert line on a change."""

from __future__ import annotations

import pytest

from agent_runner.metrics import memory
from agent_runner.metrics.memory import MIB, VmMemory, judge, parse_proc

GIB = 1024 * MIB
TOTAL = 8 * GIB
MEMINFO = (
    "MemTotal:        8126464 kB\n"
    "MemFree:          104857 kB\n"
    "MemAvailable:    1048576 kB\n"
    "Buffers:           12345 kB\n"
    "SwapTotal:             0 kB\n"
)
PRESSURE = "some avg10=0.42 avg60=0.13 avg300=0.05 total=123456\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=789\n"
VMSTAT = "nr_free_pages 26214\noom_kill 2\npgfault 999\n"


def test_the_proc_files_of_a_vm() -> None:
    """The case of 2026-12-01: 1.0 of 7.7 GiB available, 0.1 GiB free, no swap, some pressure."""
    found = parse_proc(MEMINFO + PRESSURE + VMSTAT)
    assert found == VmMemory(
        total_bytes=8126464 * 1024,
        available_bytes=1048576 * 1024,
        free_bytes=104857 * 1024,
        swap_total_bytes=0,
        psi_some_avg10=0.42,
        psi_some_avg60=0.13,
        psi_full_avg10=0.0,
        psi_full_avg60=0.0,
        oom_kills=2,
    )
    # a kernel without PSI and without the OOM counter: the rest still counts
    bare = parse_proc("MemTotal: 100 kB\nMemAvailable: 200 kB\nnot a line\nsome avg10=x\n")
    assert bare == VmMemory(total_bytes=100 * 1024, available_bytes=100 * 1024)
    # values a work VM's root could fake are kept inside the contract (PSI 0-100, counts up to 2^53-1)
    forged = parse_proc(
        f"MemTotal: {2**60} kB\nMemAvailable: 1 kB\nsome avg10=900.0 avg60=150.5 avg300=0 total=1\noom_kill {2**64}\n"
    )
    assert forged is not None
    assert (forged.total_bytes, forged.oom_kills) == (memory.MAX_COUNT, memory.MAX_COUNT)
    assert (forged.psi_some_avg10, forged.psi_some_avg60) == (100.0, 100.0)
    # numbers longer than int() takes (4300 digits) and digits int() refuses never stop the round
    huge = "9" * 5000
    flood = parse_proc(
        f"MemTotal: {huge} kB\nMemAvailable: {huge} kB\nsome avg10={huge} avg60=1 avg300=0 total=1\noom_kill {huge}\n"
    )
    assert flood is not None
    assert (flood.total_bytes, flood.available_bytes, flood.oom_kills) == (memory.MAX_COUNT,) * 3
    assert flood.psi_some_avg10 == 100.0
    # a forged tiny pressure (the hub's `real` column refuses 1e-50) is rounded to 4 decimals: 0.0
    tiny = "0." + "0" * 49 + "1"
    small = parse_proc(f"MemTotal: 100 kB\nMemAvailable: 1 kB\nfull avg10={tiny} avg60=0.123456 avg300=0 total=1\n")
    assert small is not None
    assert (small.psi_full_avg10, small.psi_full_avg60) == (0.0, 0.1235)
    assert parse_proc("MemTotal: 100 kB\nMemAvailable: ²² kB\noom_kill ²\n") is None
    assert parse_proc("MemTotal: 100 kB\n") is None
    assert parse_proc("MemAvailable: 100 kB\n") is None


def vm(available_gib: float, **values: float | int | None) -> VmMemory:
    return VmMemory(total_bytes=TOTAL, available_bytes=int(available_gib * GIB), **values)  # type: ignore[arg-type]


def test_the_reserve_is_the_placements() -> None:
    assert memory.reserve_bytes(TOTAL) == memory.reserve_mib(8192) * MIB == 820 * MIB
    assert memory.reserve_mib(0) == 0


@pytest.mark.parametrize(
    ("memory_in", "oom", "state", "alarms"),
    [
        (vm(5.0), False, "ok", ()),
        (vm(5.0, psi_some_avg60=0.0, psi_full_avg60=0.0), False, "ok", ()),
        (vm(1.5), False, "tight", ()),  # below twice the reserve: tight, no alarm
        (vm(5.0, psi_some_avg60=0.13), False, "tight", ()),  # some pressure: page-cache reclaim, no alarm
        (vm(5.0, psi_some_avg60=40.0), False, "tight", ()),
        (vm(0.5), False, "full", ("reserve",)),
        (vm(5.0, psi_some_avg60=0.5, psi_full_avg60=0.5), False, "full", ("pressure",)),
        (vm(5.0), True, "full", ("oom",)),
        (vm(0.5, psi_full_avg60=2.0), True, "full", ("reserve", "pressure", "oom")),
    ],
)
def test_the_light(memory_in: VmMemory, oom: bool, state: str, alarms: tuple[str, ...]) -> None:
    found = judge(memory_in, oom)
    assert (found.state, found.alarms, found.reserve_bytes) == (state, alarms, 820 * MIB)


def test_the_oom_window() -> None:
    now = [0.0]
    tracker = memory.OomTracker(lambda: now[0])
    assert tracker.recent("vm-1", 3) is False  # the first reading is the baseline
    assert tracker.recent("vm-1", None) is False
    now[0] = 10
    assert tracker.recent("vm-1", 4) is True
    now[0] = 10 + memory.OOM_WINDOW_S - 1
    assert tracker.recent("vm-1", 4) is True
    now[0] = 10 + memory.OOM_WINDOW_S
    assert tracker.recent("vm-1", 4) is False
    assert tracker.recent("vm-1", 0) is False  # a reboot: a new baseline
    tracker.forget(set())
    assert (tracker.counts, tracker.rose_at) == ({}, {})


def test_the_watch_logs_an_alarm_once_and_the_recovery() -> None:
    lines: list[str] = []
    watch = memory.Watch(lambda: 0.0, lines.append)
    assert watch.judge("vm-1", None) is None
    assert watch.judge("vm-1", vm(5.0)) is not None
    assert lines == []
    watch.judge("vm-1", vm(0.5, psi_full_avg60=0.2, oom_kills=0))
    watch.judge("vm-1", vm(0.4, psi_full_avg60=0.3, oom_kills=0))  # the same alarms: no new line
    assert lines == [
        "alert vm_memory vm_id=vm-1 state=full alarms=reserve,pressure available_mib=512 reserve_mib=820"
        " psi_some_avg60=None psi_full_avg60=0.2 oom_kills=0"
    ]
    watch.judge("vm-1", vm(0.4))  # one alarm less: a new line
    assert lines[-1].startswith("alert vm_memory vm_id=vm-1 state=full alarms=reserve ")
    watch.judge("vm-1", vm(1.5))  # tight, no alarm: back
    assert lines[-1] == "metrics vm_memory_ok vm_id=vm-1 available_mib=1536"
    watch.judge("vm-1", vm(5.0))
    assert len(lines) == 3
    watch.forget(set())
    assert watch.alarmed == {}
