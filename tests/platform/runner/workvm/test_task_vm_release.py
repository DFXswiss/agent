"""The task VM and the release of other sessions' VMs (bug of 2026-12-04): a work VM of scope `task` vanished several
times in the middle of a job of the main session, each time a review subagent of the same task gave its VM back with
`workvm.release`. The subagent's release without `scope` (default `task`) resolved the task VM and deleted it, its
running jobs `lost`. Now a subagent's release reaches only its own session VM, the task VM stays while another
session of the task has a job running in it, and a job that ends with its VM names why. Also: every pass that stops
or deletes VMs, except the boundary guard, is held while the volume of the slot homes is not in place."""

from __future__ import annotations

import asyncio
import dataclasses
import math
import threading
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_runner.github import snapshot
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.workvm import manager as manager_module
from agent_runner.workvm import reconcile, records
from agent_runner.workvm.browser import Browsers
from agent_runner.workvm.jobs import ShellResult, WorkVmError
from agent_runner.workvm.manager import CallFailed, Ended, WorkVms

from .kit import CHILD, ORG, SESSION, START, TASK, TASK_B, WG, FakeLima, World, session

OTHER = "0193000a-0000-7000-8000-0000000000a7"
"""A second main session of the task (a restarted session whose predecessor still runs a job)."""
OPERATION = "0193000a-0000-7000-8000-0000000000f1"
"""The operation that opens a platform browser."""


@pytest.fixture
def world(migrated_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    created = World(dsn=migrated_dsn, tmp=tmp_path)

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


def states(world: World) -> dict[str, str]:
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        return {str(scope): str(state) for scope, state in conn.execute("SELECT scope, state FROM runner.workvm")}


def live_session(world: World, session_id: str, state: str = "working") -> None:
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO runner.session (id, task_id, org_id, wg_id, state, depth, created_at)"
            " VALUES (%s, %s, %s, %s, %s, 0, %s) ON CONFLICT (id) DO UPDATE SET state = excluded.state",
            (session_id, TASK, ORG, WG, state, START),
        )


async def job(vms: WorkVms, local: Any, command: str = "make check") -> str:
    """A job that keeps running (the fake helper ends only scripted commands)."""
    started = await vms.call(
        None, local, "workvm_exec", {"cpus": 4, "command": command, "sync": "none", "wait_seconds": 0}
    )
    assert started["state"] == "running"
    return str(started["job_id"])


def test_a_subagent_release_keeps_the_task_vm_and_the_running_job_of_the_main_session(world: World) -> None:
    """The report: the main session's A38 run in the task VM, a review subagent releases its own VM (no `scope`)."""
    child = session(CHILD, parent_id=SESSION)

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        task_vm = await vms.request(session(), {"cpus": 4})
        own = await vms.request(child, {"cpus": 4})
        running = await job(vms, session())
        released = await vms.release(child, {})
        output = await vms.call(None, session(), "workvm_output", {"job_id": running, "wait_seconds": 0})
        return task_vm, own, released, output

    task_vm, own, released, output = world.run(body)
    assert (task_vm["scope"], own["scope"]) == ("task", "session")
    assert released == {"released": True, "workvm_id": own["workvm_id"]}  # its own VM, not the task VM
    assert states(world) == {"task": "running", "session": "deleted"}
    assert output["state"] == "running"  # the main session's job goes on
    assert not any("job_lost" in line for line in world.logs)


def test_a_subagent_without_a_vm_of_its_own_releases_nothing(world: World) -> None:
    child = session(CHILD, parent_id=SESSION)

    async def body(vms: WorkVms) -> tuple[Any, Any]:
        await vms.request(session(), {"cpus": 4})
        return await vms.release(child, {}), await vms.release(child, {"scope": "task"})

    assert world.run(body) == ({"released": False}, {"released": False})
    assert states(world) == {"task": "running"}


def test_the_task_vm_stays_while_another_session_has_a_job_running_in_it(world: World) -> None:
    live_session(world, OTHER)
    other = session(OTHER)

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        task_vm = await vms.request(session(), {"cpus": 4})
        running = await job(vms, other)
        refused = await vms.release(session(), {})
        world.helper.jobs[running].state = "exited"  # the other session's job ended by itself
        world.helper.jobs[running].exit_code = 0
        released = await vms.release(session(), {})
        return task_vm, refused, released

    task_vm, refused, released = world.run(body)
    assert refused == {"released": False, "workvm_id": task_vm["workvm_id"], "in_use": True}
    assert released == {"released": True, "workvm_id": task_vm["workvm_id"]}
    assert (
        f"runner.workvm release_refused workvm_id={task_vm['workvm_id']} session_id={SESSION} cause=in_use holders=1"
        in world.logs
    )
    assert f"runner.workvm release workvm_id={task_vm['workvm_id']} scope=task session_id={SESSION}" in world.logs


def test_a_call_in_progress_holds_the_task_vm(world: World) -> None:
    """The holders are looked at under the VM's lock (`_delete`, `keep`): a tool call that began in the VM before the
    release took the lock keeps it."""

    async def body(vms: WorkVms) -> tuple[Any, Any]:
        task_vm = await vms.request(session(), {"cpus": 4})
        vms.calls[task_vm["workvm_id"]] += 1  # a call of another session is in progress
        refused = await vms.release(session(), {})
        vms.calls[task_vm["workvm_id"]] -= 1
        return task_vm, refused

    task_vm, refused = world.run(body)
    assert refused == {"released": False, "workvm_id": task_vm["workvm_id"], "in_use": True}
    assert states(world) == {"task": "running"}


def test_a_call_that_begins_during_the_check_holds_the_task_vm(world: World) -> None:
    """A tool call does not take the VM's lock: one that begins while the holders are read (here: while the job list
    is read) is caught by the second look at the calls after the VM is marked, which puts the VM back."""

    async def body(vms: WorkVms) -> tuple[Any, Any]:
        task_vm = await vms.request(session(), {"cpus": 4})
        original = vms._jobs

        async def jobs(vm: Any) -> list[dict[str, Any]]:
            vms.calls[vm.id] += 1  # another session's call begins now
            return await original(vm)

        vms._jobs = jobs  # type: ignore[method-assign]
        refused = await vms.release(session(), {})
        return task_vm, refused

    task_vm, refused = world.run(body)
    assert refused == {"released": False, "workvm_id": task_vm["workvm_id"], "in_use": True}
    assert states(world) == {"task": "running"}
    assert not any("job_lost" in line for line in world.logs)


class Gate:
    """Holds the clone of a cold start (`Deps.base_for`) until it is opened."""

    def __init__(self) -> None:
        self.event = asyncio.Event()
        self.waiting = 0

    async def base_for(self, slot: int, image: str) -> str:
        self.waiting += 1
        await self.event.wait()
        return image


def test_an_implicit_start_another_main_session_waits_for_holds_the_task_vm(world: World) -> None:
    """Review 2 of #604: a call of another live main session waits in `_implicit` for the start of the task VM (row
    `starting`). It is counted in `calls` only once the start is done, and the start does not take the VM's lock, so
    nothing held the VM and the release deleted the row under the waiting call. Now the start in flight holds it: the
    answer is `in_use`, and the waiting call gets the VM and runs its command."""
    live_session(world, OTHER)
    gate = Gate()

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        vms.deps.base_for = gate.base_for
        waiting = asyncio.ensure_future(
            vms.call(
                None, session(OTHER), "workvm_exec", {"cpus": 4, "command": "true", "sync": "none", "wait_seconds": 30}
            )
        )
        while gate.waiting == 0:  # the row is inserted, the start waits at the clone
            await asyncio.sleep(0.01)
        (row,) = await records.live(vms.deps.db)
        calls = dict(vms.calls)
        refused = await vms.release(session(), {})
        kept = states(world)
        gate.event.set()
        return row, calls, refused, kept, await waiting

    row, calls, refused, kept, ran = world.run(body)
    assert (row.state, calls) == ("starting", {})  # what the probe saw: no call counted
    assert refused == {"released": False, "workvm_id": row.id, "in_use": True}
    assert kept == {"task": "starting"}
    assert ran["state"] == "running"  # the fake helper ends only scripted commands
    assert states(world) == {"task": "running"}
    assert f"runner.workvm release_refused workvm_id={row.id} session_id={SESSION} cause=in_use holders=1" in (
        world.logs
    )


def test_an_explicit_request_of_another_main_session_in_flight_holds_the_task_vm(world: World) -> None:
    """Review 2 of #604 (the probe): the start of an explicit `workvm.request` (row `starting`) is no implicit start,
    takes no VM lock and counts no call, so a release deleted the row under it and the request then answered `running`
    on that row. Now every start of the VM in flight holds it: the answer is `in_use`, and the request gets the VM."""
    live_session(world, OTHER)
    gate = Gate()

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        vms.deps.base_for = gate.base_for
        requested = asyncio.ensure_future(vms.request(session(OTHER), {"cpus": 4}))
        while gate.waiting == 0:  # the row is inserted, the start waits at the clone
            await asyncio.sleep(0.01)
        (row,) = await records.live(vms.deps.db)
        idle = (dict(vms.calls), dict(vms.starting))
        refused = await vms.release(session(), {})
        kept = states(world)
        gate.event.set()
        return row, idle, refused, kept, await requested

    row, idle, refused, kept, answered = world.run(body)
    assert (row.state, idle) == ("starting", ({}, {}))  # no call counted, no implicit start
    assert refused == {"released": False, "workvm_id": row.id, "in_use": True}
    assert kept == {"task": "starting"}
    assert (answered["workvm_id"], answered["state"]) == (row.id, "running")
    assert states(world) == {"task": "running"}


def test_a_call_whose_implicit_start_just_ended_holds_the_task_vm_until_it_counts_itself(world: World) -> None:
    """Review 1 of #604 at e3614d1 (the probe): the marker of the implicit start goes as soon as the start ends
    (`_start_done`); the waiting call then read its VM again (`_vm_of`) before it counted itself in `calls`. A release
    of another main session in that gap found nothing that held the VM and deleted it, and the call answered
    `not_found`. Now the call keeps the start in flight until it counted itself: the release is answered `in_use`, and
    the call runs its command."""
    live_session(world, OTHER)
    seen: list[Any] = []

    releasing = session()

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        vm_of = vms._vm_of

        async def reads(session: Any) -> Any:
            live = await records.live(vms.deps.db)
            if live and not vms.starting and not seen:  # the start ended, the call reads its VM again
                seen.append((live[0], dict(vms.calls)))
                seen.append(await vms.release(releasing, {}))
            return await vm_of(session)

        vms._vm_of = reads  # type: ignore[method-assign]
        ran = await vms.call(
            None, session(OTHER), "workvm_exec", {"cpus": 4, "command": "true", "sync": "none", "wait_seconds": 30}
        )
        return ran, dict(vms.resuming)

    ran, resuming = world.run(body)
    (row, calls), refused = seen
    assert (row.state, calls) == ("running", {})  # what the probe saw: the start ended, no call counted
    assert refused == {"released": False, "workvm_id": row.id, "in_use": True}
    assert ran["state"] == "running"
    assert resuming == {}  # the marker goes once the call has the VM
    assert states(world) == {"task": "running"}


