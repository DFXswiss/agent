"""U-RUN-metrics (work VMs, KOR-29): the live work VMs as monitoring entries attributed to their session, host values
where the probes reach them, the runtime otherwise, and the `workvm` samples for the hub against the outbox contract
(docs/platform/spec/13-work-vm.md section 10)."""

from __future__ import annotations

import asyncio
import os
import time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_guest.schema import SchemaSet
from agent_runner.metrics import cpu, guestdisk, outbox
from agent_runner.metrics import vm as metrics_vm
from agent_runner.metrics import workvm as workvm_metrics
from agent_runner.metrics.memory import Watch
from agent_runner.metrics.vm import HostVm
from agent_runner.metrics.workvm import GIB, MIB, WorkvmEntry, entries
from agent_runner.vm.lima import LimaError
from agent_runner.workvm import records, shell
from agent_runner.workvm.jobs import ShellResult
from agent_runner.workvm.manager import WorkVms
from agent_runner.workvm.runremains import Reading
from agent_runner.workvm.service import RUNS_ATTRIBUTE, install
from agent_runner.workvm.shell import SlotCommand, VmShell
from agent_runner.workvm.testrun import Store
from agent_runner.workvm.testrun import TestRuns as Runs

from ..workvm.kit import CHILD, GUEST_DISK_TEXT, PROC_TEXT, SESSION, START, World, session
from .test_sinks import DEVICE_ID, snapshot

REPO = Path(__file__).parents[4]
FILES = cpu.sections(PROC_TEXT.decode())
HOST = HostVm(
    vz_pid=10,
    hostagent_pid=11,
    cpu_ratio=1.25,
    memory_bytes=3 * GIB,
    uptime_seconds=40,
    disk_used_bytes=5 * GIB,
    net_rx_bytes=700,
    net_tx_bytes=800,
)


@pytest.fixture
def world(migrated_dsn: str, tmp_path: Path) -> World:
    return World(dsn=migrated_dsn, tmp=tmp_path)


class Failing:
    """The Lima of a slot whose listing fails."""

    def list(self) -> list[Any]:
        raise LimaError("lima_failed", "list")


