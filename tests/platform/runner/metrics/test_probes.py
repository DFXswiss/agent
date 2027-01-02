"""U-RUN-metrics probe execution, device probe and host side of the VM probe (08-monitoring.md section 1: fixed argv,
5 s timeout, a failing probe yields `probe_ok 0`, never an exception)."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner import spawner
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestUnreachable
from agent_runner.metrics import device, hostcpu, probes, vm
from agent_runner.metrics.parsers import ProbeError, Process, ProcessStat
from agent_runner.metrics.probes import Tools
from agent_runner.vm.lima import Instance

from .conftest import FakeRun, fixture, tools

WALL = 1795218247.0 + 3600.5


# -- probes -------------------------------------------------------------------------------------------------------


def test_run_probe_runs_the_argv_and_maps_failures() -> None:
    done = probes.run_probe([sys.executable, "-c", "print('ok')"], 5.0)
    assert (done.returncode, done.stdout) == (0, "ok\n")
    assert probes.run_probe(["/nonexistent/run15-tool"], 5.0).returncode == 127
    assert probes.run_probe([sys.executable, "-c", "import time; time.sleep(5)"], 0.2).returncode == 124
    undecodable = [sys.executable, "-c", r"import sys; sys.stdout.buffer.write(b'a\xffb\n')"]
    assert probes.run_probe(undecodable, 5.0).stdout == "a\ufffdb\n"


def test_a_probe_the_process_bound_refuses_is_a_failed_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """The spawner's device-wide process bound (VM-58) refused the start: the probe failed (126), the round goes on."""
    monkeypatch.setattr(spawner, "RUNNING", spawner.Running(0))
    monkeypatch.setattr(spawner, "RUNNING_WAIT_S", 0.0)
    monkeypatch.setattr(spawner, "log", lambda _line: None)
    done = probes.run_probe([sys.executable, "-c", "print('ok')"], 5.0)
    assert (done.returncode, done.stdout, done.stderr) == (126, "", f"{sys.executable}: spawn_refused process_limit")


def test_read_text(tmp_path: Path) -> None:
    (tmp_path / "ok").write_text("123\n", encoding="utf-8")
    (tmp_path / "bad").write_bytes(b"\xff\xfe")
    assert probes.read_text(str(tmp_path / "ok")) == "123\n"
    assert probes.read_text(str(tmp_path / "bad")) is None
    assert probes.read_text(str(tmp_path / "missing")) is None


def test_probe_accepts_listed_exit_codes_and_swallows_parse_errors(fake_run: FakeRun) -> None:
    def parse(text: str) -> str:
        if text == "bad":
            raise ProbeError("bad")
        return text.upper()

    fake_run.answers = {"one": (1, "out"), "zero": (0, "out"), "bad": (0, "bad")}
    use = tools(fake_run)

    async def body() -> list[str | None]:
        return [
            await probes.probe(use, ["/bin/zero"], parse),
            await probes.probe(use, ["/bin/one"], parse),
            await probes.probe(use, ["/bin/one"], parse, frozenset({0, 1})),
            await probes.probe(use, ["/bin/bad"], parse),
        ]

    assert asyncio.run(body()) == ["OUT", None, "OUT", None]


def test_default_tools_run_in_a_thread() -> None:
    default = Tools()
    assert default.run is probes.run_probe
    assert asyncio.run(probes.probe(default, [sys.executable, "-c", "print(7)"], str.strip)) == "7"


# -- device -------------------------------------------------------------------------------------------------------


VOLUME = SimpleNamespace(
    f_frsize=1024, f_bsize=4096, f_blocks=971298980, f_bfree=971298980 - 838309272, f_bavail=120000000
)
"""The `statvfs` of the volume of the VM storage of a recorded device (1 KiB fragments)."""


def recorded_volume(path: str) -> SimpleNamespace:
    assert path == "/"  # no /lima on this machine: the volume it would lie on (`device.volume_path`)
    return VOLUME


