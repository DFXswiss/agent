"""U-RUN-metrics CPU of the device between two rounds (08-monitoring.md section 1, HOST-CPU-SPLIT): the mean over the
whole time from the kernel's tick counters, and the cores of the VM processes and of the platform's own, with the
rounds that have no figure."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Mapping
from dataclasses import replace
from types import SimpleNamespace

import pytest

from agent_runner.metrics import device, hostcpu, probes
from agent_runner.metrics.hostcpu import HostCpu, Reading, Values
from agent_runner.metrics.parsers import Process, ProcessStat, parse_processes
from agent_runner.vm.hostload import MACH_WRAP, CpuTicks

from .conftest import FakeRun, tools

CORES = 18
HZ = 100
ROUND_S = 15
VZ = (
    "/System/Library/Frameworks/Virtualization.framework/Versions/A/XPCServices/"
    "com.apple.Virtualization.VirtualMachine.xpc/Contents/MacOS/com.apple.Virtualization.VirtualMachine"
)
AGENT = "/opt/example/bin/limactl"
MUX = "ssh: /lima/one/ssh.sock [mux]"
POSTGRES = "/opt/example/bin/postgres"


def process(command: str, cpu: float, *, age: int = 100, parent: int = 1) -> Process:
    return Process(parent, ProcessStat(0.0, 0, age), cpu, command)


STORE = {50: process(POSTGRES, 20.0), 51: process("postgres: runner store [local] idle", 4.0, parent=50)}
"""The runner's PostgreSQL and the server process of the daemon's connection (the `backend` of every reading below)."""


def reading(
    clock: float,
    table: Mapping[int, Process] | None,
    *,
    ticks: CpuTicks | None = None,
    usage: float = 0.0,
    backend: int | None = 51,
    started: float | None = None,
) -> Reading:
    return Reading(clock if started is None else started, clock, ticks, usage, CORES, table, backend)


def between(before: Reading, now: Reading, usage: float = 0.0) -> Values:
    """The values of the second of two rounds."""
    host = HostCpu(lambda: usage)
    host.measure(before)
    return host.measure(now)


# -- the whole device ---------------------------------------------------------------------------------------------


def ticks_of(busy_cores: list[float]) -> list[CpuTicks]:
    """The counters at each full second of a host of `CORES` cores that had `busy_cores` busy in each second."""
    found = [CpuTicks(idle=5000, total=90000, wrap=MACH_WRAP)]
    for busy in busy_cores:
        last = found[-1]
        found.append(replace(last, idle=last.idle + round((CORES - busy) * HZ), total=last.total + CORES * HZ))
    return found


def test_the_device_cpu_is_the_mean_of_the_round_not_its_first_second(fake_run: FakeRun) -> None:
    """15 s on 18 cores with a mean of 4.65: the probes of the round fall into its first second, which has 6.6 cores.
    The former sample of one second reported that burst for the whole round."""
    burst = 6.6
    rest = (4.65 * ROUND_S - burst) / (ROUND_S - 1)
    ticks = ticks_of([burst] + [rest] * (ROUND_S - 1))
    first_second = between(reading(0, None, ticks=ticks[0]), reading(1, None, ticks=ticks[1])).busy
    assert first_second is not None
    assert first_second * CORES == pytest.approx(6.6)

    fake_run.answers["sysctl"] = (0, f"34359738368\n{CORES}\n{{ sec = 1795218247, usec = 0 }} Sat Nov 21 2026\n")
    host = HostCpu(lambda: 0.0)
    use = tools(fake_run, statvfs=lambda _p: SimpleNamespace(f_frsize=1, f_bsize=1, f_blocks=9, f_bavail=3))

    async def round_of(clock: float, found: CpuTicks) -> device.DeviceValues:
        values = host.measure(reading(clock, None, ticks=found))
        return await device.sample(use, {"LIMA_HOME": "/"}, 1795218300.0, values)

    first = asyncio.run(round_of(0, ticks[0]))
    second = asyncio.run(round_of(ROUND_S, ticks[-1]))
    assert (first.cpu_ratio, first.ok) == (None, True)  # no round before: no figure, and no failed probe
    assert second.cpu_ratio == pytest.approx(4.65, abs=0.005)


def test_a_round_without_a_usable_pair_of_counters_has_no_figure() -> None:
    before = CpuTicks(idle=1000, total=4000)
    later = CpuTicks(idle=1600, total=5000)
    host = HostCpu(lambda: 0.0)
    assert host.measure(reading(0, None, ticks=before)) == Values(None, None, None, True)
    assert host.measure(reading(15, None, ticks=later)).busy == 0.4
    assert host.measure(reading(30, None, ticks=later)).busy is None  # the counters did not move
    assert host.measure(reading(45, None, ticks=before)).busy is None  # they went backwards
    assert host.measure(reading(60, None, ticks=later)).busy == 0.4  # and count again from there
    assert host.measure(reading(75, None, ticks=None)) == hostcpu.UNREAD
    assert host.measure(reading(90, None, ticks=later)) == Values(None, None, None, True)


def test_counters_that_wrap_still_give_the_mean() -> None:
    before = CpuTicks(idle=MACH_WRAP - 100, total=MACH_WRAP - 400, wrap=MACH_WRAP)
    after = CpuTicks(idle=150, total=600, wrap=MACH_WRAP)
    assert between(reading(0, None, ticks=before), reading(15, None, ticks=after)).busy == 0.75


# -- who used it --------------------------------------------------------------------------------------------------


def test_the_split_adds_the_time_of_each_process_since_the_round_before() -> None:
    before = {
        **STORE,
        10: process(VZ, 1000.0),
        11: process(VZ, 500.0),
        20: process(AGENT, 30.0),
        21: process(MUX, 2.0),
        90: process("/usr/libexec/other", 70.0),
    }
    now = {
        50: process(POSTGRES, 20.5, age=110),
        51: process("postgres: runner store [local] idle", 5.0, age=110, parent=50),
        10: process(VZ, 1020.0, age=110),  # 20 s; 11 is gone and adds nothing
        12: process(VZ, 3.0, age=5),  # new: its whole time
        20: process(AGENT, 31.0, age=110),
        21: process(MUX, 2.5, age=110),
        90: process("/usr/libexec/other", 99.0, age=110),  # neither: part of the rest
    }
    found = between(reading(0, before, usage=100.0), reading(10, now, usage=104.0))
    assert found.vms == 2.3
    # the daemon and what it reaped 4 s, the host agent 1 s, the ssh master 0.5 s, PostgreSQL 0.5 s and 1 s
    assert found.platform == 0.7


def test_a_reused_pid_counts_as_new_and_a_changed_title_or_parent_does_not() -> None:
    before = {
        **STORE,
        10: process(VZ, 50.0),
        20: process(AGENT, 60.0, parent=7),  # its starter still waits for it
        21: process("ssh", 40.0, parent=20),
    }
    now = {
        **STORE,
        10: process(VZ, 2.0, age=3),  # less time than before: another process
        20: process(AGENT, 62.0, age=110),  # the same one, launchd's child since its starter ended
        21: process(MUX, 41.0, age=110),  # the same one under the title of a connection master
    }
    found = between(reading(0, before), reading(10, now))
    assert (found.vms, found.platform) == (0.2, 0.3)


def test_a_wall_clock_set_back_makes_no_process_new() -> None:
    """The age of every process shrinks when the wall clock is set back; the times of a day stay what they were."""
    day = 86400.0
    before = {
        50: process(POSTGRES, day, age=9000),
        51: process("postgres: runner", 5.0, age=9000, parent=50),
        10: process(VZ, 3 * day, age=9000),
        11: process(VZ, 2 * day, age=3),
        20: process(AGENT, day, age=9000),
    }
    now = {
        pid: replace(found, stat=ProcessStat(0.0, 0, 0), cpu_seconds=(found.cpu_seconds or 0) + 5)
        for pid, found in before.items()
    }
    found = between(reading(0, before), reading(10, now))
    assert (found.vms, found.platform) == (1.0, 1.5)


def test_a_process_without_a_time_in_one_of_the_rounds_adds_nothing() -> None:
    def unread(command: str) -> Process:
        return Process(1, None, None, command)

    host = HostCpu(lambda: 0.0)
    host.measure(reading(0, {**STORE, 10: process(VZ, 900.0), 11: unread(VZ), 20: unread(AGENT)}))
    second = host.measure(
        reading(10, {**STORE, 10: process(VZ, 910.0), 11: process(VZ, 70.0), 20: process(AGENT, 80.0)})
    )
    assert (second.vms, second.platform) == (1.0, 0.0)  # never the 70 s and 80 s of their lives
    third = host.measure(reading(20, {**STORE, 10: unread(VZ), 11: process(VZ, 75.0), 20: process(AGENT, 81.0)}))
    assert (third.vms, third.platform) == (0.5, 0.1)


def test_a_part_above_what_all_cores_can_give_is_not_measured() -> None:
    """18 cores for 10 s are 180 s: a new PID with more did not use it in this round, and the part is no figure."""
    before = {**STORE, 20: process(AGENT, 1.0)}
    full = between(reading(0, before), reading(10, {**before, 10: process(VZ, 180.0)}))
    assert (full.vms, full.platform) == (18.0, 0.0)
    over = between(reading(0, before), reading(10, {**before, 10: process(VZ, 180.5)}))
    assert (over.vms, over.platform) == (None, 0.0)  # the other part is still one
    helper = between(reading(0, before), reading(10, {**before, 21: process(MUX, 181.0), 10: process(VZ, 1.0)}))
    assert (helper.vms, helper.platform) == (0.1, None)
    reaped = between(reading(0, before, usage=1.0), reading(10, before, usage=182.0))
    assert (reaped.vms, reaped.platform) == (0.0, None)
    # the two tables may lie apart by the time the sources took: a busy host is no fault, and never above its cores
    slow = between(reading(0, before, started=-1), reading(10, {**before, 10: process(VZ, 185.0)}))
    assert slow.vms == 18.0


def test_a_helper_the_daemon_reaped_counts_once() -> None:
    """A probe the daemon started is in `getrusage` after its end; while it runs, its row in `ps` is no part."""
    helper = {**STORE, 30: process("/usr/sbin/lsof", 2.0, parent=7), 31: process(AGENT, 9.0, parent=7)}
    host = HostCpu(lambda: 0.0)
    host.measure(reading(0, STORE, usage=10.0))
    assert host.measure(reading(10, helper, usage=10.0)).platform == 0.0
    assert host.measure(reading(20, STORE, usage=12.0)).platform == 0.2


@pytest.mark.parametrize(
    ("before", "now"), [(None, STORE), (STORE, None)], ids=["in the round before", "in this round"]
)
def test_a_failed_process_table_gives_no_split(
    before: Mapping[int, Process] | None, now: Mapping[int, Process] | None
) -> None:
    found = between(reading(0, before), reading(10, now))
    assert (found.vms, found.platform) == (None, None)


def test_an_unknown_part_of_the_platform_gives_no_platform_figure_and_keeps_the_vms() -> None:
    before = {**STORE, 10: process(VZ, 10.0)}
    now = {**STORE, 10: process(VZ, 20.0, age=110)}
    for backend in (None, 77, 10):  # no connection, a server process of another host, no child of a PostgreSQL
        found = between(reading(0, before), reading(10, now, backend=backend))
        assert (found.vms, found.platform) == (1.0, None)
    backwards = between(reading(0, before, usage=9.0), reading(10, now, usage=8.0))
    assert (backwards.vms, backwards.platform) == (1.0, None)
    still = between(reading(5, before), reading(5, now))  # no time passed
    assert (still.vms, still.platform) == (None, None)


def test_which_processes_count_as_what() -> None:
    table = {
        1: process("/sbin/launchd", 1.0),
        2: process(VZ, 1.0),
        3: process("com.apple.Virtualization.VirtualMachine", 1.0),
        4: process("com.apple.Virtualization.VirtualMachine.other", 1.0),
        5: process(AGENT, 1.0),
        6: process("limactl", 1.0),
        7: process(AGENT, 1.0, parent=99),  # a call of the daemon: in `getrusage` once it ended
        8: process(MUX, 1.0),
        9: process("ssh: /home/example/.ssh/other [mux]", 1.0),
        11: process("/usr/bin/ssh", 1.0),
        12: process("/usr/bin/ssh", 1.0, parent=99),
        13: process("/usr/sbin/sshd", 1.0),
        60: process("/opt/other/postgres", 1.0),  # another PostgreSQL of the host
        **STORE,
    }
    assert hostcpu.vm_pids(table) == {2, 3}
    assert hostcpu.platform_pids(table, 51) == {5, 6, 8, 11, 50, 51}


def test_ps_is_asked_for_commands_and_never_for_arguments() -> None:
    assert hostcpu.PS_ARGV[-1].split(",")[-1] == "comm="
    assert not {"args", "command"} & {name.rstrip("=") for name in hostcpu.PS_ARGV[-1].split(",")}


def test_a_process_name_of_any_bytes_leaves_the_table_whole() -> None:
    """Through the real start of a probe: a byte that is no UTF-8 and the characters `str.splitlines` ends a line at."""
    rows = f"  10 1 37.5 1383216 01-02:04:42 93:12.50 {VZ}\n".encode()
    rows += b"  11 1 0.0 12 00:05 0:01.00 \xff\xfe\x80 name\n  12 1 0.0 12 00:05 0:02.00 a\x0b\x1c\xe2\x80\xa8b\n"
    script = f"import sys; sys.stdout.buffer.write({rows!r})"
    table = asyncio.run(probes.probe(probes.Tools(), [sys.executable, "-c", script], parse_processes))
    assert table is not None
    assert (set(table), hostcpu.vm_pids(table)) == ({10, 11, 12}, {10})
    assert table[10].cpu_seconds == 93 * 60 + 12.5
    assert table[11].command == "\ufffd\ufffd\ufffd name"


def test_the_usage_of_this_process_only_grows() -> None:
    before = hostcpu.usage_seconds()
    assert before > 0
    assert sum(range(200_000)) > 0
    assert hostcpu.usage_seconds() >= before