def test_an_explicit_request_that_left_the_queue_holds_the_task_vm_until_it_answered(world: World) -> None:
    """Review 1 of #604 at e3614d1 (the probe): the request leaves the capacity queue once its VM runs (`_leave`), then
    waits for the queue's mirror in the database before it answers. A release of another main session in that wait
    found no start in flight and deleted the row, and the request answered `running` on the deleted row. Now the
    request is a start in flight of its scope until it answered."""
    live_session(world, OTHER)
    seen: list[Any] = []

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        leave = vms._leave

        async def leaves(waiter: Any) -> None:
            await leave(waiter)
            seen.append((list(vms.queue), dict(vms.starting), dict(vms.resuming)))
            seen.append(await vms.release(session(), {}))

        vms._leave = leaves  # type: ignore[method-assign]
        answered = await vms.request(session(OTHER), {"cpus": 4})
        return answered, dict(vms.requesting)

    answered, requesting = world.run(body)
    idle, refused = seen
    assert idle == ([], {}, {})  # out of the queue, no implicit start, no resume: only the request holds it
    assert refused == {"released": False, "workvm_id": answered["workvm_id"], "in_use": True}
    assert answered["state"] == "running"
    assert requesting == {}  # the marker goes with the answer
    assert states(world) == {"task": "running"}


def test_an_explicit_request_handed_a_pool_vm_holds_the_task_vm_until_it_answered(world: World) -> None:
    """Review 1 of #604 at e3614d1: with the queue empty a request takes a ready pool entry without a waiter in the
    queue; while the entry's health is checked nothing held the row, so a release of another main session deleted it.
    Now the request holds the scope's VM until it answered."""
    world.settings = dataclasses.replace(world.settings, pool_size=1)
    live_session(world, OTHER)
    seen: list[Any] = []

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        await vms.pool_pass()
        from_pool = vms._from_pool

        async def hands_over(*args: Any, **kwargs: Any) -> Any:
            vm = await from_pool(*args, **kwargs)
            assert vm is not None  # the ready entry of the pool
            seen.append((vm.state, list(vms.queue), dict(vms.starting)))
            seen.append(await vms.release(session(), {}))
            return vm

        vms._from_pool = hands_over  # type: ignore[method-assign]
        answered = await vms.request(session(OTHER), {"cpus": 4})
        return answered, dict(vms.requesting)

    answered, requesting = world.run(body)
    idle, refused = seen
    assert idle == ("running", [], {})  # handed over without a waiter or an implicit start
    assert refused == {"released": False, "workvm_id": answered["workvm_id"], "in_use": True}
    assert answered["state"] == "running"
    assert requesting == {}
    assert states(world) == {"task": "running"}


async def stopped_task_vm(vms: WorkVms) -> str:
    """The task VM of the main session, stopped (`idle`) with its disk."""
    task_vm = await vms.request(session(), {"cpus": 4})
    vm = await records.get(vms.deps.db, task_vm["workvm_id"])
    assert vm is not None
    assert await vms.stop(vm, reason="idle")
    return str(task_vm["workvm_id"])


@pytest.mark.parametrize("by", ["request", "call"])
def test_a_resume_of_another_main_session_holds_the_task_vm_until_its_caller_has_it(world: World, by: str) -> None:
    """Review 2 of #604: the resume of a stopped task VM by another live main session left the queue once the VM ran,
    and its caller counted itself (a call) or answered (a request) only after a wait - a release in between deleted the
    VM under it. The resume is a start in flight until its caller has the VM: the release here comes right after the
    resume left the queue (a call) or ended (a request, before it counts as a use), and is answered `in_use`."""
    live_session(world, OTHER)
    seen: list[Any] = []

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        vm_id = await stopped_task_vm(vms)

        async def release_now() -> None:
            if vms.resuming[vm_id] and not seen:
                seen.append((list(vms.queue), dict(vms.calls)))
                seen.append(await vms.release(session(), {}))

        if by == "request":
            resume = vms._resume

            async def resumes(vm: Any, session_id: str | None = None, *, wait: bool = True) -> Any:
                resumed = await resume(vm, session_id, wait=wait)
                await release_now()
                return resumed

            vms._resume = resumes  # type: ignore[method-assign]
            answered = await vms.request(session(OTHER), {"cpus": 4})
        else:
            leave = vms._leave

            async def leaves(waiter: Any) -> None:
                await leave(waiter)
                await release_now()

            vms._leave = leaves  # type: ignore[method-assign]
            answered = await vms.call(
                None, session(OTHER), "workvm_exec", {"cpus": 4, "command": "true", "sync": "none", "wait_seconds": 30}
            )
        return vm_id, answered, dict(vms.resuming)

    vm_id, answered, resuming = world.run(body)
    (queued, calls), refused = seen
    assert (queued, calls) == ([], {})  # out of the queue, no call counted: only the resume holds it
    assert refused == {"released": False, "workvm_id": vm_id, "in_use": True}
    assert answered["state"] == "running"
    assert resuming == {}  # the marker goes with the resume
    assert states(world) == {"task": "running"}


def test_a_subagent_release_cancels_its_own_implicit_start_in_flight(world: World) -> None:
    """Review 2 of #604: a subagent works only in its own session VM, so its release cancels its own start still in
    flight too (as a main session's release of its own scope does): the start is torn down, the answer names it, and
    no row of it is left; the call waiting for it gets the cancellation."""
    child = session(CHILD, parent_id=SESSION)
    gate = Gate()

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        vms.deps.base_for = gate.base_for
        waiting = asyncio.ensure_future(
            vms.call(None, child, "workvm_exec", {"cpus": 4, "command": "true", "sync": "none", "wait_seconds": 30})
        )
        while gate.waiting == 0:  # the row is inserted, the start waits at the clone
            await asyncio.sleep(0.01)
        (row,) = await records.live(vms.deps.db)
        released = await vms.release(child, {})
        gate.event.set()
        outcome: Any = (await asyncio.gather(waiting, return_exceptions=True))[0]
        return row, released, outcome, dict(vms.starting), await records.live(vms.deps.db)

    row, released, outcome, starting, live = world.run(body)
    assert (row.scope, row.state) == ("session", "starting")
    assert released == {"released": True, "workvm_id": row.id}
    assert isinstance(outcome, CallFailed)
    assert outcome.error == "unavailable"
    assert (starting, live) == ({}, [])
    assert states(world) == {"session": "deleted"}


def test_a_job_from_before_a_restart_holds_the_task_vm_while_another_session_lives(world: World) -> None:
    """After a restart of the runner its runs are gone from memory, the jobs in the VM run on: a job the daemon does
    not know holds the VM while another live session of the task may own it; without one it ends with the VM."""
    live_session(world, OTHER)

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        task_vm = await vms.request(session(), {"cpus": 4})
        await job(vms, session(OTHER))
        vms.runs.clear()  # the restart
        refused = await vms.release(session(), {})
        live_session(world, OTHER, state="stopped")
        released = await vms.release(session(), {})
        return task_vm, refused, released

    task_vm, refused, released = world.run(body)
    assert refused == {"released": False, "workvm_id": task_vm["workvm_id"], "in_use": True}
    assert released == {"released": True, "workvm_id": task_vm["workvm_id"]}


def test_a_live_subagent_does_not_hold_a_job_from_before_a_restart(world: World) -> None:
    """A subagent never works in the task VM: after a restart, a job the daemon does not know is held only for another
    live main session of the task."""
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO runner.session (id, task_id, org_id, wg_id, state, depth, parent_id, created_at)"
            " VALUES (%s, %s, %s, %s, 'working', 1, %s, %s)",
            (CHILD, TASK, ORG, WG, SESSION, START),
        )

    async def body(vms: WorkVms) -> Any:
        task_vm = await vms.request(session(), {"cpus": 4})
        await job(vms, session())
        vms.runs.clear()  # the restart
        return task_vm, await vms.release(session(), {})

    task_vm, released = world.run(body)
    assert released == {"released": True, "workvm_id": task_vm["workvm_id"]}


def test_a_stopped_task_vm_is_released_without_a_look_at_jobs(world: World) -> None:
    live_session(world, OTHER)

    async def body(vms: WorkVms) -> Any:
        task_vm = await vms.request(session(), {"cpus": 4})
        vm = await records.get(vms.deps.db, task_vm["workvm_id"])
        assert vm is not None
        assert await vms.stop(vm, reason="idle")
        world.helper_fail["list"] = ShellResult(255, b"", False)  # never asked: a stopped VM runs no job
        return await vms.release(session(), {})

    assert world.run(body)["released"] is True
    assert states(world) == {"task": "deleted"}


def test_the_default_volume_check_counts_the_volume_in_place() -> None:
    """`Deps.volume_ok` without the service's `VolumeCheck` (a device in self mode, the tests of other areas)."""
    assert asyncio.run(manager_module._in_place()) is True
    assert manager_module._never_away() == float("-inf")  # and never found away


def test_the_idle_pressure_and_sweep_passes_change_nothing_while_the_volume_is_away(world: World) -> None:
    """Without the slot homes a job list fails and a deletion counts as done: a VM idle long enough would be stopped
    or deleted with its disk, and memory pressure would make idle VMs give way - none of it while the volume is away."""

    async def body(vms: WorkVms) -> tuple[list[str], int, int]:
        await vms.request(session(), {"cpus": 4})
        world.now = START + timedelta(days=2)  # idle and stopped long enough for both rules
        world.free_mib = -100_000  # memory pressure
        world.volume = False
        return await vms.idle_pass(), await vms.pressure_pass(), await vms.sweep()

    assert world.run(body) == ([], 0, 0)
    assert states(world) == {"task": "running"}


async def open_browser(vms: WorkVms) -> Browsers:
    """A platform browser session of the main session (its VM: scope `browser`)."""
    browsers = Browsers(workvms=vms)
    operation: Any = SimpleNamespace(id=OPERATION)
    await browsers.open(
        OperationContext(
            context=None,
            operation=operation,
            session=session(),
            params={"idle_seconds": 60},
            data={},
            attempt=1,
            env="env",
        )
    )
    return browsers


def test_the_pool_pass_changes_nothing_while_the_volume_is_away(world: World) -> None:
    """With the volume away no image is offered: every warm pool entry would look outdated and go, its deletion counted
    as done while its disk stays. The entries stay, no instance is deleted, and a set wish for a refill is cleared (the
    daemon round would loop without its wait); with the volume back the pool fills as before."""
    world.settings = dataclasses.replace(world.settings, pool_size=2)

    async def body(vms: WorkVms) -> tuple[int, list[str], int, list[str], bool, int, int]:
        started = await vms.pool_pass()
        pooled = [entry.lima_name for entry in await records.pool(vms.deps.db)]
        world.volume = False
        vms.pool_wanted.set()
        held = await vms.pool_pass()
        kept = [entry.lima_name for entry in await records.pool(vms.deps.db)]
        wanted = vms.pool_wanted.is_set()
        world.volume = True
        return started, pooled, held, kept, wanted, await vms.pool_pass(), len(await records.pool(vms.deps.db))

    started, pooled, held, kept, wanted, refilled, entries = world.run(body)
    assert (started, held, wanted) == (1, 0, False)
    assert kept == pooled
    assert len(pooled) == 1
    assert not any(operation == "delete" for operation, _slot in world.calls)
    assert set(pooled) <= set(world.instances)  # their disks are still there
    assert (refilled, entries) == (1, 2)  # with the volume back the pool fills again


def test_giving_way_keeps_the_pool_entries_while_the_volume_is_away(world: World) -> None:
    """`capacity.reclaim` (a workgroup VM needs room) makes the work VMs give way (`WorkVms.give_way`): with the volume
    away the deletion of a warm pool entry would count as done while its disk stays, so the entries stay; with the
    volume back they give their room as before."""
    world.settings = dataclasses.replace(world.settings, pool_size=1)

    async def body(vms: WorkVms) -> tuple[list[str], int, list[str], bool, int, int]:
        await vms.pool_pass()
        pooled = [entry.lima_name for entry in await records.pool(vms.deps.db)]
        world.volume = False
        held = await vms.give_way(100_000)
        kept = [entry.lima_name for entry in await records.pool(vms.deps.db)]
        deleted = any(operation == "delete" for operation, _slot in world.calls)
        world.volume = True
        return pooled, held, kept, deleted, await vms.give_way(100_000), len(await records.pool(vms.deps.db))

    pooled, held, kept, deleted, released, entries = world.run(body)
    assert len(pooled) == 1
    assert (held, kept, deleted) == (0, pooled, False)
    assert (released > 0, entries) == (True, 0)  # with the volume back the entry gives its room
    assert any(operation == "delete" for operation, _slot in world.calls)


