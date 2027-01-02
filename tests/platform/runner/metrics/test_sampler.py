"""U-RUN-metrics sampler and task (08-monitoring.md section 2, 05-runner.md section 14): fake Lima VMs with real guest
control processes answering `GET /v1/metrics` (the guest collector reads the recorded Linux files of the guest suite),
a real store, recorded host probe output; both sinks written, sampling independent of the hub."""

from __future__ import annotations

import asyncio
import io
import os
import stat
import time
import uuid
from collections.abc import Sequence
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from agent_guest import metrics as guest_metrics
from agent_guest.schema import SchemaSet
from agent_guest.state import Session
from agent_runner import registry
from agent_runner.metrics import hostcpu, tasks
from agent_runner.metrics import sampler as sampler_module
from agent_runner.metrics import session as session_module
from agent_runner.metrics.sampler import Sampler
from agent_runner.sync import outbox as sync_outbox
from agent_runner.sync.runtime import ATTRIBUTE, SyncRuntime
from agent_runner.vm import tasks as vm_tasks
from agent_runner.vm.hostload import CpuTicks
from agent_runner.vm.lifecycle import VmManager
from agent_runner.vm.lima import LimaError
from agent_runner.vm.records import VmRow

from ..vm.guests import NOW, ORG, WG_A, WG_B, Harness
from .conftest import GUEST_FIXTURES, FakeRun, fixture, tools

REPO = Path(__file__).parents[4]
DEVICE_ID = "01930014-0000-7000-8000-000000000014"
WORKING = "01a1ee56-5e00-7003-8f1b-340691d99f03"  # has a cgroup in the guest fixtures
CHILD = "01a1ee56-5e00-7003-8f1b-340691d99f05"  # subagent session of WORKING (R-13.4)
RECENT = "01a1ee56-5e00-7003-8f1b-340691d99f06"  # stopped 5 min ago: still exported
OLD = "01a1ee56-5e00-7003-8f1b-340691d99f07"  # stopped 20 min ago: gone
FOREIGN = "01a1ee56-5e00-7003-8f1b-340691d99f08"  # reported by the guest, unknown to the store
TASK = "01930003-0000-7000-8000-000000000001"
OWNER = "01930004-0000-7000-8000-000000000001"
WALL = NOW.timestamp()
STORAGE_KEY = bytes(range(32))


class FakeNft:
    def __call__(self, argv: list[str], **kwargs: Any) -> Any:
        import subprocess  # noqa: PLC0415

        return subprocess.CompletedProcess(argv, 1, "", "nft: not here")


def guest_sources() -> guest_metrics.Sources:
    return guest_metrics.Sources(
        proc_root=str(GUEST_FIXTURES / "proc"),
        cgroup_root=str(GUEST_FIXTURES / "cgroup"),
        statvfs=lambda _path: os.statvfs_result((4096, 4096, 1000, 250, 200, 100, 50, 50, 0, 255)),
        clock_ticks=100,
        run=FakeNft(),
    )


def guest_session(session_id: str, state: str = "working") -> Session:
    return Session(session_id, -1, session_id.replace("-", "") * 2, state, f"/srv/sessions/{session_id}/work", None,
                   "2026-11-21T10:00:00.000Z")  # fmt: skip


def install_guest(harness: Harness, row: VmRow, *sessions: Session) -> None:
    service = harness.fake.farm.services[row.lima_name]  # type: ignore[union-attr]
    assert service.context is not None
    guest_metrics.install(service.context, guest_metrics.Collector(guest_sources()))
    for item in sessions:
        service.context.state.save_session(item)


def add_session(harness: Harness, session_id: str, vm_id: str | None, state: str, *, ended_minutes: int | None = None,
                parent: str | None = None) -> None:  # fmt: skip
    ended = None if ended_minutes is None else NOW - timedelta(minutes=ended_minutes)
    harness.sql(
        "INSERT INTO runner.session (id, task_id, org_id, wg_id, vm_id, parent_id, depth, state, credential_owner,"
        " created_at, ended_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (session_id, TASK, ORG, WG_A, vm_id, parent, 1 if parent else 0, state, OWNER, NOW - timedelta(minutes=30),
         ended),
    )  # fmt: skip