def test_device_sample_from_recorded_output(fake_run: FakeRun) -> None:
    use = tools(fake_run, statvfs=recorded_volume, is_mount=lambda _p: False)
    host = hostcpu.Values(busy=0.2117, vms=1.5, platform=0.25, read=True)
    values = asyncio.run(device.sample(use, {"LIMA_HOME": "/lima"}, WALL, host))
    assert values == device.DeviceValues(
        cpu_ratio=2.117,  # the busy share of all 10 cores
        mem_used_bytes=(983563 - 838 + 163533 + 343534) * 16384,  # app memory + wired + compressor (ADR-953)
        mem_total_bytes=34359738368,
        disk_used_bytes=(971298980 - 120000000) * 1024,  # total less available (#1909), not df's `Used`
        disk_total_bytes=971298980 * 1024,
        net_rx_bytes=6733903200 + 1028934,
        net_tx_bytes=111747567845 + 844937,
        uptime_seconds=3600,
        ok=True,
        disk_avail_bytes=120000000 * 1024,
        cpu_vm_ratio=1.5,
        cpu_platform_ratio=0.25,
    )
    # the volume is read with `statvfs`, on macOS and Linux alike (#1865): no `df` any more, and no `top` for the CPU
    assert sorted(fake_run.calls) == sorted(
        [list(device.SYSCTL_ARGV), list(device.VM_STAT_ARGV), list(device.NETSTAT_ARGV)]
    )


def test_a_first_round_has_no_cpu_and_no_failed_probe_and_unread_counters_are_one(fake_run: FakeRun) -> None:
    use = tools(fake_run, statvfs=recorded_volume, is_mount=lambda _p: False)
    first, unread = (
        asyncio.run(device.sample(use, {"LIMA_HOME": "/lima"}, WALL, host))
        for host in (hostcpu.Values(None, None, None, True), hostcpu.UNREAD)
    )
    assert (first.cpu_ratio, first.cpu_vm_ratio, first.cpu_platform_ratio, first.ok) == (None, None, None, True)
    assert (unread.cpu_ratio, unread.ok) == (None, False)


def test_used_is_total_less_available_never_total_less_free() -> None:
    """#1909 kept through the merge into #1865: on APFS the free blocks count one volume and the available space the
    whole container, so used is the total less the available space (never df's `Used`, total less free), used and
    available add up to the total, and a volume that reports more available than its total is never below zero."""
    apfs = device.volume(tools(FakeRun(), statvfs=lambda _p: VOLUME), "/")
    assert apfs == device.Volume(971298980 * 1024, (971298980 - 120000000) * 1024, 120000000 * 1024)
    assert apfs.used_bytes != (VOLUME.f_blocks - VOLUME.f_bfree) * 1024
    assert apfs.used_bytes + apfs.avail_bytes == apfs.total_bytes
    over = SimpleNamespace(f_frsize=4096, f_bsize=4096, f_blocks=10, f_bfree=12, f_bavail=12)
    assert device.volume(tools(FakeRun(), statvfs=lambda _p: over), "/") == device.Volume(40960, 0, 49152)


def test_a_work_volume_with_a_limit_of_its_own_is_reported_apart(fake_run: FakeRun) -> None:
    """#1865: a legacy work volume (an APFS quota of 100 GiB) reports its own figures beside the container's; once it
    has the container's size (migrated), it is no figure of its own; an unreadable volume is no figure, never zero."""
    gib = 2**30
    work = SimpleNamespace(
        f_frsize=4096, f_bsize=4096, f_blocks=100 * gib // 4096, f_bfree=85 * gib // 4096, f_bavail=85 * gib // 4096
    )

    def volumes(path: str) -> SimpleNamespace:
        return work if path == device.WORK_VOLUME else VOLUME

    capped = asyncio.run(
        device.sample(tools(fake_run, statvfs=volumes, is_mount=lambda _p: True), {"LIMA_HOME": "/"}, WALL)
    )
    assert capped.work == device.Volume(100 * gib, 15 * gib, 85 * gib)
    work.f_blocks = VOLUME.f_blocks * 4  # the container's size: no limit of its own
    migrated = asyncio.run(
        device.sample(tools(fake_run, statvfs=volumes, is_mount=lambda _p: True), {"LIMA_HOME": "/"}, WALL)
    )
    assert migrated.work is None

    def unreadable(_path: str) -> SimpleNamespace:
        raise PermissionError("denied")

    gap = asyncio.run(device.sample(tools(fake_run, statvfs=unreadable, is_mount=lambda _p: True), {}, WALL))
    assert (gap.disk_used_bytes, gap.disk_total_bytes, gap.disk_avail_bytes, gap.work, gap.ok) == (
        None,
        None,
        None,
        None,
        False,
    )


