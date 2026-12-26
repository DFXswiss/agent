"""The work VM start queue after the restart of release 48 (owner, 2026-12-03: an overload is a bug, never a wait for a
free VM). On the 512 GiB device starts waited up to six minutes (`queue_ms=377724`) while the boot took nine seconds:
the slot accounts stopped at the RAM without the overcommit, an idle VM never gave its slot to a waiting request, a
restart gave every VM it took up another `WORKVM_IDLE_SECONDS` in its slot, and a busy 1-minute load held every start
back until it had fallen. These tests keep each part shut and keep the alarm of a wait above 60 s."""

from __future__ import annotations

import asyncio
import concurrent.futures
import dataclasses
import threading
from datetime import timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_runner.admission import CPU, SESSION, WORK, Admission, Demand, Device
from agent_runner.github import snapshot
from agent_runner.operations.extensions import OperationFailed
from agent_runner.store.migrate import migrate
from agent_runner.workvm import accounts, manager, records
from agent_runner.workvm.manager import WorkVms
from agent_runner.workvm.records import WorkVm

from .kit import ORG, START, TASK, TASK_B, WG, World, session

TASK_C = "0193000a-0000-7000-8000-0000000000c1"


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)
    created.settings = dataclasses.replace(created.settings, slots=2, queue_seconds=10)

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


def main_of(task_id: str) -> str:
    return "0193000b" + task_id[8:]


def of(task_id: str) -> Any:
    return session(main_of(task_id), task_id=task_id)


def working(world: World, *task_ids: str) -> None:
    """The main session of each task works on this device (its VM is not idle while it was used lately)."""
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        for task_id in task_ids:
            conn.execute(
                "INSERT INTO runner.session (id, task_id, org_id, wg_id, state, depth, created_at)"
                " VALUES (%s, %s, %s, %s, 'working', 0, %s)",
                (main_of(task_id), task_id, ORG, WG, START),
            )


async def vm_of(vms: WorkVms, task_id: str) -> WorkVm:
    found = await records.for_scope(vms.deps.db, task_id=task_id, session_id=None)
    assert found is not None
    return found


def states(world: World) -> list[tuple[str, str | None]]:
    return [(body["state"], body["reason"]) for _i, kind, body in world.events if kind == "workvm.state"]


def waits(world: World) -> int:
    """The rows of the queue's mirror (`runner.workvm_wait`, what `agent-runner doctor` reads)."""
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        row = conn.execute("SELECT count(*) FROM runner.workvm_wait").fetchone()
        assert row is not None
        return int(row[0])


def phases(world: World) -> list[str]:
    return [line for line in world.logs if line.startswith("runner.workvm start_phases")]


# -- a start never waits for a thread of the event loop's default pool ----------------------------------------------


def test_a_start_is_not_held_by_blocking_calls_in_the_default_pool(world: World) -> None:
    """Long `limactl` starts, stops and clones could hold every thread of the default pool, and the clone and start of
    the next VM would wait behind them. Here the only thread of the default pool is held for the whole start; the
    `limactl` calls run in their own pool (`lima.blocking`). Red before: the clone waited for the held thread and the
    start ran into its bound."""
    world.settings = dataclasses.replace(world.settings, pool_size=0)

    async def body(vms: WorkVms) -> list[Any]:
        asyncio.get_running_loop().set_default_executor(concurrent.futures.ThreadPoolExecutor(max_workers=1))
        started, release = threading.Event(), threading.Event()

        def hold() -> None:
            started.set()
            release.wait(30)

        held = asyncio.ensure_future(asyncio.to_thread(hold))
        while not started.is_set():  # the only thread of the default pool is taken before the request
            await asyncio.sleep(0.01)
        try:
            created = await asyncio.wait_for(vms.request(of(TASK), {"cpus": 4}), 10)
        finally:
            release.set()
            await held
        return [created["created"], sorted({operation for operation, _slot in world.calls} & {"clone", "start"})]

    assert world.run(body) == [True, ["clone", "start"]]


# -- the slot accounts never hold a request back while an idle VM could give way ------------------------------------