class FakePusher:
    def __init__(self) -> None:
        self.notified = 0
        self.rejected = 0  # HOT-44: items the hub rejected (`agent_runner_device_outbox_rejected_total`)

    def notify(self) -> None:
        self.notified += 1


def context_for(harness: Harness, manager: VmManager, textfile_dir: Path | None, *, enrolled: bool = True) -> Any:
    ctx = SimpleNamespace(
        config=SimpleNamespace(textfile_dir=textfile_dir, vm_disk_free_min_mib=1),
        pool=manager.env.db,
        identity=SimpleNamespace(device=SimpleNamespace(device_id=DEVICE_ID)) if enrolled else None,
        host=SimpleNamespace(env={"LIMA_HOME": "/lima"}, clock=harness.clock, sleep=harness.clock.sleep),
        log=io.StringIO(),
        stopping=asyncio.Event(),
    )
    vars(ctx)[vm_tasks.MANAGER_KEY] = manager
    if enrolled:
        ws = SimpleNamespace(connected=True)
        setattr(ctx, ATTRIBUTE, SyncRuntime(client=None, pusher=FakePusher(), ws=ws, storage_key=STORAGE_KEY,  # type: ignore[arg-type]
                                            wall=time.time))  # fmt: skip
    return ctx


def host_run(*rows_dirs: str) -> FakeRun:
    run = FakeRun()
    run.answers["lsof"] = (
        0,
        "".join(fixture("lsof.txt").replace("{VZ}", "92995").replace("{LIMA}", directory) for directory in rows_dirs),
    )
    run.answers["ps"] = (0, fixture("ps.txt"))
    return run


async def outbox_items(pool: Any) -> list[dict[str, Any]]:
    async with pool.connection() as conn:
        stored = await sync_outbox.load_batch(conn, STORAGE_KEY, 0, 100)
    return [item.body for item in stored if item.item_kind == "metrics"]


def test_the_metrics_task_is_registered() -> None:
    assert "metrics" in [spec.name for spec in registry.tasks()]


def check_textfile(path: Path, row: VmRow) -> None:
    text = path.read_text(encoding="utf-8")
    assert stat.S_IMODE(path.stat().st_mode) == 0o644
    assert f'agent_runner_vm_probe_ok{{vm="{row.id}",wg="{WG_A}"}} 1' in text
    assert f'agent_runner_vm_cordoned{{vm="{row.id}",wg="{WG_A}"}} 0' in text
    assert f'agent_runner_session_oom_kills_total{{vm="{row.id}",session="{WORKING}"}} 1' in text
    assert f'agent_runner_session_runtime_seconds{{vm="{row.id}",session="{CHILD}"}}' in text
    assert f'session="{RECENT}"' in text
    assert OLD not in text
    assert FOREIGN not in text
    assert "agent_runner_device_hub_connected 1" in text
    assert "agent_runner_device_outbox_held 3\n" in text
    assert "agent_runner_device_outbox_held_scopes 2\n" in text
    assert "\nagent_runner_process_threads " in text  # the daemon's own threads, for `agent-runner-threads-high`


def check_disk(entry: Any, ctx: Any, row: VmRow) -> None:
    """ADR-539: the guest's root file system of the fixture - 1000 blocks of 4 KiB, 250 free - is below the minimum of
    1 MiB of `context_for`; the alert is logged once for both rounds. The host's value of the disk file is there too."""
    assert entry.disk_used_bytes is not None
    assert entry.disk is not None
    assert (entry.disk.free_bytes, entry.disk.total_bytes, entry.disk.low) == (250 * 4096, 1000 * 4096, True)
    assert ctx.log.getvalue().count("runner.alert vm_disk_low vm_id=" + row.id) == 1