def test_device_sample_with_failing_probes(fake_run: FakeRun) -> None:
    fake_run.answers["sysctl"] = (1, "sysctl: unknown oid 'kern.boottime'\n")
    use = tools(fake_run, statvfs=lambda _p: (_ for _ in ()).throw(OSError()))
    values = asyncio.run(device.sample(use, {}, WALL, hostcpu.Values(0.5, 1.0, 1.0, True)))
    assert values.ok is False  # without the number of cores the share is no figure either
    assert (values.cpu_ratio, values.mem_total_bytes, values.uptime_seconds, values.disk_used_bytes) == (
        None,
        None,
        None,
        None,
    )
    assert values.mem_used_bytes is not None
    assert values.net_rx_bytes is not None


def test_device_boot_time_in_the_future_is_zero_uptime(fake_run: FakeRun) -> None:
    assert asyncio.run(device.sample(tools(fake_run), {}, 1000.0)).uptime_seconds == 0


def test_lima_home() -> None:
    assert device.lima_home({"LIMA_HOME": "/x"}) == "/x"
    assert device.lima_home({"HOME": "/home/runner"}) == "/home/runner/.lima"
    # without HOME no lookup of the account database in the runner's process (2026-12-22; red before: `~` was looked up)
    assert device.lima_home({}) == device.NO_HOME == "/var/empty/.lima"
    assert device.lima_home({"HOME": ""}) == device.NO_HOME


# -- VM host side -------------------------------------------------------------------------------------------------


def instance(tmp_path: Path, name: str, status: str = "Running", ha: str | None = "92989") -> Instance:
    directory = tmp_path / name
    directory.mkdir()
    (directory / "disk").write_bytes(b"\0" * 8192)
    if ha is not None:
        (directory / "ha.pid").write_text(ha + "\n", encoding="utf-8")
    return Instance(name, status, str(directory), 4, 8 * 1024**3, 20 * 1024**3, {})


def answers_for(*instances: Instance) -> dict[str, tuple[int, str]]:
    lsof = "".join(
        fixture("lsof.txt").replace("{VZ}", str(92995 + index)).replace("{LIMA}", item.dir)
        for index, item in enumerate(instances)
    )
    return {
        "lsof": (1, lsof),
        "ps": (0, fixture("ps.txt")),
        "top-mem": (0, fixture("top-mem.txt")),
        "nettop": (0, fixture("nettop.txt")),
    }


MIB = 1024 * 1024
FOOTPRINT = (8397 + 24) * MIB
"""VZ and hostagent footprint of `top-mem.txt` (their RSS in `ps.txt` is 1.3 GiB + 140 MiB: not used)."""


