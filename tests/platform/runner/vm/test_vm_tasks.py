"""U-RUN-pool daemon tasks `vm-pool` and `vm-idle`, the shared manager, the uninstall cleaner and the token files
(05-runner.md sections 1.1, 1.2, 3.2, 3.5; ADR-027 section 4)."""

from __future__ import annotations

import asyncio
import io
import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner import admission, registry
from agent_runner.central import role
from agent_runner.errors import RunnerError
from agent_runner.store.pool import open_pool
from agent_runner.sync import extensions, outbox
from agent_runner.sync.runtime import ATTRIBUTE, SyncRuntime
from agent_runner.vm import capacity as capacity_module
from agent_runner.vm import heartbeat, hostload, lima, records, tasks, uninstall
from agent_runner.vm.capacity import Usage
from agent_runner.vm.lifecycle import VmManager
from agent_runner.vm.lima import Lima
from agent_runner.vm.pool import VmEnv
from agent_runner.vm.records import TokenStore
from tests.platform.runner import decided

from .guests import GOLDEN, PREFIX, WG_A, Harness, hub_start


def test_tasks_are_registered() -> None:
    names = [spec.name for spec in registry.tasks()]
    assert "vm-pool" in names
    assert "vm-idle" in names
    assert [c.name for c in registry.cleaners()] == ["vm-instances"]


class Stopper:
    """A fake manager that records calls and sets `stopping` after `rounds` loop turns."""

    def __init__(self, stopping: asyncio.Event, rounds: int) -> None:
        self.stopping = stopping
        self.rounds = rounds
        self.calls: list[str] = []
        self.reconciled = False
        self.golden_switch = self
        self.golden_cleanup = SimpleNamespace(run_pass=self.cleanup)
        self.on_demand: Any = None

    async def clean_pass(self) -> dict[str, int]:
        self.calls.append("on_demand")
        return {}

    async def run_pass(self) -> list[str]:
        self.calls.append("switch")
        return []

    async def cleanup(self) -> list[str]:
        self.calls.append("cleanup")
        return []

    async def missing_pass(self) -> list[str]:
        self.calls.append("missing")
        return []

    async def dedicated_pass(self) -> list[str]:
        self.calls.append("dedicated")
        return []

    async def replace_pass(self) -> list[str]:
        self.calls.append("replace")
        return []

    async def rebuild_pass(self) -> list[str]:
        self.calls.append("rebuild")
        return []

    def turn(self, name: str) -> None:
        self.calls.append(name)
        if self.calls.count(name) >= self.rounds:
            self.stopping.set()

    async def reconcile(self) -> None:
        self.calls.append("reconcile")

    async def refill(self) -> int:
        self.turn("refill")
        return 0

    async def wait_refill(self, timeout: float) -> None:
        self.calls.append(f"wait:{timeout:g}")

    async def wait_reconciled(self) -> None:
        self.calls.append("reconciled")

    async def health_pass(self) -> None:
        self.turn("health")

    async def idle_pass(self) -> list[str]:
        self.calls.append("idle")
        return []


def context(fake_clock: Any, manager: Any = None) -> SimpleNamespace:
    ctx = SimpleNamespace(
        stopping=asyncio.Event(),
        host=SimpleNamespace(sleep=fake_clock.sleep, clock=fake_clock, env={"PATH": "/usr/bin:/bin"}),
        log=io.StringIO(),
    )
    if manager is not None:
        vars(ctx)[tasks.MANAGER_KEY] = manager
    return ctx


def test_pool_task_reconciles_then_refills(fake_clock: Any) -> None:
    async def body() -> list[str]:
        ctx = context(fake_clock)
        fake = Stopper(ctx.stopping, rounds=2)
        vars(ctx)[tasks.MANAGER_KEY] = fake
        await tasks.run_pool(ctx)
        return fake.calls

    # the search for missing VMs (PR-4761), the golden switch (ADR-093) and the clean-up of unused goldens (HOT-38)
    # follow every refill
    assert asyncio.run(body()) == [
        "reconcile", "refill", "missing", "switch", "cleanup", "dedicated", "replace", "rebuild", "wait:60",
        "refill", "missing", "switch", "cleanup", "dedicated", "replace", "rebuild", "wait:60",
    ]  # fmt: skip