def check_outbox(items: list[dict[str, Any]], row: VmRow) -> None:
    schemas = SchemaSet(str(REPO / "contracts"))
    assert len(items) == 2
    for item in items:
        assert schemas.errors("outbox/metrics.json", item) == []
    kinds = [(sample["entity_kind"], sample["entity_id"]) for sample in items[0]["samples"]]
    assert ("device", DEVICE_ID) in kinds
    assert ("vm", row.id) in kinds
    assert ("session", RECENT) in kinds  # the final values once
    assert ("session", RECENT) not in [(s["entity_kind"], s["entity_id"]) for s in items[1]["samples"]]
    assert ("session", WORKING) in [(s["entity_kind"], s["entity_id"]) for s in items[1]["samples"]]


def test_sample_writes_the_textfile_and_the_outbox(harness: Harness, tmp_path: Path) -> None:
    harness.add_golden()
    textfile_dir = tmp_path / "textfile"
    textfile_dir.mkdir()

    async def body(manager: VmManager) -> tuple[Any, Any, Any, list[dict[str, Any]], Any]:
        row = await manager.ensure_vm(ORG, WG_A)
        install_guest(harness, row, guest_session(WORKING), guest_session(CHILD, "idle"), guest_session(FOREIGN))
        stopped_row = await manager.ensure_vm(ORG, WG_B)
        await manager.env.set_state(stopped_row, "stopped")
        harness.sql("INSERT INTO runner.vm_cordon (vm_id, cordoned_at) VALUES (%s, now())", (stopped_row.id,))
        add_session(harness, WORKING, row.id, "working")
        add_session(harness, CHILD, row.id, "idle", parent=WORKING)
        add_session(harness, RECENT, row.id, "stopped", ended_minutes=5)
        add_session(harness, OLD, row.id, "stopped", ended_minutes=20)
        add_session(harness, "01a1ee56-5e00-7003-8f1b-340691d99f09", None, "requested")
        # two scope queues (KOR-10, AUD-02 NB-09): items that wait outside the numbering are visible as metrics
        async with manager.env.db.connection() as conn:
            for scope_id in (WG_A, WG_A, WG_B):
                await conn.execute(
                    "INSERT INTO runner.outbox_held (scope, scope_id, item_kind, event_id, body_ct, created_at)"
                    " VALUES ('wg', %s, 'event', %s, '\\x00', now())",
                    (scope_id, str(uuid.uuid4())),
                )
        directory = harness.fake.instance_dir(row.lima_name)
        Path(directory, "ha.pid").write_text("92989\n", encoding="utf-8")
        Path(directory, "disk").write_bytes(b"\0" * 4096)
        ctx = context_for(harness, manager, textfile_dir)
        sampler = Sampler(ctx, tools(host_run(directory)), wall=lambda: WALL)
        first = await sampler.tick()
        harness.clock.now += 15
        second = await sampler.tick()
        return row, first, second, await outbox_items(manager.env.db), ctx

    row, first, second, items, ctx = harness.run(body)
    vm_entry = next(entry for entry in second.vms if entry.vm_id == row.id)
    assert vm_entry.probe_ok is True
    assert vm_entry.cpu_ratio == 0.0  # guest delta of two answers (the fixture does not move)
    # the memory is the footprints of VZ and hostagent, not their RSS
    assert (vm_entry.memory_bytes, vm_entry.cpus, vm_entry.broken) == ((8397 + 24) * 1024 * 1024, row.cpus, False)
    assert vm_entry.sessions == {"working": 1, "idle": 1, "stopped": 1}
    check_disk(vm_entry, ctx, row)
    assert vm_entry.net_rx_bytes == 2940810
    assert [entry.probe_ok for entry in second.vms if entry.vm_id != row.id] == [None]  # the stopped VM
    # the stopped VM is closed for new sessions (`vm cordon`): `agent_runner_vm_cordoned` 1 for it, 0 for the other
    assert sorted((entry.vm_id == row.id, entry.cordoned) for entry in second.vms) == [(False, True), (True, False)]
    assert [entry.session_id for entry in second.sessions] == [WORKING, CHILD, RECENT]
    by_id = {entry.session_id: entry for entry in second.sessions}
    assert by_id[WORKING].values is not None
    assert by_id[WORKING].values["oom_kills"] == 1
    assert by_id[WORKING].cpu_ratio == 0.0
    assert first.sessions[0].cpu_ratio is None
    assert by_id[RECENT].values is None
    assert by_id[RECENT].runtime_seconds == 25 * 60
    assert second.device.hub_connected is True
    assert second.device.values.ok is True
    assert (second.device.held, second.device.held_scopes) == (3, 2)
    check_cpu(vm_entry)
    assert (second.device.threads or 0) >= 1  # the threads of this test process (none would fail), as counted

    check_textfile(textfile_dir / "agent_runner.prom", row)
    check_outbox(items, row)
    assert getattr(ctx, ATTRIBUTE).pusher.notified == 2