def test_host_values_of_running_instances(tmp_path: Path) -> None:
    one = instance(tmp_path, "wp-test-arp-1")
    stopped = instance(tmp_path, "wp-test-arp-2", status="Stopped")
    run = FakeRun(answers_for(one))
    found = asyncio.run(vm.host_values(tools(run), [one, stopped]))
    blocks = os.stat(Path(one.dir) / "disk").st_blocks * 512
    assert found == {
        "wp-test-arp-1": vm.HostVm(
            vz_pid=92995,
            hostagent_pid=92989,
            cpu_ratio=0.375,
            memory_bytes=FOOTPRINT,
            uptime_seconds=93882,
            disk_used_bytes=blocks,
            net_rx_bytes=2940810,
            net_tx_bytes=390411,
        ),
        # a stopped VM keeps its disk: its file is read, no process value is made up (#1865)
        "wp-test-arp-2": vm.HostVm(
            None, None, None, None, None, os.stat(Path(stopped.dir) / "disk").st_blocks * 512, None, None
        ),
    }
    assert run.calls[0] == ["/usr/sbin/lsof", "-F", "pn", f"{one.dir}/disk"]
    assert run.calls[1] == ["/bin/ps", "-o", "pid=,%cpu=,rss=,etime=", "-p", "92989,92995"]
    assert run.calls[2] == ["/usr/bin/top", "-l", "1", "-stats", "pid,mem", "-pid", "92989", "-pid", "92995"]
    assert run.calls[3] == list(vm.NETTOP_ARGV)


def test_host_values_take_the_table_of_the_round_instead_of_their_own_ps(tmp_path: Path) -> None:
    one = instance(tmp_path, "wp-test-arp-1")
    table = {92995: Process(1, ProcessStat(37.5, 0, 93882), 12.0, "vz"), 1: Process(0, ProcessStat(1, 0, 9), 1.0, "")}
    run = FakeRun(answers_for(one))
    found = asyncio.run(vm.host_values(tools(run), [one], table))["wp-test-arp-1"]
    assert (found.vz_pid, found.cpu_ratio, found.uptime_seconds) == (92995, 0.375, 93882)
    assert [call[0] for call in run.calls] == ["/usr/sbin/lsof", "/usr/bin/top", "/usr/bin/nettop"]
    gaps: list[dict[int, Process]] = [{}, {92995: Process(1, None, None, "vz")}]  # gone, or without a time
    for without in gaps:
        gone = asyncio.run(vm.host_values(tools(run), [one], without))["wp-test-arp-1"]
        assert (gone.cpu_ratio, gone.uptime_seconds) == (None, None)


def test_the_memory_of_a_vm_is_its_footprint_never_its_rss(tmp_path: Path) -> None:
    """Without the VZ footprint the memory is unknown (the RSS counts guest pages macOS never takes back); a missing
    hostagent footprint counts 0."""
    one = instance(tmp_path, "wp-test-arp-1")
    answers = answers_for(one)
    answers["top-mem"] = (0, "PID MEM\n92989 24M\n")
    found = asyncio.run(vm.host_values(tools(FakeRun(answers)), [one]))["wp-test-arp-1"]
    assert (found.cpu_ratio, found.memory_bytes) == (0.375, None)
    answers["top-mem"] = (0, "PID MEM\n92995 8G\n")
    found = asyncio.run(vm.host_values(tools(FakeRun(answers)), [one]))["wp-test-arp-1"]
    assert found.memory_bytes == 8 * 1024 * MIB
    answers["top-mem"] = (1, "")
    assert asyncio.run(vm.host_values(tools(FakeRun(answers)), [one]))["wp-test-arp-1"].memory_bytes is None


def test_top_argv_names_each_pid_once() -> None:
    assert vm.top_argv([3, 1, 3]) == ("/usr/bin/top", "-l", "1", "-stats", "pid,mem", "-pid", "1", "-pid", "3")


def test_host_values_without_running_instances_run_no_probe_but_read_the_disks(tmp_path: Path) -> None:
    """A stopped VM starts no process probe; its disk file is still read (#1865), and a missing one says so."""
    run = FakeRun({})
    one = instance(tmp_path, "a", status="Stopped")
    found = asyncio.run(vm.host_values(tools(run), [one]))
    assert found == {
        "a": vm.HostVm(None, None, None, None, None, os.stat(Path(one.dir) / "disk").st_blocks * 512, None, None)
    }
    assert run.calls == []
    os.remove(Path(one.dir) / "disk")
    assert asyncio.run(vm.host_values(tools(run), [one]))["a"].disk_host_probe == "failed"