def test_an_own_device_cleans_up_before_every_refill(fake_clock: Any) -> None:
    async def body() -> list[str]:
        ctx = context(fake_clock)
        fake = Stopper(ctx.stopping, rounds=1)
        fake.on_demand = fake  # `vm.on_demand`: what nobody asked for goes before the pool is filled
        vars(ctx)[tasks.MANAGER_KEY] = fake
        await tasks.run_pool(ctx)
        return fake.calls

    assert asyncio.run(body())[:3] == ["reconcile", "on_demand", "refill"]


def test_a_failing_pass_is_logged_and_the_round_goes_on(fake_clock: Any) -> None:
    """HOT-59: one failing pass of a round ended the task (and, through the restart limit, the daemon)."""

    class Failing(Stopper):
        async def replace_pass(self) -> list[str]:
            self.calls.append("replace")
            raise PermissionError(13, "Permission denied", "/secret/path")

        async def health_pass(self) -> None:
            self.turn("health")
            raise OSError("probe")

    async def body() -> tuple[list[str], list[str], str]:
        ctx = context(fake_clock)
        fake = Failing(ctx.stopping, rounds=2)
        vars(ctx)[tasks.MANAGER_KEY] = fake
        await tasks.run_pool(ctx)
        pool = fake.calls
        ctx.stopping.clear()
        fake.calls = []
        await tasks.run_idle(ctx)
        return pool, fake.calls, ctx.log.getvalue()

    pool, idle, text = asyncio.run(body())
    assert pool.count("rebuild") == 2
    assert idle.count("health") == 2
    assert text.count("runner.vm pass_failed pass=replace_pass error=PermissionError errno=EACCES at=") == 2
    assert "runner.vm pass_failed pass=health_pass error=OSError at=" in text
    assert text.count("runner.alert pass_failing area=vm pass=replace_pass error=PermissionError errno=EACCES") == 1
    assert text.count("runner.alert pass_failing area=vm pass=health_pass") == 1
    assert "runner.alert pass_recovered" not in text
    assert "/secret" not in text


def test_idle_task_probes_every_5_s_and_stops_idle_vms_every_60_s(fake_clock: Any) -> None:
    async def body() -> list[str]:
        ctx = context(fake_clock)
        fake = Stopper(ctx.stopping, rounds=13)
        vars(ctx)[tasks.MANAGER_KEY] = fake
        await tasks.run_idle(ctx)
        return fake.calls

    calls = asyncio.run(body())
    assert calls[0] == "reconciled"
    assert calls.count("health") == 13
    assert calls.count("idle") == 1
    assert calls.index("idle") == calls.index("health") + 12 + 1
    assert set(fake_clock.sleeps) == {5.0}