def test_the_credit_passes_change_nothing_while_the_volume_is_away(world: World) -> None:
    """The reconcile step ends the work VMs (deleted, ADR-5782) and closes the browser sessions of an organization
    without credit on every desired state: without the slot homes a deletion counts as done while the disk stays. Both
    wait for the volume and act on the next desired state after it is back."""

    async def body(vms: WorkVms) -> tuple[list[str], list[str], dict[str, str], list[str], list[str]]:
        browsers = await open_browser(vms)
        await vms.request(session(), {"cpus": 4})
        world.exhausted.add(ORG)
        world.volume = False
        stopped, closed = await reconcile.credit_pass(vms), await browsers.credit_pass()
        kept = states(world)
        world.volume = True
        return stopped, closed, kept, await reconcile.credit_pass(vms), await browsers.credit_pass()

    stopped, closed, kept, stopped_after, closed_after = world.run(body)
    assert (stopped, closed) == ([], [])
    assert kept == {"browser": "running", "task": "running"}
    assert (len(stopped_after), len(closed_after)) == (1, 1)
    assert states(world) == {"browser": "deleted", "task": "deleted"}


def test_the_browser_idle_pass_and_its_sweep_change_nothing_while_the_volume_is_away(world: World) -> None:
    """The idle pass of the platform browser sessions deletes their VMs through `WorkVms.delete`: with the volume away
    the row would be marked deleted while the disk stays. An idle browser session and an orphan browser VM wait for
    the volume and go once it is back."""

    async def body(vms: WorkVms) -> tuple[list[str], list[str], dict[str, str], list[str]]:
        browsers = await open_browser(vms)
        world.now = START + timedelta(days=1)  # idle long enough
        world.volume = False
        idle = await browsers.idle_pass()
        with psycopg.connect(world.dsn, autocommit=True) as conn:  # its VM is an orphan now
            conn.execute(
                "UPDATE runner.browser_session SET state = 'closed', closed_at = %s, close_reason = 'browser_idle'",
                (world.now,),
            )
        orphan = await browsers.sweep()
        kept = states(world)
        world.volume = True
        return idle, orphan, kept, await browsers.sweep()

    idle, orphan, kept, swept = world.run(body)
    assert (idle, orphan) == ([], [])
    assert kept == {"browser": "running"}
    assert len(swept) == 1  # with the volume back the orphan goes
    assert states(world) == {"browser": "deleted"}


def test_the_start_reconciliation_waits_for_the_volume(world: World) -> None:
    """With the volume away Lima lists no instance: the leftovers of the old daemon would all be deleted as gone."""

    async def body(vms: WorkVms) -> tuple[bool, bool, list[str]]:
        await vms.request(session(), {"cpus": 4})
        left = await records.live(vms.deps.db)
        world.volume = False
        await vms.reconcile(left)
        await vms.reconcile(await vms.left_over())
        held = vms.reconciled
        kept = [vm.id for vm in await vms.left_over()]
        world.volume = True
        await vms.reconcile(await vms.left_over())
        return held, vms.reconciled, kept

    held, done, kept = world.run(body)
    assert (held, done) == (False, True)
    assert len(kept) == 1
    assert world.logs.count("runner.workvm reconcile_held cause=volume_not_in_place") == 1
    assert states(world) == {"task": "running"}  # taken up again, not deleted


def test_a_job_list_that_cannot_be_read_keeps_the_task_vm(world: World) -> None:
    live_session(world, OTHER)

    async def body(vms: WorkVms) -> Any:
        await vms.request(session(), {"cpus": 4})
        await job(vms, session(OTHER))
        world.helper_fail["list"] = ShellResult(255, b"", False)
        return await vms.release(session(), {"scope": "task"})

    assert world.run(body)["in_use"] is True
    assert states(world) == {"task": "running"}


def test_an_unreadable_job_list_after_a_restart_holds_the_task_vm_while_another_main_session_lives(
    world: World,
) -> None:
    """Review 2: after a restart the daemon knows no run, so an unreadable job list held nothing and a release deleted
    the VM under the jobs of another live main session. Now the unreadable list itself holds it then (as a job the
    daemon does not know); without another live main session the VM goes."""
    live_session(world, OTHER)

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        task_vm = await vms.request(session(), {"cpus": 4})
        await job(vms, session(OTHER))
        vms.runs.clear()  # the restart
        world.helper_fail["list"] = ShellResult(255, b"", False)
        refused = await vms.release(session(), {})
        live_session(world, OTHER, state="stopped")
        released = await vms.release(session(), {})
        return task_vm, refused, released

    task_vm, refused, released = world.run(body)
    assert refused == {"released": False, "workvm_id": task_vm["workvm_id"], "in_use": True}
    assert f"runner.workvm release_refused workvm_id={task_vm['workvm_id']} session_id={SESSION} cause=in_use" in (
        " ".join(world.logs)
    )
    assert released == {"released": True, "workvm_id": task_vm["workvm_id"]}


def stale(world: World) -> None:
    """The volume went after a look said "in place": the cached answer still says so, a fresh look does not, and Lima
    lists no instance without the slot homes."""
    world.cached_volume = True
    world.volume = False


def test_the_slot_pass_deletes_no_vm_on_a_stale_look_at_the_volume(world: World) -> None:
    """Review 2 of HOT-25: the holds read a look up to `VOLUME_TTL` old. A slot pass in that window found no instance
    and deleted every VM as `instance_missing` with its jobs; now the missing instance is judged after a fresh look."""
    live_session(world, SESSION)  # the VM is needed: only the missing instance could delete it

    async def body(vms: WorkVms) -> tuple[list[str], list[str]]:
        task_vm = await vms.request(session(), {"cpus": 4})
        await job(vms, session())
        kept = dict(world.instances)
        world.instances.clear()
        stale(world)
        held = await vms.slot_pass()
        world.instances.update(kept)
        world.volume, world.cached_volume = True, None
        return held, [task_vm["workvm_id"]]

    held, (vm_id,) = world.run(body)
    assert held == []
    assert states(world) == {"task": "running"}
    assert f"runner.workvm deletion_held step=slot_pass workvm_id={vm_id} cause=volume_not_in_place" in world.logs
    assert not any("slot_released" in line or "job_lost" in line for line in world.logs)