class MacRun(FakeRun):
    """A Mac with one VM process and the PostgreSQL of the test's store: its server processes are the real ones, as the
    sampler names one of them by the connection it uses. `times`: the CPU time of both in this round."""

    def __init__(self, harness: Harness) -> None:
        super().__init__(host_run().answers)
        self.harness = harness
        self.times = ("", "")

    def __call__(self, argv: Sequence[str], timeout: float) -> Any:
        vm_time, store_time = self.times
        rows = [
            (92995, 1, vm_time, "com.apple.Virtualization.VirtualMachine"),
            (50, 1, store_time, "/opt/example/bin/postgres"),
            *(
                (row["pid"], 50, "0:00.00", "postgres: runner")
                for row in self.harness.sql("SELECT pid FROM pg_stat_activity WHERE datname = current_database()")
            ),
        ]
        text = "".join(f"{pid} {parent} 37.5 1024 10:00 {cpu} {args}\n" for pid, parent, cpu, args in rows)
        self.answers["ps-all"] = (0, text)
        return super().__call__(argv, timeout)


def test_the_cpu_of_a_mac_is_the_mean_between_two_rounds_and_split(harness: Harness) -> None:
    """HOST-CPU-SPLIT through the sampler: the counters and one `ps` of all processes per round, the store's own
    connection names the PostgreSQL, and the fields go out once the hub takes them."""
    harness.add_golden()

    async def body(manager: VmManager) -> tuple[Any, Any, list[dict[str, Any]], list[list[str]]]:
        await manager.ensure_vm(ORG, WG_A)
        ctx = context_for(harness, manager, None)
        manager.env.desired = lambda: {"report_host_cpu": True}
        counters = iter([CpuTicks(idle=1000, total=4000), CpuTicks(idle=1600, total=5000)])
        run = MacRun(harness)
        sampler = Sampler(ctx, tools(run, cpu_ticks=lambda: next(counters), mac=True), wall=lambda: WALL)
        usage = iter([10.0, 13.0])
        sampler.host_cpu = hostcpu.HostCpu(lambda: next(usage))
        run.times = ("10:00.00", "1:00.00")
        first = await sampler.tick()
        harness.clock.now += 15
        run.times = ("10:30.00", "1:03.00")
        second = await sampler.tick()
        return first, second, await outbox_items(manager.env.db), run.calls

    first, second, items, calls = harness.run(body)
    values = [
        (found.device.values.cpu_ratio, found.device.values.cpu_vm_ratio, found.device.values.cpu_platform_ratio)
        for found in (first, second)
    ]
    assert values == [(None, None, None), (4.0, 2.0, 0.4)]  # 40 % of 10 cores; 30 s in 15 s; 3 s and 3 s in 15 s
    sent = [item["samples"][0] for item in items]
    assert [(one["cpu_ratio"], one["cpu_vm_ratio"], one["cpu_platform_ratio"]) for one in sent] == values
    assert [call for call in calls if call[0] == "/bin/ps"] == [list(hostcpu.PS_ARGV)] * 2