def test_what_ended_runs_left_is_the_last_look_s_reading_and_starts_no_look(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        context = SimpleNamespace()
        assert workvm_metrics.run_remains(context) is None  # no test runs were built yet
        assert not workvm_metrics.reports_run_remains(context)
        install(context, vms)
        assert not workvm_metrics.reports_run_remains(context)
        vms.deps.reports_run_remains = lambda: True
        assert workvm_metrics.reports_run_remains(context)
        store = Store(db=vms.deps.db, emit=vms.deps.emit, now=vms.deps.now, log=vms.deps.log)
        runs = Runs(workvms=vms, store=store)
        setattr(context, RUNS_ATTRIBUTE, runs)
        assert workvm_metrics.run_remains(context) is None
        runs.held.reading = Reading(2, 4096)
        assert workvm_metrics.run_remains(context) == Reading(2, 4096)

    world.run(body)


def test_entries_of_the_live_work_vms(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    lines: list[str] = []
    seen: list[list[str]] = []
    reached: list[str] = []  # the Lima name of the VM the probes reach

    async def host_values(_tools: Any, instances: Any) -> dict[str, HostVm]:
        names = [instance.name for instance in instances]
        seen.append(names)
        return {name: HOST for name in names if name in reached}

    monkeypatch.setattr(metrics_vm, "host_values", host_values)

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        context = SimpleNamespace()
        assert await entries(context, None, START, lines.append) == ()  # type: ignore[arg-type]
        install(context, vms)
        assert await entries(context, None, START, lines.append) == ()  # type: ignore[arg-type]
        task_vm = await vms.request(session(), {"cpus": 4})
        own = await vms.request(session(CHILD), {"scope": "session", "cpus": 8})
        reached.append((await records.get(vms.deps.db, task_vm["workvm_id"])).lima_name)  # type: ignore[union-attr]
        later = START + timedelta(minutes=2)
        found = await entries(context, None, later, lines.append)  # type: ignore[arg-type]
        broken = (await records.get(vms.deps.db, own["workvm_id"])).slot  # type: ignore[union-attr]
        listed = vms.deps.lima_for
        vms.deps.lima_for = lambda slot: Failing() if slot == broken else listed(slot)  # type: ignore[assignment,return-value]
        partial = await entries(context, None, later, lines.append)  # type: ignore[arg-type]
        return task_vm, own, found, partial, broken

    task_vm, own, found, partial, broken = world.run(body)
    # both VMs start at the same moment: their order is that of their random IDs
    by_id = {entry.workvm_id: entry for entry in found}
    assert len(by_id) == len(found) == 2
    first, second = by_id[task_vm["workvm_id"]], by_id[own["workvm_id"]]
    assert first == WorkvmEntry(
        workvm_id=task_vm["workvm_id"],
        session_id=SESSION,
        state="running",
        cpu_ratio=1.25,
        memory_bytes=3 * GIB,
        memory_limit_bytes=8192 * MIB,
        disk_used_bytes=5 * GIB,
        disk_limit_bytes=60 * GIB,  # 15 GiB per core (ADR-1085 D3)
        uptime_seconds=120,
        net_rx_bytes=700,
        net_tx_bytes=800,
        cpus=first.cpus,
        cpu_reading=cpu.parse_proc(FILES),
        probed=True,
        disk=guestdisk.Reading(guestdisk.OK, guestdisk.parse(GUEST_DISK_TEXT.decode())),
        disk_host_probe="ok",
    )
    assert first.cpus is not None
    # the guest's disk is read inside every running work VM, independent of the host probes (DISK-SERIES, #1865)
    assert second.disk == first.disk
    assert second.disk_host_probe == "failed"  # it runs, but no host values reached it in self mode
    assert second.cpus is not None
    assert second.cpus >= first.cpus >= 1
    # the CPU is read inside every running work VM, also where the host probes do not reach (slot accounts)
    assert second.cpu_reading == cpu.parse_proc(FILES)
    # the probes did not reach the second VM: sizes, state and runtime only
    assert (second.workvm_id, second.session_id, second.cpu_ratio, second.memory_bytes) == (
        own["workvm_id"],
        CHILD,
        None,
        None,
    )
    assert (second.memory_limit_bytes, second.disk_limit_bytes, second.uptime_seconds) == (16384 * MIB, 120 * GIB, 120)
    assert (second.disk_used_bytes, second.net_rx_bytes, second.net_tx_bytes) == (None, None, None)
    assert len(seen[0]) == 2
    # a slot whose listing fails is left out of the host values, its VM is still an entry
    assert sorted(entry.workvm_id for entry in partial) == sorted([task_vm["workvm_id"], own["workvm_id"]])
    assert {entry.disk_host_probe for entry in partial if entry.workvm_id == own["workvm_id"]} == {"failed"}
    assert lines == [f"workvm_list_failed slot={broken} code=lima_failed"]


class Hanging:
    """The Lima of a slot whose listing does not answer in time."""

    def list(self) -> list[Any]:
        time.sleep(0.5)
        return []


def test_a_hanging_listing_does_not_hold_up_the_round(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workvm_metrics, "LIST_TIMEOUT_S", 0.05)
    lines: list[str] = []

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        context = SimpleNamespace()
        install(context, vms)
        await vms.request(session(), {"cpus": 4})
        vms.deps.lima_for = lambda slot: Hanging()  # type: ignore[assignment,return-value]
        return await entries(context, None, START, lines.append)  # type: ignore[arg-type]

    [entry] = world.run(body)
    assert entry.cpu_ratio is None
    assert lines == ["workvm_list_failed slot=0 code=timeout"]


@pytest.mark.parametrize(
    ("answer", "probe", "disk"),
    [
        (ShellResult(0, GUEST_DISK_TEXT + PROC_TEXT, False), "ok", guestdisk.OK),
        # `tail` of a kernel without /proc/pressure/cpu
        (ShellResult(1, GUEST_DISK_TEXT + PROC_TEXT, False), "ok", guestdisk.OK),
        (ShellResult(0, PROC_TEXT, False), "ok", guestdisk.FAILED),  # the counters printed nothing
        (ShellResult(124, b"", False), "unavailable", guestdisk.TIMEOUT),  # no answer within the probe's time
        (ShellResult(255, b"", False), "unavailable", guestdisk.FAILED),  # the shell refused
        (ShellResult(0, GUEST_DISK_TEXT + PROC_TEXT, True), "unavailable", guestdisk.FAILED),  # more than it reads
        (ShellResult(0, b"garbage", False), "unavailable", guestdisk.FAILED),
        (OSError("no limactl"), "unavailable", guestdisk.FAILED),
        (TimeoutError(), "unavailable", guestdisk.TIMEOUT),
    ],
)
def test_the_cpu_and_disk_probe_of_a_work_vm(answer: ShellResult | Exception, probe: str, disk: str) -> None:
    """CPU-HEALTH and DISK-SERIES: one bounded call over the VM's control channel prints the file systems' counters and
    then the CPU files (E-96: the disk starts no process of its own); anything but an answer in the format is
    `unavailable` for the CPU (no reading), never 0 and never an older value, and a disk read with its reason."""
    calls: list[tuple[list[str], float, int]] = []

    async def shell(argv: Any, *, stdin: Any, timeout: float, limit: int, out: Any = None) -> ShellResult:
        calls.append((list(argv), timeout, limit))
        if isinstance(answer, Exception):
            raise answer
        return answer

    reading, found = asyncio.run(workvm_metrics.guest_probe(shell))
    if probe == "unavailable":
        assert reading is None or reading.counters is None
    else:
        assert reading == cpu.parse_proc(FILES)
    assert found.status == disk
    # the guest probe's limit, as for the memory read of the same VM and a workgroup VM's guest read
    limit = cpu.PROBE_LIMIT + guestdisk.LIMIT
    assert calls == [(list(guestdisk.probe_argv(cpu.WORKVM_ARGV)), metrics_vm.GUEST_TIMEOUT_S, limit)]


def test_a_starting_work_vm_has_no_cpu_probe(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    async def host_values(_tools: Any, _instances: Any) -> dict[str, HostVm]:
        return {}

    monkeypatch.setattr(metrics_vm, "host_values", host_values)

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        context = SimpleNamespace()
        install(context, vms)
        await vms.request(session(), {"cpus": 4})
        await records.update(vms.deps.db, (await records.live(vms.deps.db))[0].id, state="starting")
        return await entries(context, None, START, lambda _: None)  # type: ignore[arg-type]

    [entry] = world.run(body)
    assert (entry.state, entry.probed, entry.cpu_reading) == ("starting", False, None)


def test_a_stopped_work_vm_is_an_entry_with_its_sizes_only(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A stopped work VM keeps its disk: the platform overview lists it with its sizes; it is not probed and has no
    runtime."""
    probed: list[list[str]] = []

    async def host_values(_tools: Any, instances: Any) -> dict[str, HostVm]:
        probed.append([instance.name for instance in instances])
        return {}

    monkeypatch.setattr(metrics_vm, "host_values", host_values)

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        context = SimpleNamespace()
        install(context, vms)
        await vms.request(session(), {"cpus": 4})
        vm = (await records.live(vms.deps.db))[0]
        async with vms.deps.db.connection() as conn:
            await conn.execute(
                "UPDATE runner.workvm SET state = 'stopped', stopped_at = %s WHERE id = %s", (START, vm.id)
            )
        return await entries(context, None, START + timedelta(minutes=5), lambda _: None)  # type: ignore[arg-type]

    [entry] = world.run(body)
    assert (entry.state, entry.uptime_seconds, entry.cpu_ratio, entry.memory_bytes) == ("stopped", None, None, None)
    assert (entry.memory_limit_bytes, entry.disk_limit_bytes) == (8192 * MIB, 60 * GIB)
    assert entry.cpus is not None
    assert probed == [[]]  # no slot is listed for a VM that does not run


def test_a_deleted_work_vm_is_no_entry(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[Any, ...]:
        context = SimpleNamespace()
        install(context, vms)
        await vms.request(session(), {"cpus": 4})
        vm = (await records.live(vms.deps.db))[0]
        await vms.delete(vm, reason="released")
        return await entries(context, None, START, lambda _: None)  # type: ignore[arg-type]

    assert world.run(body) == ()


PROC = (
    "MemTotal:        8000000 kB\nMemFree:          100000 kB\n"
    "MemAvailable:    6000000 kB\nSwapTotal:             0 kB\n"
    "some avg10=0.00 avg60=0.00 avg300=0.00 total=0\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=0\n"
    "pgfault 1\noom_kill 0\n"
)


def answering(returncode: int, stdout: str, truncated: bool = False) -> Any:
    calls: list[tuple[Any, dict[str, Any]]] = []

    async def shell(argv: Any, **kwargs: Any) -> ShellResult:
        calls.append((tuple(argv), kwargs))
        return ShellResult(returncode, stdout.encode(), truncated)

    shell.calls = calls  # type: ignore[attr-defined]
    return shell


def test_read_memory_of_a_work_vm() -> None:
    """08-monitoring.md section 1.1, ADR-059 addendum 7: one `cat` of three kernel files, bounded; a kernel without PSI
    (`cat` exits 1) still counts; a failing, cut or empty answer and a VM that does not answer have no values."""
    shell = answering(0, PROC)
    found = asyncio.run(workvm_metrics.read_memory(shell))
    assert found is not None
    assert (found.total_bytes, found.available_bytes, found.swap_total_bytes, found.oom_kills) == (
        8000000 * 1024,
        6000000 * 1024,
        0,
        0,
    )
    assert found.psi_some_avg60 == 0.0
    assert shell.calls == [
        (workvm_metrics.PROC_ARGV, {"stdin": None, "timeout": metrics_vm.GUEST_TIMEOUT_S, "limit": 64 * 1024})
    ]
    without_psi = asyncio.run(workvm_metrics.read_memory(answering(1, PROC.replace("some", "x").replace("full", "y"))))
    assert without_psi is not None
    assert without_psi.psi_some_avg60 is None
    assert asyncio.run(workvm_metrics.read_memory(answering(2, PROC))) is None
    assert asyncio.run(workvm_metrics.read_memory(answering(0, PROC, truncated=True))) is None
    assert asyncio.run(workvm_metrics.read_memory(answering(0, "nothing\n"))) is None

    async def silent(argv: Any, **kwargs: Any) -> ShellResult:
        raise TimeoutError

    assert asyncio.run(workvm_metrics.read_memory(silent)) is None


def test_entries_judge_the_memory_inside_running_work_vms(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """With a watch the memory inside every running work VM is read and judged; a stopped one is not read, and
    without a watch nothing is read."""

    async def host_values(_tools: Any, instances: Any) -> dict[str, HostVm]:
        return {}

    monkeypatch.setattr(metrics_vm, "host_values", host_values)
    asked: list[str] = []
    alerts: list[str] = []

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        context = SimpleNamespace()
        install(context, vms)
        running = await vms.request(session(), {"cpus": 4})
        stopped = await vms.request(session(CHILD), {"scope": "session", "cpus": 4})
        async with vms.deps.db.connection() as conn:
            await conn.execute(
                "UPDATE runner.workvm SET state = 'stopped', stopped_at = %s WHERE id = %s",
                (START, stopped["workvm_id"]),
            )

        def shell_for(vm: Any) -> Any:
            memory = answering(0, PROC.replace("6000000", "500000"))

            async def shell(argv: Any, **kwargs: Any) -> ShellResult:
                # the CPU probe (CPU-HEALTH) asks every running VM as well; counted here are the memory reads
                if tuple(argv) == workvm_metrics.PROC_ARGV:
                    asked.append(vm.id)
                result: ShellResult = await memory(argv, **kwargs)
                return result

            return shell

        vms.deps.shell_for = shell_for
        plain = await entries(context, None, START, lambda _: None)  # type: ignore[arg-type]
        assert asked == []
        watch = Watch(lambda: 0.0, alerts.append)
        judged = await entries(context, None, START, lambda _: None, watch)  # type: ignore[arg-type]
        return running, stopped, plain, judged

    running, stopped, plain, judged = world.run(body)
    assert all(entry.memory is None for entry in plain)
    by_id = {entry.workvm_id: entry for entry in judged}
    assert asked == [running["workvm_id"]]
    assert by_id[stopped["workvm_id"]].memory is None
    memory = by_id[running["workvm_id"]].memory
    assert memory is not None
    # 500 000 kB available of 8 000 000 kB: below the reserve of 10 %
    assert (memory.state, memory.alarms, memory.memory.available_bytes) == ("full", ("reserve",), 500000 * 1024)
    assert len(alerts) == 1
    assert alerts[0].startswith(f"alert vm_memory vm_id={running['workvm_id']} state=full alarms=reserve")


LIMACTL = """#!/bin/sh
# limactl shell --workdir / <name> <argv...>: the guest named in {blocked} does not answer, its `ssh` keeps stdout
name=$4
shift 4
printf '%s %s\\n' "$name" "$1" >> "{starts}"
if [ "$name" = "$(cat "{blocked}")" ]; then
    sleep 30 & printf '%s\\n' "$!" >> "{orphans}"
    exec sleep 30
fi
case "$1" in
    cat) exec cat "{proc}" ;;
    sh) exec cat "{disk}" "{cpu}" ;;
esac
exit 2
"""


def test_a_guest_that_does_not_answer_holds_up_neither_the_round_nor_the_other_vms(  # noqa: PLR0915 - one scene
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Seen 2026-12-17: two guests did not answer the SSH banner, every metrics round waited in the cleanup of their
    probes (`VmShell.__call__` <- `read_memory`) until the watchdog restarted the runner, and the device's telemetry
    stopped. With real `limactl shell` processes whose descendant keeps stdout open: every round ends within the
    guest probe's limit, the healthy VM is read every round with fresh values, the blocked one is unavailable (never an
    older value), and once `LINGER_LIMIT` of its probes linger no further one is started (no orphan per round)."""
    monkeypatch.setattr(metrics_vm, "GUEST_TIMEOUT_S", 0.3)

    async def host_values(_tools: Any, _instances: Any) -> dict[str, HostVm]:
        return {}

    monkeypatch.setattr(metrics_vm, "host_values", host_values)
    files = {name: tmp_path / name for name in ("starts", "blocked", "orphans", "proc", "cpu", "disk")}
    files["proc"].write_text(PROC, encoding="ascii")
    files["cpu"].write_bytes(PROC_TEXT)
    files["disk"].write_bytes(GUEST_DISK_TEXT)
    limactl = tmp_path / "limactl"
    limactl.write_text(LIMACTL.format(**files), encoding="utf-8")
    limactl.chmod(0o755)

    def lines(name: str) -> list[str]:
        return files[name].read_text(encoding="utf-8").splitlines() if files[name].exists() else []

    async def until_clear(slot: int, name: str) -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 5.0
        while shell.lingering(slot, name):
            if loop.time() >= deadline:
                return False
            await asyncio.sleep(0.02)
        return True

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        context = SimpleNamespace()
        install(context, vms)
        healthy = await vms.request(session(), {"cpus": 4})
        blocked = await vms.request(session(CHILD), {"scope": "session", "cpus": 4})
        row = await records.get(vms.deps.db, blocked["workvm_id"])
        assert row is not None
        files["blocked"].write_text(row.lima_name, encoding="utf-8")
        command = SlotCommand((), limactl=str(limactl))
        vms.deps.shell_for = lambda vm: VmShell(command, vm.slot, vm.lima_name)
        watch = Watch(lambda: 0.0, lambda _line: None)
        loop = asyncio.get_running_loop()
        rounds = []
        for _ in range(3):
            began = loop.time()
            found = await entries(context, None, START, lambda _: None, watch)  # type: ignore[arg-type]
            rounds.append((loop.time() - began, {entry.workvm_id: entry for entry in found}))
        for orphan in lines("orphans"):
            os.kill(int(orphan), 9)  # the guest goes: its descendants end
        cleared = await until_clear(row.slot, row.lima_name)
        return healthy["workvm_id"], blocked["workvm_id"], row.lima_name, rounds, cleared

    healthy, blocked, blocked_name, rounds, cleared = world.run(body)
    for took, by_id in rounds:
        assert took < 2.0  # the guest probe's limit, not the 30 s of the descendant
        fresh, silent = by_id[healthy], by_id[blocked]
        assert fresh.memory is not None
        assert fresh.memory.memory is not None
        assert fresh.memory.memory.available_bytes == 6000000 * 1024
        assert fresh.cpu_reading == cpu.parse_proc(FILES)
        assert (silent.probed, silent.cpu_reading) == (True, None)
        assert silent.memory is None or silent.memory.memory is None
        # DISK-SERIES: the healthy guest's file systems every round; the silent one's read says why it has none
        assert fresh.disk == guestdisk.Reading(guestdisk.OK, guestdisk.parse(GUEST_DISK_TEXT.decode()))
        # it did not answer, or, once its probes linger, no call was started (`EXIT_REFUSED`)
        assert silent.disk.status in (guestdisk.TIMEOUT, guestdisk.NO_CHANNEL)
        assert silent.disk.disk is None
    starts = [line.split() for line in lines("starts")]
    # the probes of the first two rounds (two each: the disk rides on the CPU call, E-96) reach `LINGER_LIMIT` (4): no
    # further one starts
    assert sorted(probe for name, probe in starts if name == blocked_name) == ["cat", "cat", "sh", "sh"]
    assert len([name for name, _probe in starts if name != blocked_name]) == 6  # two probes per round
    assert cleared


def test_work_vm_samples_match_the_outbox_contract() -> None:
    entry = WorkvmEntry("wvm-0a1b2c3d", SESSION, "running", None, None, 8 * GIB, None, 50 * GIB, 60, None, None)
    snap = snapshot(workvms=(entry,))
    samples = outbox.samples_of(snap, DEVICE_ID, [])
    schemas = SchemaSet(str(REPO / "contracts"))
    assert schemas.errors("outbox/metrics.json", {"samples": samples}) == []
    sample = samples[-1]
    assert (sample["entity_kind"], sample["entity_id"], sample["session_id"]) == ("workvm", "wvm-0a1b2c3d", SESSION)
    assert (sample["uptime_seconds"], sample["mem_limit_bytes"], sample["reachable"]) == (60, 8 * GIB, True)
    assert "session_id" not in samples[0]
    assert (sample["cpu_probe"], sample["cpu_job_busy_ratio"]) == (None, None)


@pytest.mark.parametrize("found", [cpu.MISSING, cpu.Cpu("ok", 0.5, 6.0, 99, 1.75, 0.6667)])
def test_work_vm_cpu_health_matches_the_outbox_contract(found: cpu.Cpu) -> None:
    entry = WorkvmEntry(
        "wvm-0a1b2c3d", SESSION, "running", 0.4, None, 8 * GIB, None, 50 * GIB, 60, None, None, cpu=found
    )
    samples = outbox.samples_of(snapshot(workvms=(entry,)), DEVICE_ID, [])
    assert SchemaSet(str(REPO / "contracts")).errors("outbox/metrics.json", {"samples": samples}) == []
    sample = samples[-1]
    assert {key: sample[key] for key in found.fields()} == found.fields()
    assert sample["cpu_ratio"] == 0.4  # the host's cost of the VM stays its own figure