def test_after_a_restart_a_vm_idle_before_it_gives_its_slot_to_a_new_request_at_once(world: World) -> None:
    """Every slot is held by a VM the restart took up; both were last used long before it. A new request gets a slot
    at once: the least recently used VM is stopped (`idle`, its disk stays). Red before: the restart gave both VMs
    another 10 minutes (`last_used_at` = the restart) and no idle VM gave a slot back - the request timed out."""
    working(world, TASK, TASK_B, TASK_C)

    async def body(vms: WorkVms) -> list[Any]:
        await vms.request(of(TASK), {"cpus": 4})
        world.now += timedelta(seconds=30)
        await vms.request(of(TASK_B), {"cpus": 4})
        world.now += timedelta(seconds=world.settings.idle_seconds + 30)  # the runner restarts much later
        restarted = WorkVms(vms.deps)
        await restarted.reconcile()
        adopted = [(await vm_of(restarted, task)).last_used_at for task in (TASK, TASK_B)]
        world.sleeps.clear()
        created = await restarted.request(of(TASK_C), {"cpus": 4})
        return [adopted, created["created"], (await vm_of(restarted, TASK)).state, list(world.sleeps)]

    adopted, created, first, sleeps = world.run(body)
    assert adopted == [START, START + timedelta(seconds=30)]  # their real last use, not the restart
    assert (created, first, sleeps) == (True, "stopped", [])  # no poll: it never waited
    assert ("stopped", "idle") in states(world)
    assert any(line.startswith("runner.workvm gave_slot slot=0 workvm_id=") for line in world.logs)
    assert phases(world)[-1].endswith("held_back=none")


def test_a_vm_used_just_before_a_restart_is_not_idle_after_it(world: World) -> None:
    """Review of the change: the last use of a call is stored (`last_used_at`), so a restart that keeps it does not
    make a VM started long ago but used seconds before the restart look idle - its session's services stay."""
    world.settings = dataclasses.replace(world.settings, slots=1, queue_seconds=4)
    world.scripts["true"] = (b"", "exited", 0)
    working(world, TASK, TASK_B)

    async def body(vms: WorkVms) -> list[Any]:
        await vms.request(of(TASK), {"cpus": 4})
        world.now += timedelta(seconds=world.settings.idle_seconds + 300)  # started long ago
        await vms.call(None, of(TASK), "workvm_exec", {"cpus": 4, "command": "true", "sync": "none"})
        world.helper.jobs.clear()
        used = (await vm_of(vms, TASK)).last_used_at
        restarted = WorkVms(vms.deps)
        await restarted.reconcile()
        with pytest.raises(OperationFailed) as late:
            await restarted.request(of(TASK_B), {"cpus": 4})
        return [used >= START + timedelta(seconds=world.settings.idle_seconds + 300), late.value.code,
                await restarted.idle_pass(), (await vm_of(restarted, TASK)).state]  # fmt: skip

    assert world.run(body) == [True, "timeout", [], "running"]