def test_a_process_table_that_raises_costs_the_split_and_not_the_round(harness: Harness) -> None:
    harness.add_golden()

    class Raising(FakeRun):
        def __call__(self, argv: Sequence[str], timeout: float) -> Any:
            if list(argv) == list(hostcpu.PS_ARGV):
                raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
            return super().__call__(argv, timeout)

    async def body(manager: VmManager) -> tuple[Any, str]:
        ctx = context_for(harness, manager, None)
        counters = iter([CpuTicks(idle=1000, total=4000), CpuTicks(idle=1600, total=5000)])
        sampler = Sampler(ctx, tools(Raising(), cpu_ticks=lambda: next(counters), mac=True), wall=lambda: WALL)
        await sampler.tick()
        harness.clock.now += 15
        return (await sampler.tick()).device.values, ctx.log.getvalue()

    values, log = harness.run(body)
    assert (values.cpu_ratio, values.cpu_vm_ratio, values.cpu_platform_ratio) == (4.0, None, None)
    assert values.mem_used_bytes is not None
    assert log.count("runner.metrics processes_failed error=UnicodeDecodeError") == 2


def check_cpu(vm_entry: Any) -> None:
    # CPU health inside the guest (CPU-HEALTH): measured, no share while the counters stand still
    assert vm_entry.cpu is not None
    assert (vm_entry.cpu.probe, vm_entry.cpu.busy_ratio, vm_entry.cpu.job_busy_ratio) == ("ok", None, None)


def test_a_vm_set_aside_is_sampled_broken_and_gone_vms_are_forgotten(harness: Harness) -> None:
    """HOT-34: the sample of a VM set aside after a failed restart carries the state `broken` (the hub's group "set
    aside"); the memory watch forgets the VMs that are gone."""
    harness.add_golden()

    async def body(manager: VmManager) -> tuple[Any, list[dict[str, Any]], str, dict[str, Any]]:
        row = await manager.ensure_vm(ORG, WG_B)
        await manager.env.set_state(row, "stopped")

        async def broken() -> list[Any]:
            return [SimpleNamespace(vm_id=row.id)]

        manager.broken = broken  # type: ignore[method-assign]
        sampler = Sampler(context_for(harness, manager, None), tools(host_run()), wall=lambda: WALL)
        sampler.memory.alarmed["vm-0000dead"] = ("reserve",)
        found = await sampler.tick()
        return found, await outbox_items(manager.env.db), row.id, dict(sampler.memory.alarmed)

    found, items, vm_id, alarmed = harness.run(body)
    entry = next(item for item in found.vms if item.vm_id == vm_id)
    assert (entry.broken, found.device.vms_broken) == (True, 1)
    assert [s["state"] for s in items[0]["samples"] if s["entity_id"] == vm_id] == ["broken"]
    assert alarmed == {}  # the watch forgot the VM that is gone