def test_host_values_when_the_probes_fail(tmp_path: Path) -> None:
    one = instance(tmp_path, "wp-test-arp-1")

    def failing_stat(path: str) -> os.stat_result:
        raise FileNotFoundError(path)

    run = FakeRun({"lsof": (2, ""), "ps": (1, "garbage"), "top-mem": (0, "garbage"), "nettop": (1, "")})
    found = asyncio.run(vm.host_values(tools(run, stat=failing_stat), [one]))
    assert found["wp-test-arp-1"] == vm.HostVm(None, 92989, None, None, None, None, None, None, "failed")
    # ps and top still run for the hostagent; nettop for its bytes
    assert [call[0] for call in run.calls] == ["/usr/sbin/lsof", "/bin/ps", "/usr/bin/top", "/usr/bin/nettop"]


def test_a_disk_file_the_runner_may_not_read_is_named_so(tmp_path: Path) -> None:
    """#1865: a disk file in a slot account's home (0700) is never read by the runner: the read says
    `no_permission`, not a silent null (the slot's wrapper reads it instead, `SlotCommand.disk_blocks`)."""
    one = instance(tmp_path, "wp-test-arp-1")

    def denied(path: str) -> os.stat_result:
        raise PermissionError(path)

    run = FakeRun({"lsof": (2, ""), "ps": (1, ""), "top-mem": (0, ""), "nettop": (1, "")})
    found = asyncio.run(vm.host_values(tools(run, stat=denied), [one]))
    assert (found["wp-test-arp-1"].disk_used_bytes, found["wp-test-arp-1"].disk_host_probe) == (None, "no_permission")


def test_host_values_without_hostagent_pid(tmp_path: Path) -> None:
    one = instance(tmp_path, "wp-test-arp-1", ha=None)
    two = instance(tmp_path, "wp-test-arp-2", ha="garbage")
    run = FakeRun(answers_for(one, two))
    found = asyncio.run(vm.host_values(tools(run), [one, two]))
    assert found["wp-test-arp-1"].hostagent_pid is None
    assert found["wp-test-arp-1"].memory_bytes == 8397 * MIB  # VZ only
    assert found["wp-test-arp-1"].net_rx_bytes is None
    assert "/usr/bin/nettop" not in [call[0] for call in run.calls]


def test_host_values_without_any_pid_skip_ps(tmp_path: Path) -> None:
    one = instance(tmp_path, "wp-test-arp-1", ha="0")
    run = FakeRun({"lsof": (1, "")})
    found = asyncio.run(vm.host_values(tools(run), [one]))
    assert found["wp-test-arp-1"].vz_pid is None
    assert [call[0] for call in run.calls] == ["/usr/sbin/lsof"]


# -- guest pull failures ------------------------------------------------------------------------------------------


class FakeClient:
    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome
        self.closed = False

    async def metrics(self) -> dict[str, Any]:
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        if self.outcome == "slow":
            await asyncio.sleep(10)
        return dict(self.outcome)

    async def aclose(self) -> None:
        self.closed = True


class FakeEnv:
    def __init__(self, client: FakeClient | BaseException) -> None:
        self.answer = client

    async def client(self, row: Any) -> FakeClient:
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


class FakeManager:
    def __init__(self, client: FakeClient | BaseException) -> None:
        self.env = FakeEnv(client)


@pytest.mark.parametrize(
    "outcome",
    [RunnerError("vm_token_mismatch"), OSError("socket")],
    ids=["token", "socket-path"],
)
def test_guest_metrics_without_a_client_is_none(outcome: BaseException) -> None:
    assert asyncio.run(vm.guest_metrics(FakeManager(outcome), object())) is None  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "outcome", [GuestUnreachable("metrics"), {"vm": {}}, "slow"], ids=["unreachable", "invalid", "timeout"]
)
def test_guest_metrics_failures_are_none_and_close_the_client(outcome: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vm, "GUEST_TIMEOUT_S", 0.05)
    client = FakeClient(outcome)
    assert asyncio.run(vm.guest_metrics(FakeManager(client), object())) is None  # type: ignore[arg-type]
    assert client.closed
