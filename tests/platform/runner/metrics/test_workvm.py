"""U-RUN-metrics (work VMs, KOR-29): the live work VMs as monitoring entries attributed to their session, host values
where the probes reach them, the runtime otherwise, and the `workvm` samples for the hub against the outbox contract
(docs/platform/spec/13-work-vm.md section 10)."""

from __future__ import annotations

import asyncio
import time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_guest.schema import SchemaSet
from agent_runner.metrics import cpu, memory, outbox, probes
from agent_runner.metrics import vm as metrics_vm
from agent_runner.metrics import workvm as workvm_metrics
from agent_runner.metrics.vm import HostVm
from agent_runner.metrics.workvm import GIB, MIB, WorkvmEntry, entries
from agent_runner.store.migrate import migrate
from agent_runner.vm.lima import LimaError
from agent_runner.workvm import records
from agent_runner.workvm.jobs import ShellResult
from agent_runner.workvm.manager import WorkVms
from agent_runner.workvm.service import install

from ..workvm.kit import CHILD, PROC_TEXT, SESSION, START, World, session
from .test_sinks import DEVICE_ID, snapshot

REPO = Path(__file__).parents[4]
FILES = memory.sections(PROC_TEXT.decode())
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
def world(runner_dsn: str, tmp_path: Path) -> World:
    assert migrate(runner_dsn).status == "applied"
    return World(dsn=runner_dsn, tmp=tmp_path)


class Failing:
    """The Lima of a slot whose listing fails."""

    def list(self) -> list[Any]:
        raise LimaError("lima_failed", "list")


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
        task_vm = await vms.request(session(), {})
        own = await vms.request(session(CHILD), {"scope": "session", "size": "large"})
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
        disk_limit_bytes=50 * GIB,
        uptime_seconds=120,
        net_rx_bytes=700,
        net_tx_bytes=800,
        memory=memory.parse_proc(FILES),
        cpu_reading=cpu.parse_proc(FILES),
        probed=True,
        slot=first.slot,
        vz_pid=first.vz_pid,
    )
    assert first.vz_pid is not None
    # the CPU of every running work VM is read by the same probe (CPU-HEALTH)
    assert second.cpu_reading == cpu.parse_proc(FILES)
    # the memory is measured inside every running work VM, also where the host probes do not reach (slot accounts)
    assert second.memory is not None
    assert (second.memory.probe, second.memory.used_bytes) == ("ok", (8132508 - 7516304) * 1024)
    # the probes did not reach the second VM: sizes, state and runtime only
    assert (second.workvm_id, second.session_id, second.cpu_ratio, second.memory_bytes) == (
        own["workvm_id"],
        CHILD,
        None,
        None,
    )
    assert (second.memory_limit_bytes, second.disk_limit_bytes, second.uptime_seconds) == (16384 * MIB, 100 * GIB, 120)
    assert (second.disk_used_bytes, second.net_rx_bytes, second.net_tx_bytes) == (None, None, None)
    assert len(seen[0]) == 2
    # a slot whose listing fails is left out of the host values, its VM is still an entry
    assert sorted(entry.workvm_id for entry in partial) == sorted([task_vm["workvm_id"], own["workvm_id"]])
    assert lines == [f"workvm_list_failed slot={broken} code=lima_failed"]