def test_sampling_goes_on_without_hub_textfile_or_lima(harness: Harness, tmp_path: Path) -> None:
    harness.add_golden()
    readonly = tmp_path / "readonly"
    readonly.mkdir()
    readonly.chmod(0o500)

    async def body(manager: VmManager) -> tuple[Any, Any, list[dict[str, Any]], str]:
        row = await manager.ensure_vm(ORG, WG_A)
        add_session(harness, WORKING, row.id, "working")
        # the guest's /proc is missing: its collector answers 503 on every host (a default collector would read the
        # real /proc of a Linux host and answer)
        service = harness.fake.farm.services[row.lima_name]  # type: ignore[union-attr]
        assert service.context is not None
        missing = replace(guest_sources(), proc_root=str(tmp_path / "no-proc"))
        guest_metrics.install(service.context, guest_metrics.Collector(missing))
        ctx = context_for(harness, manager, readonly)
        getattr(ctx, ATTRIBUTE).ws.connected = False
        failing = FakeRun({})
        sampler = Sampler(ctx, tools(failing), wall=lambda: WALL)
        first = await sampler.tick()

        def broken_list() -> list[Any]:
            raise LimaError("lima_timeout", "list")

        manager.env.lima.list = broken_list  # type: ignore[method-assign]
        second = await sampler.tick()
        return first, second, await outbox_items(manager.env.db), ctx.log.getvalue()

    try:
        first, second, items, log = harness.run(body)
    finally:
        readonly.chmod(0o700)
    assert first.vms[0].probe_ok is False
    assert first.device.values.ok is False
    assert first.device.hub_connected is False
    assert second.vms[0].probe_ok is False
    assert second.vms[0].disk_limit_bytes is None
    assert "runner.metrics textfile_failed error=PermissionError" in log
    assert "runner.metrics lima_list_failed code=lima_timeout" in log
    assert items == []  # held in runner.metric_pending while the WebSocket is closed
    pending = harness.sql("SELECT jsonb_array_length(samples) AS n FROM runner.metric_pending ORDER BY id")
    assert [row["n"] for row in pending] == [3, 3]  # device, VM and session of each round


def test_not_enrolled_device_writes_only_the_textfile(harness: Harness, tmp_path: Path) -> None:
    harness.add_golden()

    async def body(manager: VmManager) -> tuple[Any, Any]:
        await manager.ensure_vm(ORG, WG_A)
        ctx = context_for(harness, manager, tmp_path, enrolled=False)
        snap = await Sampler(ctx, tools(FakeRun({})), wall=lambda: WALL).tick()
        return snap, await outbox_items(manager.env.db)

    snap, items = harness.run(body)
    assert snap.device.hub_connected is False
    assert items == []
    assert (tmp_path / "agent_runner.prom").exists()


def test_outbox_failure_is_logged(harness: Harness, tmp_path: Path) -> None:
    harness.add_golden()

    async def body(manager: VmManager) -> str:
        await manager.ensure_vm(ORG, WG_A)
        ctx = context_for(harness, manager, None)
        runtime = getattr(ctx, ATTRIBUTE)
        setattr(ctx, ATTRIBUTE, replace(runtime, storage_key=b"short"))
        await Sampler(ctx, tools(FakeRun({})), wall=lambda: WALL).tick()
        return str(ctx.log.getvalue())

    assert "runner.metrics outbox_failed error=" in harness.run(body)


def test_task_loop_samples_every_15_s_and_survives_failures(fake_clock: Any) -> None:
    class Flaky:
        def __init__(self, stopping: asyncio.Event) -> None:
            self.stopping = stopping
            self.rounds = 0
            self.lines: list[str] = []

        async def tick(self) -> None:
            self.rounds += 1
            fake_clock.now += 4.0
            if self.rounds == 2:
                raise RuntimeError("secret detail")
            if self.rounds == 3:
                self.stopping.set()

        def line(self, text: str) -> None:
            self.lines.append(text)

    ctx = SimpleNamespace(stopping=asyncio.Event(), host=SimpleNamespace(clock=fake_clock, sleep=fake_clock.sleep))
    flaky = Flaky(ctx.stopping)
    vars(ctx)[tasks.SAMPLER_KEY] = flaky
    asyncio.run(tasks.run(ctx))
    assert flaky.rounds == 3
    assert flaky.lines == ["sample_failed error=RuntimeError"]
    assert fake_clock.sleeps == [11.0, 11.0, 11.0]


def test_sampler_for_builds_once_with_options() -> None:
    options = tasks.MetricsOptions(wall=lambda: 5.0)
    ctx = SimpleNamespace(metrics_options=options)
    built = tasks.sampler_for(ctx)
    assert tasks.sampler_for(ctx) is built
    assert built.wall() == 5.0
    plain = tasks.sampler_for(SimpleNamespace())
    assert plain.wall is time.time
    assert isinstance(plain, sampler_module.Sampler)