def test_a_vm_in_use_keeps_its_slot_and_a_wait_above_a_minute_raises_the_alarm(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Running work is never ended for a slot: both VMs were used seconds ago by working sessions, so the request waits
    (held back by `slot`) until a task closes. A wait longer than `SLOW_QUEUE_SECONDS` (0 here) raises the alarm: the
    log line `runner.alert workvm_start_wait` and the audit row of `Deps.slow_start`."""
    working(world, TASK, TASK_B, TASK_C)
    raised: list[tuple[str, str]] = []

    async def body(vms: WorkVms) -> list[Any]:
        async def slow_start(target: str, _seconds: int, held_back: str) -> None:
            raised.append((target, held_back))

        vms.deps.slow_start = slow_start
        await vms.request(of(TASK), {"cpus": 4})
        await vms.request(of(TASK_B), {"cpus": 4})
        monkeypatch.setattr(manager, "SLOW_QUEUE_SECONDS", 0.0)  # only the start that waits counts here
        polled = asyncio.Event()

        async def hold(_seconds: float) -> None:
            polled.set()
            await asyncio.Event().wait()

        vms.deps.sleep = hold
        waiting = asyncio.ensure_future(vms.request(of(TASK_C), {"cpus": 4}))
        await asyncio.wait_for(polled.wait(), 5)
        held, mirrored = vms.queue[0].reason, waits(world)
        await vms.close_task(TASK)
        created = await asyncio.wait_for(waiting, 5)
        await asyncio.gather(*vms.alarms)
        return [held, mirrored, created["workvm_id"], (await vm_of(vms, TASK_B)).state]

    held, mirrored, created, other = world.run(body)
    assert (held, mirrored, other) == ("slot", 1, "running")
    assert raised == [(created, "slot")]
    assert phases(world)[-1].endswith("held_back=slot")
    assert any(
        line.startswith(f"runner.alert workvm_start_wait workvm_id={created} queue_s=")
        and line.endswith("held_back=slot outcome=started")
        for line in world.logs
    )


def test_the_mirror_of_a_request_ends_when_it_gets_its_vm_not_after_the_boot(world: World) -> None:
    """Review: `agent-runner doctor` reads the mirror; it counts the wait in the queue, so the row goes once the request
    got its slot - the clone and the boot that follow are no wait (red before: the row stayed until the VM ran)."""
    opened = asyncio.Event()
    seen: list[int] = []

    async def body(vms: WorkVms) -> str:
        async def base_for(_slot: int, image: str) -> str:
            seen.append(waits(world))  # cloning now: the request no longer waits
            await opened.wait()
            return image

        vms.deps.base_for = base_for
        started = asyncio.ensure_future(vms.request(of(TASK), {"cpus": 4}))
        for _ in range(300):
            if seen:
                break
            await asyncio.sleep(0.01)
        opened.set()
        return str((await started)["state"])

    assert world.run(body) == "running"
    assert seen == [0]


@pytest.mark.parametrize("cancel", [False, True])
def test_a_long_wait_that_ends_without_a_vm_raises_the_alarm(
    world: World, monkeypatch: pytest.MonkeyPatch, cancel: bool
) -> None:
    """Review: the worst waits end without a VM - the queue time runs out, or the operation is cancelled. They raise
    the alarm as well (`outcome=timeout` / `cancelled`; no work VM yet: `none`)."""
    world.settings = dataclasses.replace(world.settings, slots=1, queue_seconds=4)
    working(world, TASK, TASK_B)
    raised: list[tuple[str, str]] = []

    async def body(vms: WorkVms) -> str:
        async def slow_start(target: str, _seconds: int, held_back: str) -> None:
            raised.append((target, held_back))

        vms.deps.slow_start = slow_start
        await vms.request(of(TASK), {"cpus": 4})  # in use: it keeps the only slot
        monkeypatch.setattr(manager, "SLOW_QUEUE_SECONDS", -1.0)
        if cancel:
            polled = asyncio.Event()

            async def hold(_seconds: float) -> None:
                polled.set()
                await asyncio.Event().wait()

            vms.deps.sleep = hold
            waiting = asyncio.ensure_future(vms.request(of(TASK_B), {"cpus": 4}))
            await asyncio.wait_for(polled.wait(), 5)
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiting
            outcome = "cancelled"
        else:
            with pytest.raises(OperationFailed):
                await vms.request(of(TASK_B), {"cpus": 4})
            outcome = "timeout"
        await asyncio.gather(*vms.alarms)
        return outcome

    outcome = world.run(body)
    assert raised == [("none", "slot")]
    assert any(
        line.startswith("runner.alert workvm_start_wait workvm_id=none queue_s=")
        and line.endswith(f"held_back=slot outcome={outcome}")
        for line in world.logs
    )


def test_a_long_wait_whose_start_then_fails_raises_the_alarm(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Second review: the request got its slot after a long wait, then the boot failed - reported with `failed`."""
    world.fail.add("start")
    monkeypatch.setattr(manager, "SLOW_QUEUE_SECONDS", -1.0)

    async def body(vms: WorkVms) -> str:
        with pytest.raises(OperationFailed) as failed:
            await vms.request(of(TASK), {"cpus": 4})
        await asyncio.gather(*vms.alarms)
        return failed.value.code

    assert world.run(body) == "upstream_error"
    assert any(
        line.startswith("runner.alert workvm_start_wait workvm_id=wvm-") and line.endswith("outcome=failed")
        for line in world.logs
    )


WORKVM_ROW = (
    "INSERT INTO runner.workvm (id, lima_name, slot, scope, task_id, requested_by, org_id, wg_id, size, cpus,"
    " memory_mib, disk_gib, image, state, created_at, last_used_at) VALUES (%s, %s, %s, 'task', %s, %s, %s, %s,"
    " 'standard', 4, 8192, 50, 'img', 'stopped', %s, %s)"
)
POOL_ROW = (
    "INSERT INTO runner.workvm_pool (lima_name, slot, image, memory_mib, state, created_at)"
    " VALUES (%s, %s, 'img', 8192, 'ready', %s)"
)
WAIT_ROW = "INSERT INTO runner.workvm_wait (ticket, slot, since) VALUES (%s, %s, %s)"


def test_the_store_holds_slots_up_to_249_and_no_further(world: World) -> None:
    """Second review: migration `0067_workvm_slot_range` gives the three tables the range of 250 slot accounts
    (`firewall.MAX_SLOTS`; before: 100)."""

    def values(statement: str, slot: int) -> tuple[Any, ...]:
        if statement == WORKVM_ROW:
            return (f"wvm-0000{slot:04x}", f"wp-t-{slot}", slot, TASK, TASK, ORG, WG, START, START)
        if statement == POOL_ROW:
            return (f"wp-t-pool-{slot}", slot, START)
        return (f"{slot:016x}", slot, START)

    with psycopg.connect(world.dsn, autocommit=True) as conn:
        for statement in (WORKVM_ROW, POOL_ROW, WAIT_ROW):
            conn.execute(statement, values(statement, 249))
            with pytest.raises(psycopg.errors.CheckViolation):
                conn.execute(statement, values(statement, 250))


def test_a_wait_that_ends_in_a_failure_names_it() -> None:
    assert manager._outcome(RuntimeError("x")) == "failed"
    assert manager._outcome(OperationFailed("upstream_error", message="x")) == "failed"


def test_a_failing_alarm_is_logged_and_never_holds_the_start(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(manager, "SLOW_QUEUE_SECONDS", -1.0)

    async def body(vms: WorkVms) -> str:
        async def broken(_target: str, _seconds: int, _held_back: str) -> None:
            raise RuntimeError("outbox")

        vms.deps.slow_start = broken
        created = await vms.request(of(TASK), {"cpus": 4})
        await asyncio.gather(*vms.alarms, return_exceptions=True)
        await asyncio.sleep(0)
        return str(created["state"])

    assert world.run(body) == "running"
    assert "runner.workvm start_wait_alert_failed error=RuntimeError" in world.logs


def test_the_default_alarm_does_nothing(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(manager, "SLOW_QUEUE_SECONDS", -1.0)

    async def body(vms: WorkVms) -> int:
        await vms.request(of(TASK), {"cpus": 4})
        await asyncio.gather(*vms.alarms)
        return vms.start_times.slow

    assert world.run(body) == 1


def test_a_ready_pool_entry_gives_its_slot_to_a_larger_request(world: World) -> None:
    """A large VM cannot take the standard pool entry; with every slot held, the entry gives its slot back at once."""
    world.settings = dataclasses.replace(world.settings, slots=2, pool_size=1)
    working(world, TASK, TASK_B)

    async def body(vms: WorkVms) -> list[Any]:
        await vms.request(of(TASK), {"cpus": 4})
        assert await vms.pool_pass() == 1
        world.sleeps.clear()
        created = await vms.request(of(TASK_B), {"cpus": 8})
        return [created["cpus"], await records.pool(vms.deps.db), list(world.sleeps)]

    cpus, pool, sleeps = world.run(body)
    assert (cpus, pool, sleeps) == (8, [], [])


def test_a_stopped_vm_whose_own_slot_an_idle_vm_holds_starts_at_once(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stopped VM starts again only in its own slot: an idle VM there gives way (`idle`, disk kept). A wait above
    the bound raises the alarm for a resumed VM as well."""
    world.settings = dataclasses.replace(world.settings, slots=1)
    working(world, TASK, TASK_B)
    monkeypatch.setattr(manager, "SLOW_QUEUE_SECONDS", -1.0)

    async def body(vms: WorkVms) -> list[Any]:
        first = await vms.request(of(TASK), {"cpus": 4})
        await vms.stop(await vm_of(vms, TASK), reason="idle")
        await vms.request(of(TASK_B), {"cpus": 4})
        world.now += timedelta(seconds=world.settings.idle_seconds)
        world.sleeps.clear()
        again = await vms.request(of(TASK), {"cpus": 4})
        await asyncio.gather(*vms.alarms)
        return [again["workvm_id"] == first["workvm_id"], (await vm_of(vms, TASK_B)).state, list(world.sleeps)]

    assert world.run(body) == [True, "stopped", []]
    assert any(line.startswith("runner.alert workvm_start_wait") for line in world.logs)


def test_a_stopped_vm_whose_own_slot_a_busy_vm_holds_waits_for_it(world: World) -> None:
    """Its own slot holds a VM used just now; an idle VM in another slot is no help (its disk is in its own slot's
    Lima home) and keeps running."""
    world.settings = dataclasses.replace(world.settings, slots=2, queue_seconds=4)
    working(world, TASK, TASK_C)

    async def body(vms: WorkVms) -> list[Any]:
        await vms.request(of(TASK), {"cpus": 4})
        await vms.stop(await vm_of(vms, TASK), reason="idle")
        await vms.request(of(TASK_B), {"cpus": 4})  # slot 1 (no stopped VM there); no working session: idle
        await vms.request(of(TASK_C), {"cpus": 4})  # slot 0, beside the stopped VM's disk; in use
        with pytest.raises(OperationFailed) as late:
            await vms.request(of(TASK), {"cpus": 4})
        return [late.value.code, (await vm_of(vms, TASK_B)).slot, (await vm_of(vms, TASK_B)).state]

    assert world.run(body) == ["timeout", 1, "running"]


# -- a busy CPU paces the starts instead of holding all of them back -------------------------------------------------


def test_a_busy_cpu_lets_one_start_boot_at_a_time(world: World) -> None:
    """The 1-minute load is over its bound (after the restart it stayed there for minutes): a work VM still starts
    while no other start boots - the starts go one after the other at the host's pace; a second one waits (`cpu`) until
    the first has booted. Red before: every start waited until the load average had fallen."""
    world.settings = dataclasses.replace(world.settings, slots=4)
    opened = asyncio.Event()
    cloning: list[int] = []

    async def body(vms: WorkVms) -> list[Any]:
        async def busy() -> float:
            return 0.99

        vms.deps.admission.cpu_load = busy
        vms.deps.admission.cpu_load_max = 0.9

        async def base_for(slot: int, image: str) -> str:
            cloning.append(slot)
            await opened.wait()
            return image

        async def poll(_seconds: float) -> None:
            await asyncio.sleep(0.01)

        vms.deps.base_for = base_for
        vms.deps.sleep = poll
        first = asyncio.ensure_future(vms.request(of(TASK), {"cpus": 4}))
        for _ in range(300):
            if cloning:
                break
            await asyncio.sleep(0.01)
        second = asyncio.ensure_future(vms.request(of(TASK_B), {"cpus": 4}))
        for _ in range(300):
            if len(vms.queue) == 2 and vms.queue[1].reason is not None:
                break
            await asyncio.sleep(0.01)
        held = [len(cloning), vms.queue[1].reason]
        opened.set()
        done = await asyncio.gather(first, second)
        return [*held, [found["state"] for found in done]]

    assert world.run(body) == [1, CPU, ["running", "running"]]


def test_the_cpu_stays_a_hard_bound_for_a_vm_that_can_go_elsewhere() -> None:
    """A workgroup VM (the hub places a refused session on another device), a CI VM, a look and the pool refill
    (`booting` None) are refused while the CPU is busy; a work VM a request waits for only while another start boots."""

    async def busy() -> float:
        return 2.0

    async def main() -> list[Any]:
        admission = Admission(cpu_load=busy, cpu_load_max=1.0)
        device = Device(free_mib=1_000_000)
        return [
            (await admission.judge(Demand(SESSION, 8400), device)).reason,
            (await admission.judge(Demand(WORK, 8400, booting=1), device)).reason,
            (await admission.judge(Demand(WORK, 8400, booting=0), device)).admitted,
        ]

    assert asyncio.run(main()) == [CPU, CPU, True]


def test_the_queued_ram_counts_the_waiting_work_vms_but_not_the_holds() -> None:
    async def main() -> list[tuple[int, int]]:
        admission = Admission()
        found = [(admission.queued(), admission.queued_mib())]
        async with admission.waits(WORK, 8400), admission.waits("ci", 16600):
            await admission.refused(SESSION, 8192)
            found.append((admission.queued(), admission.queued_mib()))
        found.append((admission.queued(), admission.queued_mib()))
        return found

    assert asyncio.run(main()) == [(0, 0), (2, 25000), (0, 0)]


# -- the slot accounts follow what the admission admits ---------------------------------------------------------------


def test_the_slot_accounts_follow_the_ram_with_the_overcommit() -> None:
    """An account per work VM of one core the admission could admit, the size every work VM has (ADR-2054): a device of
    32 GiB has 25, where the count in VMs of four cores gave 6 and held work VMs back its RAM and CPU had room for."""
    assert accounts.slot_count(32768, None) == 25
    assert accounts.slot_count(262144, None) == 228
    assert accounts.slot_count(524288, None) == accounts.MAX_SLOTS
    assert accounts.slot_count(4 * 1024 * 1024, None) == accounts.MAX_SLOTS == 250