def test_the_warm_pool_counts_as_work_vms_on_the_device(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """DEVICE-LOAD: a pool VM belongs to no session (no entry, not asked inside), but its VZ process is a work VM's."""
    POOL = "wp-t-wvm-pool-1"

    async def host_values(_tools: Any, instances: Any) -> dict[str, HostVm]:
        return {instance.name: HOST for instance in instances if instance.name == POOL}

    monkeypatch.setattr(metrics_vm, "host_values", host_values)

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        context = SimpleNamespace()
        install(context, vms)
        world.instances[POOL] = "Running"
        world.slot_of[POOL] = 1
        await records.pool_add(vms.deps.db, records.Pooled(POOL, 1, "wp-t-wimg-1", 8192, "starting", START))
        alone = await workvm_metrics.survey(context, None, START, lambda _: None)  # type: ignore[arg-type]
        await vms.request(session(), {})
        both = await workvm_metrics.survey(context, None, START, lambda _: None)  # type: ignore[arg-type]
        return alone, both, list(world.shell_calls)

    alone, both, shells = world.run(body)
    assert alone == workvm_metrics.Survey((), frozenset({10}))  # HOST's VZ process
    assert ([entry.session_id for entry in both.entries], both.pool_pids) == ([SESSION], frozenset({10}))
    assert not any(POOL in name for name, _ in shells)  # nothing asked inside the pool VM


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
        await vms.request(session(), {})
        vms.deps.lima_for = lambda slot: Hanging()  # type: ignore[assignment,return-value]
        return await entries(context, None, START, lines.append)  # type: ignore[arg-type]

    [entry] = world.run(body)
    assert entry.cpu_ratio is None
    assert lines == ["workvm_list_failed slot=0 code=timeout"]


@pytest.mark.parametrize(
    ("answer", "probe"),
    [
        (ShellResult(0, PROC_TEXT, False), "ok"),
        (ShellResult(1, PROC_TEXT, False), "ok"),  # `tail` of a kernel without /proc/pressure/*
        (ShellResult(124, b"", False), "unavailable"),  # no answer within the probe's time
        (ShellResult(255, b"", False), "unavailable"),  # the shell refused
        (ShellResult(0, PROC_TEXT, True), "unavailable"),  # more than the probe reads
        (ShellResult(0, b"garbage", False), "unavailable"),
        (OSError("no limactl"), "unavailable"),
    ],
)
def test_the_memory_probe_of_a_work_vm(answer: ShellResult | Exception, probe: str) -> None:
    """MEMORY-HEALTH, CPU-HEALTH: one bounded `tail` over the VM's control channel; anything but an answer in the format
    is `unavailable`, never 0 and never an older value."""
    calls: list[tuple[list[str], float, int]] = []

    async def shell(argv: Any, *, stdin: Any, timeout: float, limit: int, out: Any = None) -> ShellResult:
        calls.append((list(argv), timeout, limit))
        if isinstance(answer, Exception):
            raise answer
        return answer

    found, reading = asyncio.run(workvm_metrics.guest_health(shell))
    assert found.probe == probe
    if probe == "unavailable":
        assert found == memory.MISSING
        assert reading is None or reading.counters is None
    else:
        assert reading == cpu.parse_proc(FILES)
    assert calls == [(list(memory.WORKVM_ARGV), probes.PROBE_TIMEOUT_S, memory.PROBE_LIMIT)]


def test_a_starting_work_vm_has_no_memory_probe(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    async def host_values(_tools: Any, _instances: Any) -> dict[str, HostVm]:
        return {}

    monkeypatch.setattr(metrics_vm, "host_values", host_values)

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        context = SimpleNamespace()
        install(context, vms)
        await vms.request(session(), {})
        await records.update(vms.deps.db, (await records.live(vms.deps.db))[0].id, state="starting")
        return await entries(context, None, START, lambda _: None)  # type: ignore[arg-type]

    [entry] = world.run(body)
    assert (entry.state, entry.memory) == ("starting", None)


def test_a_deleted_work_vm_is_no_entry(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[Any, ...]:
        context = SimpleNamespace()
        install(context, vms)
        await vms.request(session(), {})
        vm = (await records.live(vms.deps.db))[0]
        await vms.delete(vm, reason="released")
        return await entries(context, None, START, lambda _: None)  # type: ignore[arg-type]

    assert world.run(body) == ()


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
    assert (sample["mem_used_bytes"], sample["mem_probe"]) == (None, None)


@pytest.mark.parametrize("health", [memory.parse_proc(FILES), memory.MISSING])
def test_work_vm_memory_health_matches_the_outbox_contract(health: memory.Memory) -> None:
    entry = WorkvmEntry(
        "wvm-0a1b2c3d", SESSION, "running", None, 7 * GIB, 8 * GIB, None, 50 * GIB, 60, None, None, health
    )
    samples = outbox.samples_of(snapshot(workvms=(entry,)), DEVICE_ID, [])
    assert SchemaSet(str(REPO / "contracts")).errors("outbox/metrics.json", {"samples": samples}) == []
    sample = samples[-1]
    # the work VM's memory is what runs inside it, never the host's figure of the VM (`memory_bytes`), which is its own
    # field (DEVICE-LOAD)
    assert {key: sample[key] for key in health.fields()} == health.fields()
    assert sample["mem_used_bytes"] != 7 * GIB
    assert sample["host_mem_bytes"] == 7 * GIB


def test_the_current_job_of_a_work_vm() -> None:
    """DEVICE-LOAD: the newest running command of the VM, else the VM's own job (a test run's or CI check's VM)."""
    from agent_runner.workvm.manager import Identity, Run  # noqa: PLC0415

    row = SimpleNamespace(id="wvm-0a1b2c3d", scope="session", created_at=START)
    identity = Identity("o", "w", "t", SESSION)
    later = START + timedelta(minutes=2)
    runs = {
        "j-000000000001": Run(identity, "wvm-0a1b2c3d", "exec", "make", START),
        "j-000000000002": Run(identity, "wvm-0a1b2c3d", "browse", "https://example.test/", later),
        "j-000000000003": Run(identity, "wvm-99999999", "exec", "other", later + timedelta(minutes=1)),
    }
    assert workvm_metrics.current_job(row, runs) == ("j-000000000002", "browse", later)
    assert workvm_metrics.current_job(row, {}) == (None, None, None)
    test_vm = SimpleNamespace(id="wvm-0a1b2c3e", scope="run", created_at=START)
    assert workvm_metrics.current_job(test_vm, runs) == (None, "test", START)
    ci_vm = SimpleNamespace(id="wvm-0a1b2c3f", scope="ci", created_at=START)
    assert workvm_metrics.current_job(ci_vm, {}) == (None, "ci", START)
    # taken up after a restart: a command of the old daemon may run, unknown to `runs` - never "nothing"
    assert workvm_metrics.current_job(row, {}, {row.id}) == (None, "unknown", None)
    # the platform browser's and a login flow's VM: their work is no job of `runs`, but something runs
    for scope in ("browser", "login"):
        owned = SimpleNamespace(id="wvm-0a1b2c40", scope=scope, created_at=START)
        assert workvm_metrics.current_job(owned, {}) == (None, "unknown", None)
    assert workvm_metrics.current_job(row, runs, {row.id}) == ("j-000000000002", "browse", later)


@pytest.mark.parametrize("kind", ["browse", "unknown"])
def test_the_current_job_matches_the_outbox_contract(kind: str) -> None:
    entry = WorkvmEntry(
        "wvm-0a1b2c3d", SESSION, "running", None, None, 8 * GIB, None, 50 * GIB, 60, None, None,
        job_id="j-000000000002" if kind == "browse" else None, job_kind=kind, job_started_at=START,
    )  # fmt: skip
    samples = outbox.samples_of(snapshot(workvms=(entry,)), DEVICE_ID, [])
    assert SchemaSet(str(REPO / "contracts")).errors("outbox/metrics.json", {"samples": samples}) == []
    if kind == "unknown":
        return
    assert (samples[-1]["job_id"], samples[-1]["job_kind"], samples[-1]["job_started_at"]) == (
        "j-000000000002",
        "browse",
        "2026-11-23T10:00:00.000Z",
    )


@pytest.mark.parametrize("found", [cpu.MISSING, cpu.Cpu("ok", 0.5, 0.06, 99, 1.75, 2)])
def test_work_vm_cpu_health_matches_the_outbox_contract(found: cpu.Cpu) -> None:
    entry = WorkvmEntry(
        "wvm-0a1b2c3d", SESSION, "running", 0.4, None, 8 * GIB, None, 50 * GIB, 60, None, None, cpu=found
    )
    samples = outbox.samples_of(snapshot(workvms=(entry,)), DEVICE_ID, [])
    assert SchemaSet(str(REPO / "contracts")).errors("outbox/metrics.json", {"samples": samples}) == []
    sample = samples[-1]
    assert {key: sample[key] for key in found.fields()} == found.fields()
    assert sample["host_cpu_ratio"] == 0.4