def test_session_tracker_cpu_ratio_and_resets() -> None:
    from agent_runner.metrics.parsers import GuestMetrics, GuestSession  # noqa: PLC0415
    from agent_runner.sessions.records import LocalSession  # noqa: PLC0415

    row = LocalSession(WORKING, TASK, ORG, WG_A, "vm-0a1b2c3d", None, 0, "working", None, None, None, OWNER,
                       NOW - timedelta(minutes=1), None, None)  # fmt: skip

    def answer(usage: int) -> dict[str, GuestMetrics | None]:
        values: dict[str, int | None] = {"cpu_usage_usec": usage}
        session = GuestSession(WORKING, "working", values)
        return {"vm-0a1b2c3d": GuestMetrics({}, 0.0, (session,))}

    tracker = session_module.SessionTracker()
    assert tracker.entries([row], answer(1_000_000), NOW, 10.0)[0].cpu_ratio is None
    assert tracker.entries([row], answer(4_000_000), NOW, 12.0)[0].cpu_ratio == 1.5
    assert tracker.entries([row], answer(100), NOW, 14.0)[0].cpu_ratio is None  # counter reset
    assert tracker.entries([row], answer(200), NOW, 14.0)[0].cpu_ratio is None  # no time passed
    unreachable = tracker.entries([row], {"vm-0a1b2c3d": None}, NOW, 16.0)[0]
    assert (unreachable.reachable, unreachable.values) == (False, None)  # running and not reported: no stale values
    ended = replace(row, state="stopped", ended_at=NOW)
    final = tracker.entries([ended], {"vm-0a1b2c3d": None}, NOW, 16.0)[0]
    assert (final.values, final.cpu_ratio, final.runtime_seconds) == ({"cpu_usage_usec": 200}, None, 60)
    assert tracker.entries([], {}, NOW, 18.0) == []
    assert tracker.last == {}
    assert tracker.cpu == {}


def test_session_rows_retention(harness: Harness) -> None:
    async def body(manager: VmManager) -> list[str]:
        add_session(harness, WORKING, "vm-0a1b2c3d", "working")
        add_session(harness, RECENT, "vm-0a1b2c3d", "failed", ended_minutes=14)
        add_session(harness, OLD, "vm-0a1b2c3d", "failed", ended_minutes=16)
        add_session(harness, CHILD, "vm-0a1b2c3d", "stopped")  # ended without a time: not kept
        rows = await session_module.session_rows(manager.env.db, NOW)
        return [row.id for row in rows]

    assert harness.run(body) == [WORKING, RECENT]


DISK = {"disk_total_bytes": 40 * 1024**3, "disk_used_bytes": 10 * 1024**3}
"""The root file system of a guest answer: 30 GiB of 40 free."""


def test_a_session_vm_reports_its_guest_root_from_its_metrics_answer() -> None:
    """#1865 (`sampler.session_vm_disk`): the root's total and used bytes as the guest's `GET /v1/metrics` gives them,
    what it can still write and its free inodes null (not in that answer, never derived), no task volume; a VM that
    is not probed is `not_running`, one whose guest did not answer `failed`, each without a figure."""
    from agent_runner.metrics import guestdisk  # noqa: PLC0415
    from agent_runner.metrics.parsers import GuestMetrics  # noqa: PLC0415

    read = sampler_module.session_vm_disk(True, GuestMetrics(DISK, 0.1, ()))
    assert read.fields() == {
        "disk_guest_probe": "ok",
        "guest_root_total_bytes": 40 * 1024**3,
        "guest_root_used_bytes": 10 * 1024**3,
        "guest_root_avail_bytes": None,
        "guest_root_inodes_free": None,
        "guest_task_total_bytes": None,
        "guest_task_used_bytes": None,
        "guest_task_avail_bytes": None,
        "guest_task_inodes_free": None,
    }
    assert sampler_module.session_vm_disk(False, None) == guestdisk.Reading(guestdisk.NOT_RUNNING)
    assert sampler_module.session_vm_disk(True, None) == guestdisk.Reading(guestdisk.FAILED)