def test_the_start_reconciliation_deletes_no_leftover_on_a_stale_look_at_the_volume(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[bool, int, bool]:
        await vms.request(session(), {"cpus": 4})
        left = await records.live(vms.deps.db)
        kept = dict(world.instances)
        world.instances.clear()
        stale(world)
        await vms.reconcile(left)
        held = vms.reconciled
        remaining = len(await vms.left_over())
        world.instances.update(kept)
        world.volume, world.cached_volume = True, None
        await vms.reconcile(await vms.left_over())
        return held, remaining, vms.reconciled

    assert world.run(body) == (False, 1, True)  # the leftover stays for the next round, then is taken up
    assert states(world) == {"task": "running"}
    assert any(line.startswith("runner.workvm deletion_held step=reconcile workvm_id=") for line in world.logs)


def test_the_sweep_deletes_nothing_on_a_stale_look_at_the_volume(world: World) -> None:
    """A row left `deleting` would be marked deleted while its disk stays, and an instance without a row would be
    taken for an orphan: both wait for a fresh look that finds the volume, then go. A held row holds the rest of the
    pass, its orphans too."""
    orphan = "wp-t-wvm-00000000"

    async def body(vms: WorkVms) -> tuple[int, int, int]:
        task_vm = await vms.request(session(), {"cpus": 4})
        world.instances[orphan] = "Stopped"
        world.slot_of[orphan] = 0
        stale(world)
        alone = await vms.sweep()  # only the orphan
        with psycopg.connect(world.dsn, autocommit=True) as conn:
            conn.execute("UPDATE runner.workvm SET state = 'deleting' WHERE id = %s", (task_vm["workvm_id"],))
        held = await vms.sweep()
        world.volume, world.cached_volume = True, None
        return alone, held, await vms.sweep()

    alone, held, swept = world.run(body)
    assert (alone, held) == (0, 0)
    assert swept == 2  # the row and the orphan, once the volume is seen in place
    assert world.logs.count("runner.workvm deletion_held step=sweep orphans=1 cause=volume_not_in_place") == 1
    assert any(line.startswith("runner.workvm deletion_held step=sweep workvm_id=") for line in world.logs)
    assert orphan not in world.instances


def test_the_idle_pass_ends_no_vm_whose_job_list_fails_on_a_stale_look_at_the_volume(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[list[str], list[str]]:
        await vms.request(session(), {"cpus": 4})
        world.now = START + timedelta(hours=1)  # idle long enough
        world.helper_fail["list"] = ShellResult(255, b"", False)
        stale(world)
        held = await vms.idle_pass()
        world.volume, world.cached_volume = True, None
        return held, await vms.idle_pass()

    held, stopped = world.run(body)
    assert (held, len(stopped)) == ([], 1)
    assert any(line.startswith("runner.workvm deletion_held step=idle_pass workvm_id=") for line in world.logs)
    assert states(world) == {"task": "deleted"}  # ADR-5782: an idle VM is deleted, never kept stopped


def test_the_daemon_round_looks_at_the_volume_afresh(world: World) -> None:
    """`volume_pass` never answers from the cache: the passes of the round read its look."""
    world.cached_volume = True
    world.volume = False

    async def body(vms: WorkVms) -> bool:
        return await vms.volume_pass()

    assert world.run(body) is False
    assert world.volume_looks == 1


def held_lines(world: World, step: str) -> list[str]:
    return [line for line in world.logs if line.startswith(f"runner.workvm deletion_held step={step} ")]


def test_the_slot_pass_deletes_nothing_when_its_look_mounts_the_volume_back(world: World) -> None:
    """Review 1 of HOT-25: with the volume unmounted the listing came back empty, the fresh look mounted the volume back
    and answered "in place", and every VM was deleted as `instance_missing` while its instance was back. Now a look
    that found the volume away since the listing began holds the pass for the round - one look for all its VMs - and
    the next round settles as usual."""
    child = session(CHILD, parent_id=SESSION)
    live_session(world, SESSION)
    live_session(world, CHILD)

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        await vms.request(session(), {"cpus": 4})
        await vms.request(child, {"cpus": 4})
        world.unmount()
        held = await vms.slot_pass()
        looks, kept = world.volume_looks, states(world)
        again = await vms.slot_pass()
        world.instances.clear()  # now really gone
        return held, looks, kept, again, await vms.slot_pass()

    held, looks, kept, again, gone = world.run(body)
    assert (held, looks, kept, again) == ([], 1, {"task": "running", "session": "running"}, [])
    assert len(gone) == 2
    assert states(world) == {"task": "deleted", "session": "deleted"}
    lines = held_lines(world, "slot_pass")
    assert len(lines) == 2
    assert all(line.endswith(" cause=volume_was_away") for line in lines)
    # the round after the hold needs no look (nothing is missing); the last round looks before and after its second
    # listings
    assert world.volume_looks == 3


def test_the_start_reconciliation_deletes_nothing_when_its_look_mounts_the_volume_back(world: World) -> None:
    child = session(CHILD, parent_id=SESSION)

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        await vms.request(session(), {"cpus": 4})
        await vms.request(child, {"cpus": 4})
        left = await records.live(vms.deps.db)
        world.unmount()
        await vms.reconcile(left)
        held = (vms.reconciled, len(await vms.left_over()), world.volume_looks, states(world))
        await vms.reconcile(await vms.left_over())
        return held, vms.reconciled

    held, done = world.run(body)
    assert held == (False, 2, 1, {"task": "running", "session": "running"})  # one look for both leftovers
    assert done is True
    assert states(world) == {"task": "running", "session": "running"}  # taken up again, not deleted
    assert len(held_lines(world, "reconcile")) == 2
    assert not any("reason=restart" in line for line in world.logs)


def test_the_idle_pass_ends_nothing_when_its_look_mounts_the_volume_back(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[list[str], dict[str, str], list[str]]:
        await vms.request(session(), {"cpus": 4})
        world.now = START + timedelta(hours=1)  # idle long enough
        world.unmount()
        held = await vms.idle_pass()
        return held, states(world), await vms.idle_pass()

    held, kept, stopped = world.run(body)
    assert (held, kept, len(stopped)) == ([], {"task": "running"}, 1)
    (line,) = held_lines(world, "idle_pass")
    assert line.endswith(" cause=volume_was_away")
    assert states(world) == {"task": "deleted"}


def test_the_sweep_looks_once_outside_the_locks_and_deletes_nothing_when_its_look_mounts_the_volume_back(
    world: World,
) -> None:
    child = session(CHILD, parent_id=SESSION)

    async def body(vms: WorkVms) -> tuple[int, int, int]:
        await vms.request(session(), {"cpus": 4})
        await vms.request(child, {"cpus": 4})
        with psycopg.connect(world.dsn, autocommit=True) as conn:
            conn.execute("UPDATE runner.workvm SET state = 'deleting'")
        world.unmount()
        held = await vms.sweep()
        return held, world.volume_looks, await vms.sweep()

    assert world.run(body) == (0, 1, 2)
    (line,) = held_lines(world, "sweep")  # the first row holds the rest of the pass
    assert line.endswith(" cause=volume_was_away")
    assert states(world) == {"task": "deleted", "session": "deleted"}


def test_a_row_of_the_sweep_is_held_when_a_look_found_the_volume_away_after_the_pass_looked(world: World) -> None:
    """Under the row's lock no look is taken (the pass looked before it); a look meanwhile - a start waiting for the
    volume - that found the volume away still holds the row."""

    async def body(vms: WorkVms) -> tuple[list[str], int]:
        task_vm = await vms.request(session(), {"cpus": 4})
        await records.update(vms.deps.db, task_vm["workvm_id"], state="deleting")
        vm = await records.get(vms.deps.db, task_vm["workvm_id"])
        assert vm is not None
        evidence = manager_module.Evidence(looked=True, in_place=True)  # the pass's look found the volume in place
        world.away_at = time.monotonic()  # then a start's look found it away and mounted it back
        swept: list[str] = []
        await vms._sweep_one(vm, swept, evidence)
        return swept, world.volume_looks

    assert world.run(body) == ([], 0)
    assert states(world) == {"task": "deleting"}
    (line,) = held_lines(world, "sweep")
    assert line.endswith(" cause=volume_was_away")


def test_a_look_that_raises_holds_every_deletion_of_the_slot_pass(world: World) -> None:
    """Review 1 of #604: the first VM's look raised, `_step` caught it, and the next VM of the same pass found the
    evidence marked looked and in place and was deleted on an empty listing without any look. Now the evidence counts
    as not in place until a look returned, and a look that raised holds the whole pass; the next round is normal."""
    child = session(CHILD, parent_id=SESSION)
    live_session(world, SESSION)
    live_session(world, CHILD)

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        await vms.request(session(), {"cpus": 4})
        await vms.request(child, {"cpus": 4})
        world.unmount(remounts=False)
        world.look_error = OSError("diskutil hangs")
        held = await vms.slot_pass()
        looks, kept = world.volume_looks, states(world)
        world.look_error = None
        world.mount()
        again = await vms.slot_pass()
        world.instances.clear()  # now really gone
        return held, looks, kept, again, await vms.slot_pass()

    held, looks, kept, again, gone = world.run(body)
    assert (held, looks, kept, again) == ([], 1, {"task": "running", "session": "running"}, [])
    assert len(gone) == 2
    assert states(world) == {"task": "deleted", "session": "deleted"}
    (line,) = held_lines(world, "slot_pass")  # logged once for the pass, not per VM
    assert line.endswith(" cause=look_failed error=OSError")


def test_a_look_that_raises_holds_every_leftover_of_the_start_reconciliation(world: World) -> None:
    child = session(CHILD, parent_id=SESSION)

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        await vms.request(session(), {"cpus": 4})
        await vms.request(child, {"cpus": 4})
        left = await records.live(vms.deps.db)
        world.unmount(remounts=False)
        world.look_error = RuntimeError("look failed")
        await vms.reconcile(left)
        held = (vms.reconciled, len(await vms.left_over()), world.volume_looks, states(world))
        world.look_error = None
        world.mount()
        await vms.reconcile(await vms.left_over())
        return held, vms.reconciled

    held, done = world.run(body)
    assert held == (False, 2, 1, {"task": "running", "session": "running"})
    assert done is True
    assert states(world) == {"task": "running", "session": "running"}  # taken up again, not deleted
    (line,) = held_lines(world, "reconcile")
    assert line.endswith(" cause=look_failed error=RuntimeError")


def test_an_unmount_and_remount_by_something_else_holds_the_slot_pass(world: World) -> None:
    """Review 1 of #604 (twice): the away-since rule records only the runner's own looks. Something else unmounts the
    volume before the listing (Lima lists nothing) and mounts the same volume back before the pass's look ("in place",
    no away time, and the mount point looks as before). The slot listed again after the look names both instances, so
    nothing is deleted; the next round settles as usual."""
    child = session(CHILD, parent_id=SESSION)
    live_session(world, SESSION)
    live_session(world, CHILD)

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        await vms.request(session(), {"cpus": 4})
        await vms.request(child, {"cpus": 4})
        world.remounted_by_something_else()
        held = await vms.slot_pass()
        kept = states(world)
        again = await vms.slot_pass()
        world.instances.clear()  # now really gone
        return held, kept, again, await vms.slot_pass()

    held, kept, again, gone = world.run(body)
    assert (held, kept, again) == ([], {"task": "running", "session": "running"}, [])
    assert len(gone) == 2
    lines = held_lines(world, "slot_pass")
    assert len(lines) == 2
    assert all(line.endswith(" cause=instance_present") for line in lines)
    assert world.away_at == -math.inf  # no look of the runner found the volume away
    assert not any("job_lost" in line for line in world.logs)


def test_an_unmount_and_remount_by_something_else_holds_the_start_reconciliation(world: World) -> None:
    child = session(CHILD, parent_id=SESSION)

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        await vms.request(session(), {"cpus": 4})
        await vms.request(child, {"cpus": 4})
        left = await records.live(vms.deps.db)
        world.remounted_by_something_else()
        await vms.reconcile(left)
        held = (vms.reconciled, len(await vms.left_over()), states(world))
        await vms.reconcile(await vms.left_over())
        return held, vms.reconciled

    held, done = world.run(body)
    assert held == (False, 2, {"task": "running", "session": "running"})
    assert done is True
    assert states(world) == {"task": "running", "session": "running"}  # taken up again, not deleted
    lines = held_lines(world, "reconcile")
    assert len(lines) == 2
    assert all(line.endswith(" cause=instance_present") for line in lines)


def test_an_unmount_and_remount_by_something_else_stops_no_vm_with_a_running_job(world: World) -> None:
    """The idle pass asks the job list again after the look: the job that the list asked during the unmount missed
    keeps its VM."""

    async def body(vms: WorkVms) -> tuple[list[str], int]:
        await vms.request(session(), {"cpus": 4})
        await job(vms, session())
        world.now = START + timedelta(hours=1)  # idle long enough
        world.remounted_by_something_else(at_list=False)
        return await vms.idle_pass(), world.volume_looks

    assert world.run(body) == ([], 1)
    assert states(world) == {"task": "running"}
    assert held_lines(world, "idle_pass") == []
    assert world.away_at == -math.inf


@pytest.mark.parametrize("remounts", [False, True])
def test_an_unmount_again_before_the_second_listing_holds_the_slot_pass(world: World, remounts: bool) -> None:
    """Review 1 of #604 (third time): two VMs in slots 0 and 1, the volume unmounted and mounted back by something else
    around the first listing, and unmounted again just before the second listing after the look. Before, the second
    listing of slot 1 came only after the VM of slot 0 was deleted on an empty second listing, and both went
    (`instance_missing`, `job_lost`). Now both slots are listed again at once right after the look, and the look after
    them found the volume away (also when it mounted it back): every deletion on that evidence is held; the next round
    settles as usual."""
    child = session(CHILD, parent_id=SESSION)
    live_session(world, SESSION)
    live_session(world, CHILD)

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        await vms.request(session(), {"cpus": 4})
        await vms.request(child, {"cpus": 4})
        await job(vms, session())
        slots = {vm.slot for vm in await records.live(vms.deps.db)}
        world.remounted_by_something_else()
        world.unmounted_again(remounts=remounts)
        held = await vms.slot_pass()
        kept, looks = states(world), world.volume_looks
        world.mount()
        return slots, held, kept, looks, await vms.slot_pass()

    slots, held, kept, looks, again = world.run(body)
    assert slots == {0, 1}
    assert (held, kept, looks, again) == ([], {"task": "running", "session": "running"}, 2, [])
    lines = held_lines(world, "slot_pass")
    assert len(lines) == 2
    assert all(line.endswith(" cause=volume_was_away") for line in lines)  # the look after the second listings
    assert not any("slot_released" in line or "job_lost" in line for line in world.logs)


def test_the_second_listings_of_every_slot_come_before_the_first_deletion(world: World) -> None:
    """Both VMs are really gone: both slots are listed again, and the volume looked at again, before the first VM of
    the pass is deleted."""
    child = session(CHILD, parent_id=SESSION)
    live_session(world, SESSION)
    live_session(world, CHILD)

    async def body(vms: WorkVms) -> list[str]:
        await vms.request(session(), {"cpus": 4})
        await vms.request(child, {"cpus": 4})
        world.instances.clear()
        world.on_list = lambda world: world.logs.append("listed")
        world.on_look = lambda world: world.logs.append("looked")
        return await vms.slot_pass()

    assert len(world.run(body)) == 2
    first = next(index for index, line in enumerate(world.logs) if "slot_released" in line)
    assert world.logs[first - 6 : first] == ["listed", "listed", "looked", "listed", "listed", "looked"]
    assert states(world) == {"task": "deleted", "session": "deleted"}


def test_a_look_after_the_second_listings_that_raises_holds_the_slot_pass(world: World) -> None:
    live_session(world, SESSION)

    def arm(world: World) -> None:
        world.on_look = lambda world: setattr(world, "look_error", OSError("diskutil hangs"))

    async def body(vms: WorkVms) -> tuple[list[str], int]:
        await vms.request(session(), {"cpus": 4})
        world.instances.clear()
        world.on_look = arm  # the first look returns, the one after the second listing raises
        return await vms.slot_pass(), world.volume_looks

    assert world.run(body) == ([], 2)
    assert states(world) == {"task": "running"}
    (line,) = held_lines(world, "slot_pass")
    assert line.endswith(" cause=look_failed error=OSError")


def test_an_unmount_again_before_the_second_listing_holds_the_start_reconciliation(world: World) -> None:
    child = session(CHILD, parent_id=SESSION)

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        await vms.request(session(), {"cpus": 4})
        await vms.request(child, {"cpus": 4})
        left = await records.live(vms.deps.db)
        world.remounted_by_something_else()
        world.unmounted_again()
        await vms.reconcile(left)
        held = (vms.reconciled, len(await vms.left_over()), states(world))
        world.mount()
        await vms.reconcile(await vms.left_over())
        return held, vms.reconciled

    held, done = world.run(body)
    assert held == (False, 2, {"task": "running", "session": "running"})
    assert done is True
    assert states(world) == {"task": "running", "session": "running"}  # taken up again, not deleted
    lines = held_lines(world, "reconcile")
    assert len(lines) == 2
    assert all(line.endswith(" cause=volume_was_away") for line in lines)  # the look after the second listings


def test_no_deletion_of_an_older_leftover_comes_between_the_look_and_the_second_listings(world: World) -> None:
    """Review 1 of #604 (fourth time, the probe): an older run VM, which the start reconciliation never takes up, is
    judged before the task VM. Something else unmounts the volume around the first listing and mounts it back before
    the look; it unmounts the volume again during the deletion of the run VM and mounts it back before every later
    look. Before, the run VM's deletion took the look and the second listings came only at the task VM, on the empty
    listing of that unmount: both were deleted. Now the second listings and the look after them come right after the
    pass's look, before the run VM goes, and they name the task VM's instance: it is held and taken up next round."""
    order: list[str] = []

    def listed(world: World) -> None:
        order.append("listed")
        if "looked" not in order:  # unmounted by something else around the first listing
            world.unmount(remounts=False)

    def looked(world: World) -> None:
        order.append("looked")
        world.mount()  # mounted back by something else before the look: in place, no away time

    def deleted(world: World, name: str) -> None:
        order.append(f"lima_delete {name}")
        world.unmount(remounts=False)  # unmounted again during the deletion

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        run = await vms.obtain(session(), scope="run", cpus=4)
        world.now = START + timedelta(seconds=1)  # the task VM is the younger one
        await vms.request(session(), {"cpus": 4})
        left = await records.live(vms.deps.db)
        world.on_list, world.on_look, world.on_delete = listed, looked, deleted
        await vms.reconcile(left)
        held = (vms.reconciled, [vm.scope for vm in await vms.left_over()], states(world))
        world.on_list = world.on_look = world.on_delete = None
        world.mount()
        await vms.reconcile(await vms.left_over())
        return run, left, held, vms.reconciled

    run, left, held, done = world.run(body)
    assert [vm.scope for vm in left] == ["run", "task"]  # the run VM is judged first
    first = ["listed"] * len({vm.slot for vm in left})
    assert order[: 2 * len(first) + 3] == [*first, "looked", *first, "looked", f"lima_delete {run.lima_name}"]
    assert held == (False, ["task"], {"run": "deleted", "task": "running"})
    assert done is True
    assert states(world) == {"run": "deleted", "task": "running"}  # taken up again, not deleted
    (line,) = held_lines(world, "reconcile")
    assert line.endswith(" cause=instance_present")
    assert not any("cause=instance_missing" in line for line in world.logs)


def test_a_slot_not_listed_again_right_after_the_look_holds_the_deletion(world: World) -> None:
    """Fail closed: a missing instance whose slot was not listed again right after the pass's look (the look taken
    before the pass named the slot) is never taken for gone - a later listing could follow a deletion."""

    async def body(vms: WorkVms) -> tuple[bool, bool, list[str]]:
        task_vm = await vms.request(session(), {"cpus": 4})
        vm = await records.get(vms.deps.db, task_vm["workvm_id"])
        assert vm is not None
        listed: list[str] = []
        world.on_list = lambda _world: listed.append("list")
        world.instances.clear()
        evidence = manager_module.Evidence(looked=True, in_place=True)  # no second listing taken
        unlisted = await vms.instance_gone("slot_pass", vm, evidence)
        evidence.relisted = {vm.slot + 1: frozenset()}  # another slot only
        return unlisted, await vms.instance_gone("slot_pass", vm, evidence), listed

    assert world.run(body) == (False, False, [])
    lines = held_lines(world, "slot_pass")
    assert len(lines) == 2
    assert all(line.endswith(" cause=not_relisted") for line in lines)
    assert states(world) == {"task": "running"}


@pytest.mark.parametrize(("remounts", "cause"), [(False, "volume_not_in_place"), (True, "volume_was_away")])
def test_an_unmount_again_before_the_job_list_is_asked_again_stops_no_vm(
    world: World, remounts: bool, cause: str
) -> None:
    """The idle pass: the job list failed during an unmount by something else, the look found the volume mounted back,
    and something else unmounted it again before the list was asked again - that list fails too. Before, it read as
    "no running job" and the VM with its running job was stopped; now one more look after it holds the VM."""

    async def body(vms: WorkVms) -> tuple[list[str], dict[str, str], int, list[str]]:
        await vms.request(session(), {"cpus": 4})
        await job(vms, session())
        world.now = START + timedelta(hours=1)  # idle long enough
        world.remounted_by_something_else(at_list=False)
        world.unmounted_again(at_list=False, remounts=remounts)
        held = await vms.idle_pass()
        kept, looks = states(world), world.volume_looks
        world.mount()
        return held, kept, looks, await vms.idle_pass()

    held, kept, looks, again = world.run(body)
    assert (held, kept, looks, again) == ([], {"task": "running"}, 2, [])  # the job runs: not idle
    (line,) = held_lines(world, "idle_pass")
    assert line.endswith(f" cause={cause}")
    assert states(world) == {"task": "running"}


def test_without_slots_a_read_again_needs_no_look(world: World) -> None:
    world.settings = dataclasses.replace(world.settings, slots=0)
    world.volume = False

    async def body(vms: WorkVms) -> str | None:
        return await vms.volume_left_since(time.monotonic())

    assert world.run(body) is None
    assert world.volume_looks == 0


def test_a_listing_again_that_fails_holds_the_deletion(world: World) -> None:
    """Fail closed: when the slot cannot be listed again after the look - for any reason - the missing instance is not
    taken for gone."""
    live_session(world, SESSION)

    def broken(_world: World) -> None:
        raise RuntimeError("listing broke")

    def relist_breaks(world: World) -> None:
        world.on_list = broken

    async def body(vms: WorkVms) -> tuple[list[str], dict[str, str]]:
        await vms.request(session(), {"cpus": 4})
        world.instances.clear()
        world.on_look = relist_breaks
        held = await vms.slot_pass()
        return held, states(world)

    held, kept = world.run(body)
    assert (held, kept) == ([], {"task": "running"})
    (line,) = held_lines(world, "slot_pass")
    assert line.endswith(" cause=relist_failed")
    assert any(line.startswith("runner.workvm list_failed slot=") for line in world.logs)


def test_the_listing_again_is_taken_once_per_slot_and_evidence(world: World) -> None:
    """A second VM of the same slot on the same evidence reads the listing taken for the first one."""

    async def body(vms: WorkVms) -> tuple[bool, bool, list[str]]:
        task_vm = await vms.request(session(), {"cpus": 4})
        vm = await records.get(vms.deps.db, task_vm["workvm_id"])
        assert vm is not None
        listed: list[str] = []
        world.on_list = lambda _world: listed.append("list")
        evidence = manager_module.Evidence(looked=True, in_place=True)
        evidence.relisted = {vm.slot: frozenset({vm.lima_name})}  # the listing taken for an earlier VM of the slot
        present = await vms.instance_gone("slot_pass", vm, evidence)
        evidence.relisted = {vm.slot: frozenset()}
        return present, await vms.instance_gone("slot_pass", vm, evidence), listed

    assert world.run(body) == (False, True, [])
    (line,) = held_lines(world, "slot_pass")
    assert line.endswith(" cause=instance_present")


def test_without_slots_no_deletion_is_held_and_no_look_taken(world: World) -> None:
    world.settings = dataclasses.replace(world.settings, slots=0)
    world.volume = False

    async def body(vms: WorkVms) -> bool:
        return await vms.volume_gone("sweep", "workvm_id=x", manager_module.Evidence())

    assert world.run(body) is False
    assert world.volume_looks == 0


def test_a_job_of_a_session_that_ended_does_not_hold_the_task_vm_and_names_why_it_ended(world: World) -> None:
    live_session(world, OTHER, state="stopped")
    other = session(OTHER)

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        task_vm = await vms.request(session(), {"cpus": 4})
        running = await job(vms, other)
        released = await vms.release(session(), {})
        errors = []
        for tool in ("workvm_output", "workvm_kill"):
            with pytest.raises(CallFailed) as caught:
                await vms.call(None, other, tool, {"job_id": running})
            errors.append(caught.value)
        with pytest.raises(CallFailed) as foreign:  # a session of another task learns nothing of the job
            await vms.call(None, session(CHILD, task_id=TASK_B), "workvm_output", {"job_id": running})
        return task_vm, running, released, errors, foreign.value

    task_vm, running, released, errors, foreign = world.run(body)
    vm_id = task_vm["workvm_id"]
    assert released == {"released": True, "workvm_id": vm_id}
    assert {error.error for error in errors} == {"not_found"}
    assert (
        errors[0].message
        == errors[1].message
        == (
            f"The job {running} was still running when its work VM {vm_id} was deleted by the runner (reason: released,"
            f" released by session {SESSION}). It did not finish. Start it again; workvm_exec obtains a work VM."
        )
    )
    assert (foreign.error, foreign.message) == ("not_found", manager_module.NO_VM)
    assert f"runner.workvm job_lost job_id={running} workvm_id={vm_id} action=deleted reason=released by={SESSION}" in (
        world.logs
    )


def test_the_job_of_a_new_vm_answers_as_before_and_other_errors_pass(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[Any, ...]:
        await vms.request(session(), {"cpus": 4})
        lost = await job(vms, session())
        await vms.release(session(), {})
        fresh = await vms.request(session(), {"cpus": 4})
        del world.helper.jobs[lost]  # the new VM does not know the job of the old one
        with pytest.raises(CallFailed) as gone:  # the lost job in the new VM: why it ended
            await vms.call(None, session(), "workvm_output", {"job_id": lost})
        with pytest.raises(CallFailed) as unknown:  # a job nobody knows: as before
            await vms.call(None, session(), "workvm_output", {"job_id": "j-000000000000"})
        with psycopg.connect(world.dsn, autocommit=True) as conn:
            conn.execute("UPDATE runner.workvm SET state = 'deleting' WHERE id = %s", (fresh["workvm_id"],))
        with pytest.raises(CallFailed) as busy:  # the VM is being removed: not the lost job's answer
            await vms.call(None, session(), "workvm_output", {"job_id": lost})
        return gone.value, unknown.value, busy.value

    gone, unknown, busy = world.run(body)
    assert gone.error == "not_found"
    assert "was still running" in gone.message
    assert (unknown.error, unknown.message) == ("not_found", "There is no job with this job_id in the work VM.")
    assert (busy.error, busy.message) == ("unavailable", manager_module.NOT_RUNNING)


def test_a_stop_and_an_instance_that_stopped_name_why_the_job_ended(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[str, str, str]:
        task_vm = await vms.request(session(), {"cpus": 4})
        paused = await job(vms, session(), "one")
        vm = await records.get(vms.deps.db, task_vm["workvm_id"])
        assert vm is not None
        assert await vms.stop(vm, reason="paused")
        again = await vms.request(session(), {"cpus": 4})  # started again with its disk
        crashed = await job(vms, session(), "two")
        for name in list(world.instances):
            world.instances[name] = "Stopped"  # the instance stopped by itself
        await vms.slot_pass()
        return again["workvm_id"], paused, crashed

    vm_id, paused, crashed = world.run(body)
    assert f"runner.workvm job_lost job_id={paused} workvm_id={vm_id} action=stopped reason=paused" in world.logs
    assert (
        f"runner.workvm job_lost job_id={crashed} workvm_id={vm_id} action=stopped reason=instance_not_running"
        in world.logs
    )


def test_a_vm_deleted_without_settling_still_names_its_jobs(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A VM that is not `running` when it goes (here `stopping`) ends its open runs in `_remove`; at most
    `ENDED_JOBS_KEPT` are kept, the oldest go first."""
    monkeypatch.setattr(manager_module, "ENDED_JOBS_KEPT", 1)

    async def body(vms: WorkVms) -> tuple[WorkVms, str, str, str]:
        task_vm = await vms.request(session(), {"cpus": 4})
        first = await job(vms, session(), "one")
        second = await job(vms, session(), "two")
        with psycopg.connect(world.dsn, autocommit=True) as conn:
            conn.execute("UPDATE runner.workvm SET state = 'stopping' WHERE id = %s", (task_vm["workvm_id"],))
        vm = await records.get(vms.deps.db, task_vm["workvm_id"])
        assert vm is not None
        assert await vms.delete(vm, reason="failed")
        return vms, task_vm["workvm_id"], first, second

    vms, vm_id, first, second = world.run(body)
    assert list(vms.lost_jobs) == [second]
    assert vms.lost_jobs[second] == Ended(vm_id, TASK, "deleted", "failed")
    assert f"runner.workvm job_lost job_id={first} workvm_id={vm_id} action=deleted reason=failed" in world.logs


def test_a_release_of_a_vm_not_settled_still_names_the_releasing_session(world: World) -> None:
    """A VM that is not `running` when it is released ends its open runs in `_remove`: they keep the releasing
    session as well."""

    async def body(vms: WorkVms) -> tuple[WorkVms, str, str]:
        task_vm = await vms.request(session(), {"cpus": 4})
        running = await job(vms, session())
        with psycopg.connect(world.dsn, autocommit=True) as conn:
            conn.execute("UPDATE runner.workvm SET state = 'stopping' WHERE id = %s", (task_vm["workvm_id"],))
        assert (await vms.release(session(), {}))["released"] is True
        return vms, task_vm["workvm_id"], running

    vms, vm_id, running = world.run(body)
    assert vms.lost_jobs[running] == Ended(vm_id, TASK, "deleted", "released", SESSION)


def test_the_slot_pass_changes_nothing_while_the_volume_is_away(world: World) -> None:
    """With the volume unmounted Lima finds no slot home: every VM would look gone and be deleted with its jobs."""

    async def body(vms: WorkVms) -> tuple[list[str], list[str], list[str], bool, bool]:
        await vms.request(session(), {"cpus": 4})
        world.instances.clear()  # what Lima lists without the slot homes
        world.volume = False
        held = await vms.slot_pass()
        again = await vms.slot_pass()
        away = await vms.volume_pass()
        world.volume = True
        resumed = await vms.slot_pass()
        return held, again, resumed, away, await vms.volume_pass()

    held, again, resumed, away, back = world.run(body)
    assert (held, again) == ([], [])
    assert world.logs.count("runner.workvm slot_pass_held cause=volume_not_in_place") == 1
    assert "runner.workvm slot_pass_resumed" in world.logs
    assert len(resumed) == 1  # with the volume back the pass sees the real state again
    assert (away, back) == (False, True)


def test_a_start_waits_for_the_volume_to_be_mounted_back(world: World) -> None:
    """Bug of 2026-12-04 on a runner device: while the volume was away every start failed at once (1410
    `workvm_unavailable`). Now a start waits while the daemon mounts it back (`VolumeCheck`) and then gets its VM."""
    world.volume = False

    def mounted_back(world: World) -> None:
        if len(world.sleeps) == 2:
            world.volume = True

    world.on_sleep = mounted_back

    async def body(vms: WorkVms) -> dict[str, Any]:
        return await vms.request(session(), {"cpus": 4})

    assert world.run(body)["workvm_id"]
    assert world.sleeps[:2] == [manager_module.VOLUME_POLL, manager_module.VOLUME_POLL]
    assert not any("unavailable cause=" in line for line in world.logs)


def test_a_tool_call_does_not_wait_for_the_volume(world: World) -> None:
    """Inside a tool call (a VM too small for its declaration) the guest waits less than `VOLUME_WAIT`: the call gets
    the volume's sentence at once instead of a bare timeout."""
    world.volume = False

    async def body(vms: WorkVms) -> OperationFailed:
        with pytest.raises(OperationFailed) as caught:
            await vms.check_new(session(), cpus=4, wait=False)
        return caught.value

    failed = world.run(body)
    assert (failed.code, failed.message) == ("workvm_unavailable", manager_module.NO_VOLUME)
    assert world.sleeps == []


def test_a_volume_that_stays_away_names_itself_to_the_session(world: World) -> None:
    world.volume = False

    async def body(vms: WorkVms) -> None:
        await vms.request(session(), {"cpus": 4})

    with pytest.raises(OperationFailed) as caught:
        world.run(body)
    assert (caught.value.code, caught.value.message) == ("workvm_unavailable", manager_module.NO_VOLUME)
    assert "disk volume of the work VMs is not mounted" in manager_module.NO_VOLUME
    assert world.sleeps == [manager_module.VOLUME_POLL] * int(manager_module.VOLUME_WAIT / manager_module.VOLUME_POLL)
    assert "runner.workvm unavailable cause=volume" in world.logs


def away(world: World) -> None:
    """The volume of the slot homes is away and the cached answer says so: Lima finds no instance."""
    world.hidden.update(world.instances)
    world.instances.clear()
    world.volume = False


async def resume_by(vms: WorkVms, by: str) -> tuple[str, str]:
    """The stopped task VM resumed by a `workvm.request` or a tool call that fails: its error and message."""
    if by == "request":
        with pytest.raises(OperationFailed) as failed:
            await vms.request(session(), {"cpus": 4})
        message = failed.value.message
        assert message is not None  # `workvm_unavailable` always names why
        return failed.value.code, message
    with pytest.raises(CallFailed) as caught:
        await vms.call(
            None, session(), "workvm_exec", {"cpus": 4, "command": "true", "sync": "none", "wait_seconds": 30}
        )
    return caught.value.error, caught.value.message


def unavailable(by: str, message: str = manager_module.NO_VOLUME) -> tuple[str, str]:
    if by == "request":
        return "workvm_unavailable", message
    return "unavailable", f"The stopped work VM could not start yet: {message}"


@pytest.mark.parametrize("by", ["request", "call"])
def test_a_resume_waits_for_the_volume_and_keeps_the_stopped_vm(world: World, by: str) -> None:
    """Review 2 of #604: a stopped VM resumed while the volume was away found no instance, the start failed
    `lima_instance_missing` and the VM was deleted with the disk the session wanted to keep. Now the resume waits for
    the volume as a new start does - a request up to `VOLUME_WAIT`, a tool call not at all - and the VM stays stopped;
    with the volume back the same VM runs again."""

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        vm_id = await stopped_task_vm(vms)
        slept, calls = len(world.sleeps), len(world.calls)
        away(world)
        failed = await resume_by(vms, by)
        kept, waits = states(world), world.sleeps[slept:]
        tried = sum(1 for operation, _slot in world.calls[calls:] if operation == "start")
        world.mount()
        return vm_id, failed, kept, waits, tried, await vms.request(session(), {"cpus": 4})

    vm_id, failed, kept, waits, tried, again = world.run(body)
    assert failed == unavailable(by)
    assert (kept, tried) == ({"task": "stopped"}, 0)  # no start was tried: the VM keeps its disk
    rounds = int(manager_module.VOLUME_WAIT / manager_module.VOLUME_POLL) if by == "request" else 0
    assert waits == [manager_module.VOLUME_POLL] * rounds
    assert "runner.workvm unavailable cause=volume" in world.logs
    assert again["workvm_id"] == vm_id
    assert states(world) == {"task": "running"}


def test_a_resume_goes_on_once_the_volume_is_back(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[str, dict[str, Any]]:
        vm_id = await stopped_task_vm(vms)
        away(world)

        def back(world: World) -> None:  # mounted back during the second wait
            if len(world.sleeps) >= 2:
                world.mount()

        world.on_sleep = back
        return vm_id, await vms.request(session(), {"cpus": 4})

    vm_id, resumed = world.run(body)
    assert resumed["workvm_id"] == vm_id
    assert states(world) == {"task": "running"}


@pytest.mark.parametrize("by", ["request", "call"])
@pytest.mark.parametrize(
    ("error", "cause"), [(None, "volume_not_in_place"), (OSError("diskutil hangs"), "look_failed error=OSError")]
)
def test_a_resume_that_finds_no_instance_keeps_the_vm_unless_it_is_gone(
    world: World, by: str, error: Exception | None, cause: str
) -> None:
    """The volume went after the resume found it in place (the cached answer still says so): the start finds no
    instance. The VM is deleted only when a fresh look finds the volume in place and its slot listed again lacks the
    instance (`instance_gone`); a look that finds it away, or that fails, keeps the VM stopped with its disk."""

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        vm_id = await stopped_task_vm(vms)
        world.unmount(remounts=False)
        world.look_error = error
        failed = await resume_by(vms, by)
        kept = states(world)
        world.look_error = None
        world.mount()
        return vm_id, failed, kept, await vms.request(session(), {"cpus": 4})

    vm_id, failed, kept, again = world.run(body)
    assert failed == unavailable(by)
    assert kept == {"task": "stopped"}
    assert f"runner.workvm deletion_held step=resume workvm_id={vm_id} cause={cause}" in world.logs
    assert not any(operation == "delete" for operation, _slot in world.calls)
    assert again["workvm_id"] == vm_id
    assert states(world) == {"task": "running"}


def test_a_resume_whose_instance_is_gone_with_the_volume_in_place_deletes_it(world: World) -> None:
    """The instance is really gone (the volume in place, the slot listed again lacks it): the VM goes as before and
    the request gets a new one."""

    async def body(vms: WorkVms) -> tuple[str, dict[str, Any], Any]:
        vm_id = await stopped_task_vm(vms)
        world.instances.clear()
        got = await vms.request(session(), {"cpus": 4})
        return vm_id, got, await records.get(vms.deps.db, vm_id)

    vm_id, got, old = world.run(body)
    assert got["workvm_id"] != vm_id
    assert old is None or old.state == "deleted"
    assert not any("deletion_held step=resume" in line for line in world.logs)


def test_a_resume_gives_no_pool_entry_back_while_the_volume_is_away(world: World) -> None:
    """The volume goes while the resume waits in the queue: the deletion of a ready pool entry would count as done
    while its disk stays, so the entry stays until the volume is back."""
    world.settings = dataclasses.replace(world.settings, pool_size=1)
    seen: list[tuple[list[str], bool]] = []

    async def body(vms: WorkVms) -> tuple[str, list[str], dict[str, Any]]:
        vm_id = await stopped_task_vm(vms)
        await vms.pool_pass()
        pooled = [entry.lima_name for entry in await records.pool(vms.deps.db)]
        fits = vms._fits

        def back(world: World) -> None:  # the volume is back for the next look in the queue
            world.volume = True

        async def judged(*args: Any, **kwargs: Any) -> tuple[bool, int]:
            if not seen:  # the first look in the queue: the volume went after `_resume` found it in place
                seen.append(([], False))
                world.volume = False
                world.on_sleep = back
                return False, world.free_mib
            if len(seen) == 1:
                entries = [entry.lima_name for entry in await records.pool(vms.deps.db)]
                seen.append((entries, any(operation == "delete" for operation, _slot in world.calls)))
            return await fits(*args, **kwargs)

        vms._fits = judged  # type: ignore[method-assign]
        return vm_id, pooled, await vms.request(session(), {"cpus": 4})

    vm_id, pooled, resumed = world.run(body)
    assert len(pooled) == 1
    assert seen[1] == (pooled, False)  # the entry stayed while the volume was away
    assert resumed["workvm_id"] == vm_id
    assert states(world) == {"task": "running"}


def test_a_new_start_gives_no_pool_entry_back_while_the_volume_is_away(world: World) -> None:
    """Review 2 of #742: the queue of a new start had no such guard. The volume goes while a request the pool cannot
    serve (a large VM) waits in the queue: the ready pool entry stays until the volume is back."""
    world.settings = dataclasses.replace(world.settings, pool_size=1)
    seen: list[tuple[list[str], bool]] = []

    async def body(vms: WorkVms) -> tuple[list[str], dict[str, Any], list[str]]:
        await vms.pool_pass()
        pooled = [entry.lima_name for entry in await records.pool(vms.deps.db)]
        fits = vms._fits

        def back(world: World) -> None:  # the volume is back for the next look in the queue
            world.volume = True

        async def judged(*args: Any, **kwargs: Any) -> tuple[bool, int]:
            if not seen:  # the first look in the queue: the volume went after the request found it in place
                seen.append(([], False))
                world.volume = False
                world.on_sleep = back
                return False, world.free_mib
            if len(seen) == 1:
                entries = [entry.lima_name for entry in await records.pool(vms.deps.db)]
                seen.append((entries, any(operation == "delete" for operation, _slot in world.calls)))
            return await fits(*args, **kwargs)

        vms._fits = judged  # type: ignore[method-assign]
        started = await vms.request(session(), {"cpus": 8})
        return pooled, started, [entry.lima_name for entry in await records.pool(vms.deps.db)]

    pooled, started, left = world.run(body)
    assert len(pooled) == 1
    assert seen[1] == (pooled, False)  # the entry stayed while the volume was away
    assert (started["created"], started["cpus"]) == (True, 8)
    assert left == pooled  # and the start needed no room of it once the volume was back
    assert states(world) == {"task": "running"}


@pytest.mark.parametrize("by", ["request", "call"])
@pytest.mark.parametrize("cause", ["volume_away", "volume_not_in_place"])
def test_a_resume_that_fails_otherwise_with_the_volume_away_keeps_the_vm(world: World, by: str, cause: str) -> None:
    """Review 2 of #742: only a start that found no instance was held; any other failure that is not transient deleted
    the VM without a look at the volume. Now such a failure keeps the VM with its disk while the cached answer
    says the volume is away (it went during the start) or the fresh look finds it away."""

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        vm_id = await stopped_task_vm(vms)
        ready = vms._wait_ready

        async def never_ready(vm: Any) -> None:  # the volume goes during the start, and a look saw it go
            world.volume = False
            raise WorkVmError("workvm_not_ready")

        if cause == "volume_away":
            vms._wait_ready = never_ready  # type: ignore[method-assign]
        else:  # it went unseen: Lima fails the start and the stop that follows, the fresh look finds it away
            world.unmount(remounts=False)
            world.fail |= {"start", "stop"}
        failed = await resume_by(vms, by)
        kept = states(world)
        vms._wait_ready = ready  # type: ignore[method-assign]
        world.fail.clear()
        world.mount()
        return vm_id, failed, kept, await vms.request(session(), {"cpus": 4})

    vm_id, failed, kept, again = world.run(body)
    assert failed == unavailable(by)
    # neither stop was confirmed: it may still run, so its slot stays taken until the session's next request ends it
    assert kept == {"task": "stopped" if cause == "volume_away" else "stopping"}
    assert f"runner.workvm deletion_held step=resume workvm_id={vm_id} cause={cause}" in world.logs
    assert not any(operation == "delete" for operation, _slot in world.calls)
    assert again["workvm_id"] == vm_id
    assert states(world) == {"task": "running"}


@pytest.mark.parametrize("by", ["request", "call"])
def test_a_vm_whose_end_was_not_confirmed_starts_again_on_the_next_use(world: World, by: str) -> None:
    """Review of #3112: a failed start whose end is not confirmed leaves the VM `stopping`. The next request or
    call ends it itself instead of being told that the VM is gone, and is refused while that end fails too."""

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        vm_id = await stopped_task_vm(vms)
        [name] = world.instances
        ready = vms._wait_ready

        async def out_of_sight(_vm: Any) -> None:
            del world.instances[name]
            world.fail = {"stop", "halt"}
            raise WorkVmError("workvm_not_ready")

        vms._wait_ready = out_of_sight  # type: ignore[method-assign,assignment]
        await resume_by(vms, by)
        vms._wait_ready = ready  # type: ignore[method-assign]
        world.instances[name] = "Running"
        refused = await resume_by(vms, by), states(world)
        world.fail = set()
        if by == "call":
            await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "true", "sync": "none"})
        again = await vms.request(session(), {"cpus": 4})
        return vm_id, refused, again["workvm_id"], states(world), world.instances[name]

    world.scripts["true"] = (b"", "exited", 0)
    vm_id, refused, again, after, status = world.run(body)
    assert refused == (unavailable(by, manager_module.NOT_ENDED), {"task": "stopping"})
    assert (after, status) == ({"task": "running"}, "Running")
    assert again == vm_id


def test_a_resume_cancelled_during_the_stop_of_a_held_start_leaves_the_vm_stopped(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #759: after a hold (`cause=volume_away`) the row went back to `stopped` unshielded, behind a real
    `limactl stop` in a thread; a caller cancelled there left the row `starting` with no start in flight, and the next
    slot pass deleted the VM with its disk (`start_interrupted`). Now the cancel waits for the row to be back."""
    stop = FakeLima.stop
    stopping, go = threading.Event(), threading.Event()

    def blocking(self: FakeLima, name: str) -> None:
        stopping.set()
        go.wait(10)
        stop(self, name)

    live_session(world, SESSION)  # the VM is needed: only the row left `starting` could delete it

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        vm_id = await stopped_task_vm(vms)
        ready = vms._wait_ready

        async def never_ready(vm: Any) -> None:  # the volume goes during the start, and a look saw it go
            world.volume = False
            raise WorkVmError("workvm_not_ready")

        vms._wait_ready = never_ready  # type: ignore[method-assign]
        monkeypatch.setattr(FakeLima, "stop", blocking)
        resuming = asyncio.ensure_future(vms.request(session(), {"cpus": 4}))
        try:
            while not stopping.is_set():
                await asyncio.sleep(0.01)
            during = states(world)
            resuming.cancel()
            await asyncio.sleep(0.05)
            waits = not resuming.done()  # the cancel waits for the row to be back
        finally:
            go.set()
        with pytest.raises(asyncio.CancelledError):
            await resuming
        kept = states(world)
        vms._wait_ready = ready  # type: ignore[method-assign]
        monkeypatch.setattr(FakeLima, "stop", stop)
        world.mount()
        await vms.slot_pass()
        return vm_id, during, waits, kept, await vms.request(session(), {"cpus": 4})

    vm_id, during, waits, kept, again = world.run(body)
    assert during == {"task": "starting"}
    assert waits
    assert kept == {"task": "stopped"}
    assert f"runner.workvm deletion_held step=resume workvm_id={vm_id} cause=volume_away" in world.logs
    assert not any("start_interrupted" in line for line in world.logs)
    assert not any(operation == "delete" for operation, _slot in world.calls)
    assert again["workvm_id"] == vm_id
    assert states(world) == {"task": "running"}


def test_a_resume_cancelled_during_the_look_leaves_the_vm_stopped(world: World) -> None:
    """Review 2 of #742: the look and the second listing run outside the VM's lock with the row `starting`; a caller
    cancelled there left the row `starting`, and the next slot pass deleted the VM with its disk. Now the row goes
    back to `stopped` when the caller is cancelled, and the same VM starts again later."""

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        vm_id = await stopped_task_vm(vms)
        world.unmount(remounts=False)
        look = vms.deps.volume_look
        looking = asyncio.Event()

        async def hangs() -> bool:
            looking.set()
            return await asyncio.Event().wait()  # never: the look hangs

        vms.deps.volume_look = hangs
        resuming = asyncio.ensure_future(vms.request(session(), {"cpus": 4}))
        await looking.wait()
        during = states(world)
        resuming.cancel()
        with pytest.raises(asyncio.CancelledError):
            await resuming
        kept, marked = states(world), dict(vms.resuming)
        vms.deps.volume_look = look
        world.mount()
        return vm_id, during, kept, marked, await vms.request(session(), {"cpus": 4})

    vm_id, during, kept, marked, again = world.run(body)
    assert during == {"task": "starting"}  # the start found no instance, the look hangs outside the VM's lock
    assert (kept, marked) == ({"task": "stopped"}, {})
    assert not any(operation == "delete" for operation, _slot in world.calls)
    assert again["workvm_id"] == vm_id
    assert states(world) == {"task": "running"}


SLOW = 'level=fatal msg="hostagent (\\"/var/lima/wvm/ha.pid\\") did not start up in 5s"'
"""Lima's answer of a start that failed for a transient reason (`START_REASON_TEXT`, HOT-42)."""


def test_a_resume_cancelled_during_the_stop_of_a_transient_keep_leaves_the_vm_stopped(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #759: a start that failed for a transient reason put the row back to `stopped` unshielded, behind
    a real `limactl stop` in a thread; a caller cancelled there left the row `starting`, and the next slot pass deleted
    the VM with its disk (`start_interrupted`). Now the cancel waits for the row to be back."""
    stop = FakeLima.stop
    stopping, go = threading.Event(), threading.Event()

    def blocking(self: FakeLima, name: str) -> None:
        stopping.set()
        go.wait(10)
        stop(self, name)

    live_session(world, SESSION)  # the VM is needed: only the row left `starting` could delete it

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        vm_id = await stopped_task_vm(vms)
        world.fail.add("start")
        world.lima_stderr = SLOW
        monkeypatch.setattr(FakeLima, "stop", blocking)
        resuming = asyncio.ensure_future(vms.request(session(), {"cpus": 4}))
        try:
            while not stopping.is_set():
                await asyncio.sleep(0.01)
            during = states(world)
            resuming.cancel()
            await asyncio.sleep(0.05)
            waits = not resuming.done()  # the cancel waits for the row to be back
        finally:
            go.set()
        with pytest.raises(asyncio.CancelledError):
            await resuming
        kept = states(world)
        world.fail.clear()
        monkeypatch.setattr(FakeLima, "stop", stop)
        await vms.slot_pass()
        return vm_id, during, waits, kept, await vms.request(session(), {"cpus": 4})

    vm_id, during, waits, kept, again = world.run(body)
    assert during == {"task": "starting"}
    assert waits
    assert kept == {"task": "stopped"}
    assert not any("start_interrupted" in line for line in world.logs)
    assert not any(operation == "delete" for operation, _slot in world.calls)
    assert again["workvm_id"] == vm_id
    assert states(world) == {"task": "running"}


@pytest.mark.parametrize("started", [True, False])
def test_a_resume_cancelled_during_limactl_start_leaves_the_vm_stopped(
    world: World, monkeypatch: pytest.MonkeyPatch, started: bool
) -> None:
    """Review 1 of #759: a caller cancelled during `limactl start` (or the ready check) left the row `starting`, and
    the next slot pass deleted the VM with its disk (`start_interrupted`). Now the cancel waits for `limactl start` to
    end - whether it started the instance or failed -, stops the instance and puts the row back to `stopped`."""
    start = FakeLima.start
    starting, go = threading.Event(), threading.Event()

    def blocking(self: FakeLima, name: str, **kwargs: Any) -> None:
        starting.set()
        go.wait(10)
        start(self, name, **kwargs)

    live_session(world, SESSION)  # the VM is needed: only the row left `starting` could delete it

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        vm_id = await stopped_task_vm(vms)
        row = await records.get(vms.deps.db, vm_id)
        assert row is not None
        name = row.lima_name
        monkeypatch.setattr(FakeLima, "start", blocking)
        if not started:
            world.fail.add("start")
        resuming = asyncio.ensure_future(vms.request(session(), {"cpus": 4}))
        try:
            while not starting.is_set():
                await asyncio.sleep(0.01)
            during = states(world)
            resuming.cancel()
            await asyncio.sleep(0.05)
            waits = not resuming.done()  # the cancel waits for `limactl start` and the row
        finally:
            go.set()
        with pytest.raises(asyncio.CancelledError):
            await resuming
        kept, instance = states(world), world.instances[name]
        operations = [operation for operation, _slot in world.calls]
        world.fail.clear()
        monkeypatch.setattr(FakeLima, "start", start)
        await vms.slot_pass()
        return vm_id, during, waits, kept, instance, operations, await vms.request(session(), {"cpus": 4})

    vm_id, during, waits, kept, instance, operations, again = world.run(body)
    assert during == {"task": "starting"}
    assert waits
    assert (kept, instance) == ({"task": "stopped"}, "Stopped")
    assert operations[-2:] == ["start", "stop"]  # the stop only once `limactl start` ended
    assert f"runner.workvm resume_cancelled workvm_id={vm_id}" in world.logs
    assert not any("start_interrupted" in line for line in world.logs)
    assert not any(operation == "delete" for operation, _slot in world.calls)
    assert again["workvm_id"] == vm_id
    assert states(world) == {"task": "running"}


def test_a_resume_cancelled_during_the_update_to_running_keeps_the_vm_running(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #759: after a start that succeeded, a caller cancelled during the update of the row to `running`
    left it `starting` with the instance running, and the next slot pass deleted the VM (`start_interrupted`). Now the
    update is shielded: the cancel waits for the row to be `running` and is raised afterwards."""
    update = records.update
    updating, go = asyncio.Event(), asyncio.Event()

    async def held(db: Any, workvm_id: str, **fields: Any) -> Any:
        if fields.get("state") == "running" and "stopped_at" in fields:  # the update of `_start_stopped`
            updating.set()
            await go.wait()  # not committed yet when the cancel comes
        return await update(db, workvm_id, **fields)

    live_session(world, SESSION)  # the VM is needed: only the row left `starting` could delete it

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        vm_id = await stopped_task_vm(vms)
        monkeypatch.setattr(records, "update", held)
        resuming = asyncio.ensure_future(vms.request(session(), {"cpus": 4}))
        try:
            await asyncio.wait_for(updating.wait(), 10)
            during = states(world)
            resuming.cancel()
            await asyncio.sleep(0.05)
            waits = not resuming.done()  # the cancel waits for the update
        finally:
            go.set()
        with pytest.raises(asyncio.CancelledError):
            await resuming
        kept = states(world)
        monkeypatch.setattr(records, "update", update)
        await vms.slot_pass()
        return vm_id, during, waits, kept, states(world), await vms.request(session(), {"cpus": 4})

    vm_id, during, waits, kept, after_pass, again = world.run(body)
    assert during == {"task": "starting"}
    assert waits
    assert kept == {"task": "running"}
    assert after_pass == {"task": "running"}
    assert not any("start_interrupted" in line for line in world.logs)
    assert not any(operation == "delete" for operation, _slot in world.calls)
    assert again["workvm_id"] == vm_id


def cancelled_before_the_start(world: World, hang: Callable[[WorkVms, asyncio.Event], Callable[[], None]]) -> None:
    """A resume cancelled after its queue set the row to `starting` and before `_start_stopped` began: `hang` makes
    one step of that window wait (it sets the event once there) and returns how to undo it. The row ends `stopped`,
    a slot pass deletes nothing, and the same VM resumes later."""
    live_session(world, SESSION)  # the VM is needed: only the row left `starting` could delete it

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        vm_id = await stopped_task_vm(vms)
        there = asyncio.Event()
        undo = hang(vms, there)
        resuming = asyncio.ensure_future(vms.request(session(), {"cpus": 4}))
        await asyncio.wait_for(there.wait(), 10)
        during = states(world)
        resuming.cancel()
        with pytest.raises(asyncio.CancelledError):
            await resuming
        kept, marked = states(world), dict(vms.resuming)
        undo()
        await vms.slot_pass()
        return vm_id, during, kept, marked, states(world), await vms.request(session(), {"cpus": 4})

    vm_id, during, kept, marked, after_pass, again = world.run(body)
    assert during == {"task": "starting"}
    assert (kept, marked, after_pass) == ({"task": "stopped"}, {}, {"task": "stopped"})
    assert not any("start_interrupted" in line for line in world.logs)
    assert not any(operation == "delete" for operation, _slot in world.calls)
    assert again["workvm_id"] == vm_id
    assert states(world) == {"task": "running"}


async def _never() -> None:
    await asyncio.Event().wait()


def test_a_resume_cancelled_during_its_admission_leaves_the_vm_stopped(world: World) -> None:
    """Review 1 of #759 at b8809d8f: a caller cancelled in `admission.started`, right after the queue set the row to
    `starting`, left it `starting`, and the next slot pass deleted the VM with its disk. Now the row goes back."""

    def hang(vms: WorkVms, there: asyncio.Event) -> Callable[[], None]:
        started = vms.deps.admission.started

        async def hangs(kind: str, **kwargs: Any) -> None:
            there.set()
            await _never()

        vms.deps.admission.started = hangs  # type: ignore[method-assign]

        def undo() -> None:
            vms.deps.admission.started = started  # type: ignore[method-assign]

        return undo

    cancelled_before_the_start(world, hang)


def test_a_resume_cancelled_while_it_leaves_the_queue_mirror_leaves_the_vm_stopped(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #759 at b8809d8f: a caller cancelled in `records.wait_remove`, once the queue found the slot and
    set the row to `starting`, left it `starting` (`contextlib.suppress(Exception)` lets a cancel through), and the
    next slot pass deleted the VM with its disk. Now the row goes back."""
    remove = records.wait_remove

    def hang(vms: WorkVms, there: asyncio.Event) -> Callable[[], None]:
        async def hangs(db: Any, ticket: str) -> None:
            if not there.is_set():  # the first removal, the one of `_queued`; the one of `_leave` passes
                there.set()
                await _never()
            await remove(db, ticket)

        monkeypatch.setattr(records, "wait_remove", hangs)
        return lambda: monkeypatch.setattr(records, "wait_remove", remove)

    cancelled_before_the_start(world, hang)


def test_a_resume_cancelled_while_it_waits_for_the_vm_lock_leaves_the_vm_stopped(world: World) -> None:
    """Review 1 of #759 at b8809d8f: a caller cancelled while `_start_stopped` waited for the VM's lock left the row
    `starting`, and the next slot pass deleted the VM with its disk. Now the row goes back, under the lock once it is
    free (the put back takes it itself: no deadlock)."""
    live_session(world, SESSION)  # the VM is needed: only the row left `starting` could delete it

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        vm_id = await stopped_task_vm(vms)
        lock = vms._lock(vm_id)
        await lock.acquire()  # another holder of the VM's lock
        try:
            resuming = asyncio.ensure_future(vms.request(session(), {"cpus": 4}))
            while not lock._waiters:
                await asyncio.sleep(0.01)
            during = states(world)
            resuming.cancel()
            await asyncio.sleep(0.05)
            waits = not resuming.done()  # the put back waits for the lock
        finally:
            lock.release()
        with pytest.raises(asyncio.CancelledError):
            await resuming
        kept, locked = states(world), lock.locked()
        await vms.slot_pass()
        return vm_id, during, waits, kept, locked, states(world), await vms.request(session(), {"cpus": 4})

    vm_id, during, waits, kept, locked, after_pass, again = world.run(body)
    assert during == {"task": "starting"}
    assert waits
    assert (kept, locked, after_pass) == ({"task": "stopped"}, False, {"task": "stopped"})
    assert not any("start_interrupted" in line for line in world.logs)
    assert not any(operation == "delete" for operation, _slot in world.calls)
    assert again["workvm_id"] == vm_id
    assert states(world) == {"task": "running"}


def test_a_new_start_deletes_no_stopped_vm_for_its_disk_while_the_volume_is_away(world: World) -> None:
    """Review 1 of #759: the queue of a new start deleted the oldest stopped VM for its disk while the volume was
    away, where the deletion counts as done and the disk stays out of sight. The volume goes while a request the disk
    room holds back waits in the queue: the stopped VM stays until the volume is back."""
    world.disk_free_gib, world.disk_written_gib = 60, 30  # the stopped VM leaves less than the reserve and a start
    seen: list[tuple[str, bool]] = []

    async def body(vms: WorkVms) -> tuple[str, dict[str, Any], Any]:
        vm_id = await stopped_task_vm(vms)
        fits = vms._fits

        def back(world: World) -> None:  # the volume is back for the next look in the queue
            world.volume = True

        async def judged(*args: Any, **kwargs: Any) -> tuple[bool, int]:
            if not seen:  # the first look in the queue: the volume went after the request found it in place
                seen.append(("", False))
                world.volume = False
                world.on_sleep = back
            elif len(seen) == 1:
                stopped = await records.get(vms.deps.db, vm_id)
                assert stopped is not None
                seen.append((stopped.state, any(operation == "delete" for operation, _slot in world.calls)))
            return await fits(*args, **kwargs)

        vms._fits = judged  # type: ignore[method-assign]
        started = await vms.request(session(OTHER, task_id=TASK_B), {"cpus": 4})
        return vm_id, started, await records.get(vms.deps.db, vm_id)

    vm_id, started, old = world.run(body)
    assert seen[1] == ("stopped", False)  # the stopped VM stayed with its disk while the volume was away
    assert started["created"] is True
    assert started["workvm_id"] != vm_id
    assert old is not None
    assert old.state == "deleted"  # once the volume was back, it gave its disk as before


def unlistable(world: World) -> None:
    """The instances are out of sight and no slot can be listed, while every look finds the volume in place."""
    world.hidden.update(world.instances)
    world.instances.clear()
    world.fail_list = {0, 1}


def mounted_back(world: World) -> None:
    """Something else unmounted the volume before the start and mounts it back just before the look."""
    world.remounted_by_something_else(at_list=False)


@pytest.mark.parametrize("by", ["request", "call"])
@pytest.mark.parametrize(("arrange", "cause"), [(unlistable, "relist_failed"), (mounted_back, "instance_present")])
def test_a_hold_that_is_not_the_volume_s_does_not_name_the_volume(
    world: World, by: str, arrange: Callable[[World], None], cause: str
) -> None:
    """Review 2 of #742: every hold answered that the volume is not mounted, also when the second listing failed or
    still named the instance, where the volume may be in place. Those holds say that the stopped VM could not be
    started yet and is kept."""

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        vm_id = await stopped_task_vm(vms)
        arrange(world)
        failed = await resume_by(vms, by)
        kept = states(world)
        world.fail_list.clear()
        world.mount()
        return vm_id, failed, kept, await vms.request(session(), {"cpus": 4})

    vm_id, failed, kept, again = world.run(body)
    assert failed == unavailable(by, manager_module.NOT_RESUMED)
    assert kept == {"task": "stopped"}
    assert f"runner.workvm deletion_held step=resume workvm_id={vm_id} cause={cause}" in world.logs
    assert not any(operation == "delete" for operation, _slot in world.calls)
    assert again["workvm_id"] == vm_id
    assert states(world) == {"task": "running"}


def test_the_sentence_of_a_hold_that_is_not_the_volume_s() -> None:
    text = manager_module.NOT_RESUMED
    assert text.isascii()
    assert len(text) <= len(manager_module.NO_BOUNDARY)  # no longer than the other sentences of `workvm_unavailable`
    assert "could not be started yet and is kept stopped with its disk" in text
    assert "volume" not in text
    assert {"instance_present", "relist_failed"} <= manager_module.NOT_THE_VOLUME


def test_without_slots_the_volume_is_not_asked(world: World) -> None:
    world.settings = manager_module.Settings(
        slots=0, max_cpus=8, idle_seconds=600, queue_seconds=10, ssh_port_base=47200, test_mode=True
    )
    world.volume = False

    async def body(vms: WorkVms) -> tuple[bool, list[str]]:
        return await vms.volume_pass(), await vms.slot_pass()

    assert world.run(body) == (True, [])
    assert not any("slot_pass_held" in line for line in world.logs)