def test_the_central_executors_linux_host_builds_a_manager_that_runs_no_vm(
    fake_clock: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`Config.container_host` (ADR-538 sections 1 and 2): its Lima answers every call as missing and it keeps no warm
    VM, whatever a central certificate says."""
    config = SimpleNamespace(
        vm_prefix=PREFIX, vm_pool_cpus=4, vm_pool_memory_mib=8192, vm_disk_gib=20, memory_reserve_mib=32768,
        vm_class="M6", pool_size=1, vm_idle_seconds=1800, home=tmp_path / "home", vm_load_max_percent=85,
        cpu_load_max_percent=80, guest_operator_root=True, vm_disk_free_min_mib=4096, container_host=True,
    )  # fmt: skip
    ctx = context(fake_clock)
    ctx.config = config
    ctx.pool = object()
    ctx.identity = None
    monkeypatch.setattr(registry, "capacity_usages", lambda: [])
    manager = tasks.build_manager(ctx)
    assert manager.env.central() is True
    with pytest.raises(lima.LimaNotInstalled):
        manager.env.lima.version()


def test_manager_for_builds_one_manager(fake_clock: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = SimpleNamespace(
        vm_prefix=PREFIX, vm_pool_cpus=4, vm_pool_memory_mib=8192, vm_disk_gib=20, memory_reserve_mib=32768,
        vm_class="M6", pool_size=1, vm_idle_seconds=1800, home=tmp_path / "home", vm_load_max_percent=85,
        cpu_load_max_percent=80, guest_operator_root=True, vm_disk_free_min_mib=4096,
    )  # fmt: skip
    ctx = context(fake_clock)
    ctx.config = config
    ctx.pool = object()
    ctx.identity = None
    monkeypatch.setattr(registry, "capacity_usages", lambda: [])  # no store behind this context
    manager = tasks.manager_for(ctx)
    assert tasks.manager_for(ctx) is manager
    assert isinstance(manager, VmManager)
    assert manager.env.lima.prefix == PREFIX
    assert manager.env.tokens.directory == tmp_path / "home" / "vm"
    assert manager.env.settings.pool_size == decided.PLATFORM["pool.session"] == 1
    assert manager.env.settings.operator_root is True  # the device's GUEST_OPERATOR_ROOT (ADR-465 addendum)
    assert manager.env.admission is admission.of(ctx)  # the device's one admission, shared with the work VMs
    assert manager.env.admission.cpu_load_max == 0.8
    assert manager.env.cpus() == os.cpu_count()
    # the load measurement of the heartbeat (ADR-819): one `HostLoad` per runner process, which keeps the previous CPU
    # reading, and the memory reading that is never a stand-in
    measure = cast(Any, manager.env.host_load)
    assert isinstance(measure.__self__, hostload.HostLoad)
    assert measure.__func__ is hostload.HostLoad.measure
    assert manager.env.measured_now_mib is capacity_module.fresh_used_mib
    assert manager.golden_cleanup.records == manager.env.golden_records == tmp_path / "home" / "golden"

    async def usage() -> Usage:
        return await manager.env.other_usage()

    assert asyncio.run(usage()) == Usage()
    manager.env.log("vm.test", {"a": 1})
    asyncio.run(manager.env.sink({"vm_id": "vm-00000001", "state": "pool"}))  # type: ignore[arg-type]
    manager.env.log("vm.empty", {})
    lines = ctx.log.getvalue().splitlines()
    assert lines[0] == "runner.vm.test a=1"
    assert lines[1] == 'runner.vm.state body={"state":"pool","vm_id":"vm-00000001"}'
    assert lines[2] == "runner.vm.empty"
    assert manager.env.physical_mib() > 0
    # The daemon's stop flag reaches the VM area (no clone once stopping, decisions KOR-03).
    assert manager.env.stopping() is False
    ctx.stopping.set()
    assert manager.env.stopping() is True
    # the warm pool follows this installation's central role (ADR-538 section 1): `role.current` of this context
    bound = cast(Any, manager.env.central)
    assert (bound.func, bound.args, bound.keywords) == (role.current, (ctx,), {})
    assert manager.env.central() is False  # no session service, so no desired state: no central executor
    monkeypatch.setattr(role, "current", lambda found: found is ctx)
    assert manager.env.central() is False  # bound to the function itself, not to a later replacement
    # a platform device builds and pools as before; an own device only on demand (`vm.on_demand`)
    assert manager.on_demand is None
    own = context(fake_clock)
    own.config, own.pool = config, object()
    own.identity = SimpleNamespace(device=SimpleNamespace(kind="org"))
    found = tasks.manager_for(own).on_demand
    assert found is not None
    assert found.home == tmp_path / "home"
    assert found.is_wanted() is False


# -- uninstall --------------------------------------------------------------------------------------------------


def test_uninstall_deletes_own_instances(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = harness.settings.__class__(**{**harness.settings.__dict__, "pool_size": 1})

    async def setup(manager: VmManager) -> Any:
        await manager.refill()
        return await hub_start(manager, WG_A)

    harness.run(setup)
    harness.fake.add(f"{PREFIX}arp-0000abcd")
    harness.fake.add(f"{PREFIX}something-else")
    harness.fake.add("cache-golden-0123456789ab")
    ctx = SimpleNamespace(config=SimpleNamespace(vm_prefix=PREFIX), host=SimpleNamespace(env={}), dsn=harness.dsn)
    deleted = uninstall.delete_instances(ctx, wrapper=Lima(harness.fake, prefix=PREFIX))
    assert f"{PREFIX}golden-{GOLDEN}" in deleted
    assert f"{PREFIX}arp-0000abcd" in deleted
    assert len(deleted) == 4  # the golden, the pool VM, the VM made for a session and the unknown one
    assert sorted(harness.fake.instances) == ["cache-golden-0123456789ab", f"{PREFIX}something-else"]
    # Without a store only the unknown pool clones are recognised.
    harness.fake.add(f"{PREFIX}arp-0000abce")
    no_store = SimpleNamespace(config=ctx.config, host=ctx.host, dsn=None)
    assert uninstall.delete_instances(no_store, wrapper=Lima(harness.fake, prefix=PREFIX)) == [f"{PREFIX}arp-0000abce"]
    assert uninstall.delete_instances(no_store, wrapper=Lima(harness.fake, prefix=PREFIX)) == []


def test_uninstall_without_lima(tmp_path: Path) -> None:
    ctx = SimpleNamespace(
        config=SimpleNamespace(vm_prefix=""), host=SimpleNamespace(env={"PATH": str(tmp_path)}), dsn=None
    )
    assert uninstall.delete_instances(ctx) == []
    uninstall.CLEANERS[0].run(ctx)


# -- token files ------------------------------------------------------------------------------------------------


def test_token_store(tmp_path: Path) -> None:
    store = TokenStore(tmp_path / "vm")
    assert store.known() == set()
    store.write("vm-0a1b2c3d", "token-value")
    path = tmp_path / "vm" / "vm-0a1b2c3d.token"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "vm").stat().st_mode) == 0o700
    assert store.read("vm-0a1b2c3d", records.token_hash("token-value")) == "token-value"
    with pytest.raises(RunnerError) as exists:
        store.write("vm-0a1b2c3d", "other")
    assert (exists.value.code, exists.value.name) == ("vm_token_exists", "vm-0a1b2c3d")
    with pytest.raises(RunnerError) as wrong:
        store.read("vm-0a1b2c3d", records.token_hash("other"))
    assert wrong.value.code == "vm_token_invalid"
    with pytest.raises(RunnerError):
        store.read("vm-0000beef", "x")
    os.symlink(path, tmp_path / "vm" / "vm-0000cafe.token")
    with pytest.raises(RunnerError):
        store.read("vm-0000cafe", records.token_hash("token-value"))
    (tmp_path / "vm" / "notes.txt").write_text("x", encoding="ascii")
    (tmp_path / "vm" / "vm-zz.token").write_text("x", encoding="ascii")
    assert store.known() == {"vm-0a1b2c3d", "vm-0000cafe"}
    with pytest.raises(RunnerError) as invalid:
        store.path("../x")
    assert invalid.value.code == "vm_id_invalid"
    store.remove("vm-0a1b2c3d")
    store.remove("vm-0a1b2c3d")
    assert not path.exists()
    assert json.dumps(sorted(store.known())) == '["vm-0000cafe"]'


def test_default_sink_log_and_unreachable_handler(harness: Harness) -> None:
    harness.add_golden()
    row = harness.run(lambda manager: hub_start(manager, WG_A))

    async def body(manager: VmManager) -> Any:
        env = manager.env
        plain = VmManager(
            VmEnv(lima=env.lima, db=env.db, settings=env.settings, tokens=env.tokens, physical_mib=env.physical_mib)
        )
        await plain.env.emit(row)
        plain.env.log("vm.nothing", {})
        await plain.reconcile()
        await plain.on_unreachable(row)
        return plain.env.dirs

    assert harness.run(body)


# -- outbox sink and heartbeat (RUN-02 extension points) ---------------------------------------------------------


class FakePusher:
    def __init__(self) -> None:
        self.notified = 0

    def notify(self) -> None:
        self.notified += 1


class FakeWs:
    def __init__(self) -> None:
        self.beats = 0

    def beat_soon(self) -> None:
        self.beats += 1


def test_vm_state_goes_to_the_outbox_and_the_heartbeat(harness: Harness, fake_clock: Any, tmp_path: Path) -> None:
    harness.add_golden()
    key = bytes(range(32))

    async def body() -> Any:
        db = await open_pool(harness.dsn)
        try:
            ctx = context(fake_clock)
            pusher, ws = FakePusher(), FakeWs()
            ctx.pool = db
            ctx.config = SimpleNamespace(
                vm_prefix=PREFIX, vm_pool_cpus=4, vm_pool_memory_mib=8192, vm_disk_gib=20, pool_size=1,
                vm_class="M6",
                memory_reserve_mib=32768, vm_idle_seconds=1800, home=tmp_path / "home",
                vm_load_max_percent=85, cpu_load_max_percent=85, guest_operator_root=False, vm_disk_free_min_mib=4096,
            )  # fmt: skip
            ctx.identity = None
            manager = tasks.manager_for(ctx)
            # the hub's switch `warm_vm_pool` on (ADR-1824): the warm VM's states are logged before the enrolment
            manager.env.lima, manager.env.warm_pool = Lima(harness.fake, prefix=PREFIX), lambda: True
            manager.env.physical_mib = lambda: 32768 + 4 * 8400

            async def idle() -> float:  # the test machine's own load and disk do not decide here
                return 0.0

            async def all_idle() -> admission.CpuSample:  # nor its busy cores (the admission measures them, Release 44)
                return admission.CpuSample(64.0, 64, "top")

            manager.env.admission.cpu_load, manager.env.admission.cpu_sample = idle, all_idle
            disk_free = manager.env.disk_free_mib
            manager.env.disk_free_mib = lambda: None if disk_free() is None else 1_000_000
            await manager.reconcile()
            await manager.refill()
            manager.env.warm_pool = lambda: False
            await manager.refill()  # it goes again: the figures below are the session VM's alone
            unenrolled = ctx.log.getvalue()
            vars(ctx)[ATTRIBUTE] = SyncRuntime(client=None, pusher=pusher, ws=ws, storage_key=key, wall=lambda: 0.0)  # type: ignore[arg-type]
            row = await hub_start(manager, WG_A)
            async with db.connection() as conn:
                cursor = await conn.execute(
                    "SELECT origin_seq, item_kind, body_ct FROM runner.outbox ORDER BY origin_seq"
                )
                items = [outbox.open_item(key, seq, kind, bytes(blob)) for seq, kind, blob in await cursor.fetchall()]
            first = await heartbeat.capacity(ctx)

            def measure(physical_mib: int, _used_mib: int | None) -> dict[str, int]:
                measured.append(physical_mib)
                return {"cpu_use_pct": 12, "memory_use_pct": 34}

            manager.env.host_load = measure
            timed = (await heartbeat.capacity(ctx, False), len(measured), await heartbeat.capacity(ctx, True))
            return (unenrolled, (pusher.notified, ws.beats), items, row, first, await heartbeat.vms(ctx), timed)
        finally:
            await db.close()

    measured: list[int] = []
    unenrolled, notified, items, row, capacity, vms, (early, asked_early, regular) = asyncio.run(body())
    # an early heartbeat measures nothing and does not read the counters; the regular one carries the measurement
    assert (early, asked_early) == (capacity, 0)
    assert regular == {**capacity, "cpu_use_pct": 12, "memory_use_pct": 34}
    assert measured == [32768 + 4 * 8400]
    assert "runner.vm.state body=" in unenrolled
    assert [item["state"] for item in items] == ["assigning", "running"]
    assert (items[-1]["vm_id"], items[-1]["wg_id"]) == (row.id, WG_A)
    assert notified == (2, 2)  # pushed and the heartbeat brought forward per state change
    assert capacity == {"vm_memory_budget_mib": capacity["vm_memory_budget_mib"], "vm_memory_used_mib": 8400,
                        "pool_ready": 0, "vm_pool_cpus": 4, "cpus": os.cpu_count(),
                        "memory_total_mib": 32768 + 4 * 8400,
                        "vms_running": 1, "sessions_active": 0, "work_vms_running": 0,
                        # the input of the capacity warning (DEVICE-CPU): the room beside the VM. The first
                        # heartbeat of a runner has no previous CPU reading, so it carries no load measurement, and
                        # the load average and its bound are no longer reported (ADR-819)
                        "memory_free_mib": 4 * 8400 - 8400,
                        # its inputs on their own (CAPACITY-STATE): no measurement here, so the promise is the use
                        "memory_measured_free_mib": 4 * 8400 - 8400, "memory_promised_mib": 8400,
                        "memory_promise_max_mib": 2 * 4 * 8400, "memory_queued_mib": 0, "vms_queued": 0,
                        **{key: capacity[key] for key in ("disk_free_mib",) if key in capacity}}  # fmt: skip
    assert vms == [{"vm_id": row.id, "state": "running"}]
    sections = extensions.heartbeat_sections()
    assert (sections["capacity"].provide, sections["vms"].provide) == (heartbeat.capacity, heartbeat.vms)
    # only the capacity is told whether the heartbeat is the regular one (it measures the load with that one only)
    assert (sections["capacity"].timed, sections["vms"].timed) == (True, False)


def test_the_usage_of_other_areas_is_summed_and_checked() -> None:
    async def work(context: Any) -> Usage:
        return Usage(vms=1, memory_mib=context)

    async def wrong(_context: Any) -> object:
        return (1, 2)

    assert asyncio.run(tasks.usage_of(4096, [work, work])()) == Usage(vms=2, memory_mib=8192)
    assert asyncio.run(tasks.usage_of(4096, [])()) == Usage()
    with pytest.raises(RunnerError) as caught:
        asyncio.run(tasks.usage_of(None, [wrong])())
    assert (caught.value.code, caught.value.name) == ("registry_invalid", "capacity")


def test_the_other_areas_give_room_back_in_turn_until_it_is_enough() -> None:
    """ADR-059 addendum 4: a workgroup VM asks the areas' `RECLAIM` hooks for the RAM it needs."""
    asked: list[tuple[str, int]] = []

    def area(name: str, gives: int) -> Any:
        async def give(context: Any, need_mib: int) -> int:
            asked.append((name, need_mib))
            return gives

        return give

    reclaim = tasks.reclaim_of("ctx", [area("vm", 0), area("workvm", 6144), area("other", 4096), area("last", 1)])
    assert asyncio.run(reclaim(8192)) == 10240
    assert asked == [("vm", 8192), ("workvm", 8192), ("other", 2048)]
    assert asyncio.run(tasks.reclaim_of("ctx", [])(8192)) == 0
    assert registry.capacity_reclaimers()  # the vm and workvm areas register one each


def test_pool_task_reconciles_only_once(fake_clock: Any) -> None:
    async def body() -> list[str]:
        ctx = context(fake_clock)
        fake = Stopper(ctx.stopping, rounds=1)
        fake.reconciled = True
        vars(ctx)[tasks.MANAGER_KEY] = fake
        await tasks.run_pool(ctx)
        return fake.calls

    assert asyncio.run(body()) == [
        "refill", "missing", "switch", "cleanup", "dedicated", "replace", "rebuild", "wait:60",
    ]  # fmt: skip