def test_vm_uptime_falls_back_to_the_guest() -> None:
    from agent_runner.metrics.parsers import GuestMetrics  # noqa: PLC0415

    row = VmRow("vm-0a1b2c3d", "wp-test-arp-1", "g1", WG_A, ORG, "running", "x", 4, 8192, NOW, NOW, NOW)
    guest = GuestMetrics({"cpu_usage_usec": 5, "uptime_seconds": 1234, **DISK}, 0.1, ())
    sampler = Sampler(SimpleNamespace(config=SimpleNamespace(vm_disk_free_min_mib=4096)), tools(FakeRun({})))
    entry = sampler._vm_entry(row=row, instance=None, host=None, guest=guest, clock=1.0, states={}, broken=False)
    assert (entry.uptime_seconds, entry.cpu_ratio, entry.probe_ok) == (1234, None, True)
    # without host values a running VM names the failed read, a stopped one `not_running` (#1865)
    assert entry.disk_host_probe == "failed"
    stopped = replace(row, state="stopped")
    idle = sampler._vm_entry(row=stopped, instance=None, host=None, guest=None, clock=1.0, states={}, broken=False)
    assert idle.disk_host_probe == "not_running"


def test_work_vm_cpu() -> None:
    """CPU-HEALTH: a running work VM's reading becomes a sample (`unavailable` without one), with the busy share of its
    job limit once two answers give a busy share; a starting one has none."""
    from agent_runner.metrics.cpu import MISSING as NO_CPU  # noqa: PLC0415
    from agent_runner.metrics.cpu import Counters, Reading  # noqa: PLC0415
    from agent_runner.metrics.workvm import WorkvmEntry  # noqa: PLC0415

    entry = WorkvmEntry("wvm-0a1b2c3d", WORKING, "running", None, None, 8 * 1024**3, None, 50, 10, None, None)
    sampler = Sampler(SimpleNamespace(), tools(FakeRun({})))
    probed = replace(entry, probed=True, cpu_reading=Reading(Counters(1, 10), 4))
    silent = replace(entry, workvm_id="wvm-0a1b2c3e", probed=True)
    starting = replace(entry, workvm_id="wvm-0a1b2c3f", state="starting")
    done = sampler._workvm_cpu((probed, silent, starting))
    assert (done[0].cpu.probe if done[0].cpu else None, done[1].cpu, done[2].cpu) == ("ok", NO_CPU, None)
    later = replace(probed, cpu_reading=Reading(Counters(7, 20), 4))
    [again] = sampler._workvm_cpu((later,))
    assert again.cpu is not None
    # 60 % of 4 vCPUs is 80 % of the 3 its jobs may use (#374)
    assert (again.cpu.busy_ratio, again.cpu.job_busy_ratio) == (0.6, 0.8)


def test_the_vm_entry_carries_the_guest_services() -> None:
    """HOT-55: the memory of the guest services goes from the guest's answer into the VM entry (textfile gauges)."""
    from agent_runner.metrics.parsers import GuestMetrics, GuestService  # noqa: PLC0415

    row = VmRow("vm-0a1b2c3d", "wp-test-arp-1", "g1", WG_A, ORG, "running", "x", 4, 8192, NOW, NOW, NOW)
    services = {"control": GuestService(30_000_000, 12), "api": GuestService(20_000_000, 5)}
    guest = GuestMetrics({"cpu_usage_usec": 5, "uptime_seconds": 1, **DISK}, 0.1, (), services=services)
    sampler = Sampler(SimpleNamespace(config=SimpleNamespace(vm_disk_free_min_mib=4096)), tools(FakeRun({})))
    entry = sampler._vm_entry(row=row, instance=None, host=None, guest=guest, clock=1.0, states={}, broken=False)
    assert entry.guest_services == services
    unanswered = sampler._vm_entry(row=row, instance=None, host=None, guest=None, clock=1.0, states={}, broken=False)
    assert unanswered.guest_services == {}
