"""Lifecycle of work VMs added by KOR-43 (ADR-080 sections 2, 4 and 5; docs/platform/spec/13-work-vm.md sections 7
and 12): paused sessions stop their VM and start it again, credit, closed tasks, run VMs, failed deletions and the
sweep, the countdown of an implicit start and the log of a long job."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import subprocess
import threading
from collections import Counter
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from psycopg.rows import dict_row

from agent_runner import lifecycle
from agent_runner.github import snapshot
from agent_runner.operations.extensions import OperationFailed
from agent_runner.store.migrate import migrate
from agent_runner.store.pool import open_pool
from agent_runner.vm.capacity import vm_footprint_mib
from agent_runner.vm.lima import Lima, LimaError, drain
from agent_runner.workvm import manager, records, service
from agent_runner.workvm.jobs import ShellResult, WorkVmError
from agent_runner.workvm.manager import NO_BOUNDARY_STOPPED, POOL_PROBE_ID, START_KEPT, CallFailed, WorkVms
from agent_runner.workvm.records import WorkVm

from .kit import CHILD, ORG, SESSION, START, TASK, TASK_B, FakeLima, World, session
from .test_task_vm_release import live_session


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


@pytest.fixture
def active(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    count = {"n": 0}

    async def active_sessions(db: Any, task_id: str, *, except_id: str | None = None) -> int:
        return count["n"]

    monkeypatch.setattr(records, "active_sessions", active_sessions)
    return count


def rows(world: World) -> list[dict[str, Any]]:
    with psycopg.connect(world.dsn, autocommit=True, row_factory=dict_row) as conn:
        return list(
            conn.execute(
                "SELECT id, state, scope, delete_reason, stopped_at FROM runner.workvm ORDER BY created_at, id"
            )
        )


def states(world: World) -> list[tuple[str, str | None]]:
    return world.vm_states()


# -- paused sessions -------------------------------------------------------------------------------------------------


def record_syncs(world: World, vms: WorkVms) -> None:
    """Each write of a VM's page cache (`WorkVms._flush`) stands in `world.calls` as `sync`."""
    plain = vms.deps.shell_for

    def recorded(of: WorkVm) -> Any:
        async def call(argv: Sequence[str], **named: Any) -> ShellResult:
            if list(argv) == ["sudo", "-n", "sync"]:
                world.calls.append(("sync", of.slot))
                return ShellResult(0, b"", False)
            result: ShellResult = await plain(of)(argv, **named)
            return result

        return call

    vms.deps.shell_for = recorded


def test_a_paused_session_stops_its_vms_and_a_call_starts_them_again(world: World, active: dict[str, int]) -> None:
    async def body(vms: WorkVms) -> tuple[list[str], list[str], dict[str, Any]]:
        await vms.request(session(), {"cpus": 4})
        await vms.request(session(), {"cpus": 4, "scope": "session"})
        active["n"] = 1  # another session of the task works: the task VM stays
        first = await vms.pause(session(), reason="session_paused")
        active["n"] = 0
        second = await vms.pause(session(), reason="credit_exhausted")
        assert await vms.stop(await records.get(vms.deps.db, first[0]), reason="x") is False  # type: ignore[arg-type]
        result = await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "true", "sync": "none"})
        return first, second, result

    first, second, result = world.run(body)
    assert len(first) == 1
    assert len(second) == 1
    assert result["state"] == "running"
    by_scope = {row["scope"]: row for row in rows(world)}
    own, task = by_scope["session"], by_scope["task"]
    assert own["state"] == "running"  # the session's own VM started again
    assert task["state"] == "stopped"
    assert task["stopped_at"] is not None
    assert ("stopped", "session_paused") in states(world)
    assert ("stopped", "credit_exhausted") in states(world)
    assert states(world)[-1] == ("created", None)
    assert ("stop", 0) in world.calls


def test_a_paused_session_with_a_running_job_keeps_its_vm(world: World, active: dict[str, int]) -> None:
    world.scripts["sleep 600"] = (b"", "running", None)

    async def body(vms: WorkVms) -> tuple[list[str], list[str], list[str]]:
        await vms.request(session(), {"cpus": 4})
        await vms.call(
            None, session(), "workvm_exec", {"cpus": 4, "command": "sleep 600", "sync": "none", "wait_seconds": 0}
        )
        busy = await vms.pause(session(), reason="session_paused", when_idle=True)
        world.helper_fail["list"] = ShellResult(1, b"", False)
        unreadable = await vms.pause(session(), reason="session_paused", when_idle=True)
        del world.helper_fail["list"]
        world.helper.jobs.clear()
        idle = await vms.pause(session(), reason="session_paused", when_idle=True)
        return busy, unreadable, idle

    busy, unreadable, idle = world.run(body)
    assert (busy, unreadable, len(idle)) == ([], [], 1)


def test_stopped_vms_hold_no_slot_and_are_deleted_after_the_keep_time(world: World) -> None:
    """ADR-059 addendum 4: both slots hold only stopped VMs, so a third task gets a slot at once; a stopped VM keeps
    its disk for `WORKVM_KEEP_STOPPED_SECONDS`, then it is deleted (`idle`)."""

    async def body(vms: WorkVms) -> tuple[dict[str, Any], list[str], list[str]]:
        await vms.request(session(), {"cpus": 4})
        await vms.request(session(CHILD, task_id=TASK_B), {"cpus": 4})
        for vm in await records.live(vms.deps.db, "running"):
            await vms.stop(vm, reason="session_paused")
        assert await records.used_slots(vms.deps.db) == set()
        third = session("0193000a-0000-7000-8000-0000000000c3", task_id="0193000a-0000-7000-8000-0000000000c4")
        created = await vms.request(third, {"cpus": 4})
        world.now += timedelta(seconds=vms.deps.settings.idle_seconds)
        first = await vms.idle_pass()  # the third VM is idle now: stopped; the stopped ones are kept
        world.now += timedelta(seconds=vms.deps.settings.keep_stopped_seconds)
        second = await vms.idle_pass()  # all three stood the keep time
        return created, first, second

    created, first, second = world.run(body)
    assert created["created"] is True
    assert world.sleeps == []  # nothing waited
    assert first == [created["workvm_id"]]
    assert len(second) == 3
    assert Counter(row["delete_reason"] for row in rows(world)) == {"idle": 3}


def test_resume_waits_for_its_slot_and_memory_and_a_failing_start_gives_a_new_vm(world: World) -> None:
    world.settings = dataclasses.replace(world.settings, queue_seconds=4)

    async def body(vms: WorkVms) -> list[Any]:
        first = await vms.request(session(), {"cpus": 4})
        vm = await records.get(vms.deps.db, first["workvm_id"])
        assert vm is not None
        await vms.stop(vm, reason="session_paused")
        world.free_mib = 1024
        with pytest.raises(OperationFailed) as waited:
            await vms._resume(vm)  # its RAM does not fit: it waits and keeps its disk
        kept = await records.get(vms.deps.db, vm.id)
        assert kept is not None
        world.free_mib = 1_000_000
        world.fail.add("start")
        vms.nothing_unsaved.add(vm.id)
        gone = await vms._resume(vm)  # the start fails, nothing in it is unsaved: deleted, the caller gets a new VM
        world.fail.discard("start")
        second = await vms.request(session(), {"cpus": 4})
        current = await records.get(vms.deps.db, second["workvm_id"])
        assert current is not None
        running = await vms._resume(current)  # not stopped (any more): returned as it is
        deleted = await vms._resume(vm)
        return [waited.value.code, kept.state, gone, running, deleted, second["created"]]

    code, kept, gone, running, deleted, created = world.run(body)
    assert (code, kept, gone, deleted, created) == ("timeout", "stopped", None, None, True)
    assert running.state == "running"
    assert Counter(row["delete_reason"] for row in rows(world)) == {"failed": 1, None: 1}
    assert any("resume_failed" in line for line in world.logs)


def test_a_resume_without_room_on_a_runner_with_a_hub_answers_a_retryable_timeout(world: World) -> None:
    """With a hub the resume of a stopped VM gets one physical check on its own device (WORK-START, 13-work-vm.md
    section 2): no room there now is a capacity outcome, `timeout` and retryable, never a final `workvm_unavailable`;
    the VM keeps its disk."""

    async def body(vms: WorkVms) -> tuple[OperationFailed, str]:
        first = await vms.request(session(), {"cpus": 4})
        vm = await records.get(vms.deps.db, first["workvm_id"])
        assert vm is not None
        await vms.stop(vm, reason="session_paused")

        async def send(data: Any) -> str:
            return "closed" if data["action"] == "close" else "waiting"

        vms.deps.start_request = send
        world.free_mib = 1024
        with pytest.raises(OperationFailed) as refused:
            await vms._resume(vm)
        kept = await records.get(vms.deps.db, vm.id)
        assert kept is not None
        return refused.value, kept.state

    failure, state = world.run(body)
    assert (failure.code, failure.retryable, state) == ("timeout", True, "stopped")


def unsaved_of(vms: WorkVms, monkeypatch: pytest.MonkeyPatch, cause: str | None) -> None:
    """The look before a stop finds `cause` (None: nothing unsaved)."""

    async def looked(_vm: Any) -> str | None:
        return cause

    monkeypatch.setattr(vms, "_unsaved", looked)


def test_a_stopped_vm_that_does_not_start_keeps_its_unsaved_files(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stopped VM whose start failed for no transient reason was deleted with its disk, and the session silently got
    an empty one. One that may hold unsaved work stays, and the session learns why."""

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        created = await vms.request(session(), {"cpus": 4})
        vm = await records.get(vms.deps.db, created["workvm_id"])
        assert vm is not None
        unsaved_of(vms, monkeypatch, "changed_files")
        await vms.stop(vm, reason="session_paused")
        world.fail.add("start")
        with pytest.raises(OperationFailed) as refused:
            await vms.request(session(), {"cpus": 4})
        state = rows(world)[0]["state"]
        world.fail.discard("start")
        again = await vms.request(session(), {"cpus": 4})
        return created, refused.value, state, again

    created, refused, state, again = world.run(body)
    assert (refused.code, refused.message, state) == ("workvm_unavailable", START_KEPT, "stopped")
    assert (again["workvm_id"], again["created"]) == (created["workvm_id"], False)
    assert any("resume_kept" in line and "cause=unsaved" in line for line in world.logs)


@pytest.mark.parametrize("ends", [True, False])
def test_a_failing_stop_never_deletes_unsaved_files(world: World, monkeypatch: pytest.MonkeyPatch, ends: bool) -> None:
    """Lima refuses to stop a VM that may hold unsaved work: it is ended by force and keeps its disk; one that still
    runs goes on."""

    world.scripts["sleep 600"] = (b"", "running", None)

    async def body(vms: WorkVms) -> tuple[bool, int, int]:
        created = await vms.request(session(), {"cpus": 4})
        await vms.call(None, session(), "workvm_exec", {"command": "sleep 600", "sync": "none", "wait_seconds": 0})
        unsaved_of(vms, monkeypatch, "changed_files")
        world.fail |= {"stop"} if ends else {"stop", "halt"}
        vm = await records.get(vms.deps.db, created["workvm_id"])
        assert vm is not None
        return await vms.stop(vm, reason="session_paused"), len(vms.runs), len(vms.lost_jobs)

    assert world.run(body) == ((True, 0, 1) if ends else (False, 1, 0))  # the job of one that goes on goes on
    assert rows(world)[0]["state"] == ("stopped" if ends else "running")
    assert not any(operation == "delete" for operation, _ in world.calls)


def test_a_failed_start_that_cannot_be_ended_is_never_called_stopped(world: World) -> None:
    """Neither the stop nor the end by force is confirmed after a failed start: a `stopped` row would hide a VM that
    may run from the boundary guard. It is `stopping`, and the guard ends it once the boundary fails."""

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        created = await vms.request(session(), {"cpus": 4})
        vm = await records.get(vms.deps.db, created["workvm_id"])
        assert vm is not None
        await vms.stop(vm, reason="session_paused")

        async def unready(_vm: Any) -> None:
            raise WorkVmError("workvm_not_ready")

        vms._wait_ready = unready  # type: ignore[method-assign,assignment]
        world.fail = {"stop", "halt"}
        with pytest.raises(OperationFailed) as refused:
            await vms._resume(vm)
        state = rows(world)[0]["state"], world.instances[vm.lima_name]
        world.boundary, world.fail = False, set()
        return refused.value.message, state, await vms.guard_pass() == [vm.id], rows(world)[0]["state"]

    assert world.run(body) == (START_KEPT, ("stopping", "Running"), True, "stopped")


async def stopped_vm(vms: WorkVms) -> WorkVm:
    created = await vms.request(session(), {"cpus": 4})
    vm = await records.get(vms.deps.db, created["workvm_id"])
    assert vm is not None
    await vms.stop(vm, reason="session_paused")
    return vm


@pytest.mark.parametrize("status", ["Running", "Broken"])
def test_the_instance_of_a_stopped_vm_that_runs_after_all_is_ended_at_once(world: World, status: str) -> None:
    """Review of #3112: its slot may be held by another VM since, and only one VM per slot is in a state that holds it
    (`workvm_slot_held`), so its row takes no other state; while its end fails the next pass tries again. `Broken`
    says that one of Lima's two processes is gone, not that the VM is."""
    live_session(world, SESSION)  # else the pass releases the VM of a session that ended

    async def body(vms: WorkVms) -> None:
        vm = await stopped_vm(vms)
        with psycopg.connect(world.dsn, autocommit=True) as conn:
            other = await vms.obtain(session(CHILD), scope="run", cpus=4)
            conn.execute("UPDATE runner.workvm SET slot = %s WHERE id = %s", (vm.slot, other.id))
        world.slot_of[other.lima_name] = vm.slot
        world.instances[vm.lima_name], world.fail = status, {"halt"}
        await vms.slot_pass()
        assert world.instances == {vm.lima_name: status, other.lima_name: "Running"}
        world.fail = set()
        await vms.slot_pass()
        assert world.instances == {vm.lima_name: "Stopped", other.lima_name: "Running"}

    world.run(body)
    assert {row["scope"]: row["state"] for row in rows(world)} == {"task": "stopped", "run": "running"}
    assert not [line for line in world.logs if "step_failed" in line]


def test_a_broken_instance_is_stopped_only_once_its_end_is_confirmed(world: World) -> None:
    """Review of #3112: `Broken` counted as ended, so a VM that may still run became `stopped`, which the boundary
    guard skips and which gives its slot and RAM to others."""

    async def body(vms: WorkVms) -> list[str]:
        created = await vms.request(session(), {"cpus": 4})
        [name] = world.instances
        world.instances[name], world.fail = "Broken", {"halt"}
        found = []
        for step in range(3):
            if step == 2:
                world.fail = set()
            await vms.slot_pass()
            found.append(rows(world)[0]["state"])
        assert world.instances[name] == "Stopped"
        assert created["workvm_id"] == str(rows(world)[0]["id"])
        return found

    assert world.run(body) == ["stopping", "stopping", "stopped"]


def test_a_failed_start_out_of_sight_stays_with_the_guard_until_its_end_is_confirmed(world: World) -> None:
    """Review of #3112: the volume of the slot homes goes away during a start, so neither stop is confirmed and Lima
    names no instance. Its process may go on, so the row is `stopping`, not `stopped`; once the volume is back the slot
    pass finds what the VM does, and the session starts it again."""

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        vm = await stopped_vm(vms)
        name = vm.lima_name

        async def out_of_sight(_vm: Any) -> None:
            del world.instances[name]
            world.fail = {"stop", "halt"}
            raise LimaError("lima_failed", "start", returncode=1, detail="")

        ready, vms._wait_ready = vms._wait_ready, out_of_sight  # type: ignore[method-assign,assignment]
        with pytest.raises(OperationFailed):
            await vms._resume(vm)
        kept = rows(world)[0]["state"]
        vms._wait_ready = ready  # type: ignore[method-assign]
        world.instances[name], world.fail = "Stopped", set()
        await vms.slot_pass()
        settled = rows(world)[0]["state"]
        again = await vms._resume(vm)
        return kept, settled, again is not None and again.state

    assert world.run(body) == ("stopping", "stopped", "running")


@pytest.mark.parametrize("saved", [False, True])
def test_the_cleanup_of_a_failed_start_leaves_a_newer_start_alone(world: World, saved: bool) -> None:
    """Review of #3112: the looks after a failed start hold no lock. Meanwhile the guard ends the VM, the boundary
    comes back and another call starts it again: the first cleanup stopped or deleted that newer start."""

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        vm = await stopped_vm(vms)
        if saved:
            vms.nothing_unsaved.add(vm.id)
        ready, held = vms._wait_ready, vms._resume_held

        async def unready(_vm: Any) -> None:
            raise WorkVmError("workvm_not_ready")

        async def meanwhile(*_args: Any, **_kwargs: Any) -> str | None:
            vms._resume_held = held  # type: ignore[method-assign]
            vms._wait_ready = ready  # type: ignore[method-assign]
            world.boundary = False
            await vms.guard_pass()
            world.boundary = True
            again = await vms._resume(vm)
            assert again is not None
            assert again.state == "running"
            return None

        vms._wait_ready = unready  # type: ignore[method-assign,assignment]
        vms._resume_held = meanwhile  # type: ignore[method-assign]
        with pytest.raises(OperationFailed):
            await vms._resume(vm)
        return rows(world)[0]["state"], world.instances[vm.lima_name]

    assert world.run(body) == ("running", "Running")


def test_a_vm_assigned_from_the_pool_while_the_guard_begins_ends_too(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #3112: the guard read the rows before the pool, so an entry that became a work VM between the two
    reads was in neither and ran on without the boundary."""
    world.settings = dataclasses.replace(world.settings, pool_size=1)
    listed = records.pool

    async def body(vms: WorkVms) -> tuple[list[str], str, list[str]]:
        assert await vms.pool_pass() == 1
        assigned: list[str] = []

        async def assigned_meanwhile(db: Any) -> Any:
            entries = await listed(db)
            if entries and not world.boundary:
                world.boundary = True
                assigned.append((await vms.obtain(session(), scope="run", cpus=4)).id)
                world.boundary = False
            return entries

        monkeypatch.setattr(records, "pool", assigned_meanwhile)
        world.boundary = False
        ended = await vms.guard_pass()
        return ended, rows(world)[0]["state"], assigned

    ended, state, assigned = world.run(body)
    assert any("pooled=1" in line for line in world.logs)
    assert (ended, state) == (assigned, "deleted")
    assert "Running" not in world.instances.values()


def test_a_guard_cancelled_while_it_ends_the_vms_ends_them_all(world: World) -> None:
    """Review 2 of #3112: the daemon stops while the guard waits for a VM's `sync`; the VMs end all the same, those the
    guard only began with too."""

    async def body(vms: WorkVms) -> list[str]:
        await vms.request(session(), {"cpus": 4})
        await vms.request(session(CHILD, task_id=TASK_B), {"cpus": 4})
        reached, go = asyncio.Event(), asyncio.Event()

        async def flushing(argv: Any, **_named: Any) -> ShellResult:
            assert list(argv) == ["sudo", "-n", "sync"]
            reached.set()
            await go.wait()
            return ShellResult(0, b"", False)

        vms.deps.shell_for = lambda _vm: flushing
        world.boundary = False
        guard = asyncio.create_task(vms.guard_pass())
        await reached.wait()
        guard.cancel()
        await asyncio.sleep(0)
        go.set()
        with pytest.raises(asyncio.CancelledError):
            await guard
        return sorted(world.instances.values())

    assert world.run(body) == ["Stopped", "Stopped"]
    assert [row["state"] for row in rows(world)] == ["stopped", "stopped"]


def test_the_stop_of_the_daemon_never_cuts_a_guard_off_before_the_vms_end(world: World) -> None:
    """Review 2 of #3112: the end of the daemon cancels every task that is left, also those the guard shields; with a
    `sync` that hangs, the cancel came before `limactl stop -f` and the guest ran on without the boundary."""

    async def body(vms: WorkVms) -> list[str]:
        await vms.request(session(), {"cpus": 4})
        await vms.request(session(CHILD, task_id=TASK_B), {"cpus": 4})
        reached = asyncio.Event()

        async def hanging(argv: Any, **_named: Any) -> ShellResult:
            assert list(argv) == ["sudo", "-n", "sync"]
            reached.set()
            await asyncio.Event().wait()
            return ShellResult(0, b"", False)

        vms.deps.shell_for = lambda _vm: hanging
        world.boundary = False
        before = asyncio.all_tasks()
        guard = asyncio.create_task(vms.guard_pass())
        await reached.wait()
        await lifecycle._finish_stray_tasks(0.5, before, teardown=0.01)
        await drain()
        assert guard.cancelled()
        return sorted(world.instances.values())

    assert world.run(body) == ["Stopped", "Stopped"]
    assert sum("boundary_cut_off" in line for line in world.logs) == 2


@pytest.mark.parametrize("unread", ["pool", "live"])
def test_a_failed_read_of_the_guard_leaves_no_vm_running(
    world: World, monkeypatch: pytest.MonkeyPatch, unread: str
) -> None:
    """Review 2 of #3112: when the live rows could not be read, the entries already taken out of the pool ran on without
    the boundary and without a record. Review 2 of #3189: the VMs of the failed read end too, by what Lima lists."""
    world.settings = dataclasses.replace(world.settings, pool_size=1)

    async def body(vms: WorkVms) -> list[str]:
        await vms.request(session(), {"cpus": 4})
        assert await vms.pool_pass() == 1
        assert list(world.instances.values()) == ["Running", "Running"]

        async def failing(*_args: Any) -> Any:
            raise psycopg.OperationalError

        world.boundary = False
        with monkeypatch.context() as patched:
            patched.setattr(records, unread, failing)
            with pytest.raises(psycopg.OperationalError):
                await vms.guard_pass()
        return [name for name, state in world.instances.items() if state == "Running"]

    assert world.run(body) == []


def test_a_pool_entry_the_guard_cannot_take_out_ends_too(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #3189: its removal failed, so the entry was in neither list and its VM ran on."""
    world.settings = dataclasses.replace(world.settings, pool_size=1)

    async def body(vms: WorkVms) -> list[str]:
        assert await vms.pool_pass() == 1

        async def failing(*_args: Any) -> bool:
            raise psycopg.OperationalError

        world.boundary = False
        with monkeypatch.context() as patched:
            patched.setattr(records, "pool_remove", failing)
            await vms.guard_pass()
        return list(world.instances.values())

    assert world.run(body) == ["Stopped"]


@pytest.mark.parametrize("known", [True, False])
def test_the_guard_ends_a_vm_left_by_a_failed_deletion(world: World, known: bool) -> None:
    """Review 1 of #3189: the guard read the rows of live VMs alone. A `deleting` VM that Lima would neither delete nor
    end, and an instance without a row, were in no later round."""

    async def body(vms: WorkVms) -> list[str]:
        created = await vms.obtain(session(), scope="run", cpus=4)
        world.boundary = False
        world.fail |= {"delete", "halt"}
        await vms.guard_pass()
        assert (rows(world)[0]["state"], world.instances[created.lima_name]) == ("deleting", "Running")
        if not known:
            await records.update(vms.deps.db, created.id, state="deleted")
        world.fail.discard("halt")
        await vms.guard_pass()
        return list(world.instances.values())

    assert world.run(body) == ["Stopped"]


def test_a_new_vm_ended_during_its_start_never_counts_as_running(world: World) -> None:
    """Review 1 of #3189: the start set the row of a VM the guard had deleted meanwhile back to `running`."""

    async def body(vms: WorkVms) -> str:
        ready = vms._wait_ready

        async def ended_meanwhile(vm: Any) -> None:
            await ready(vm)
            world.boundary = False
            await vms.guard_pass()
            world.boundary = True

        vms._wait_ready = ended_meanwhile  # type: ignore[method-assign]
        with pytest.raises(OperationFailed) as refused:
            await vms.obtain(session(), scope="run", cpus=4)
        return refused.value.code

    assert world.run(body) == "workvm_unavailable"
    assert [row["state"] for row in rows(world)] == ["deleted"]
    assert not world.instances


@pytest.mark.parametrize("comes_up", [False, True])
def test_a_start_left_in_its_thread_never_outlives_the_guard(world: World, comes_up: bool) -> None:
    """Review 2 of #3189: the stop of the daemon cancels the start of a stopped VM and gives its lock free, while
    `limactl start` goes on in its thread. The guard then ended the VM with success, and the thread brought it up again
    without the boundary."""
    begun, go = threading.Event(), threading.Event()
    name, state = "", {"status": "Stopped"}

    def limactl(argv: Sequence[str], _timeout: float) -> subprocess.CompletedProcess[str]:
        out = ""
        if argv[0] == "list":
            item = {"name": name, "status": state["status"], "dir": "/x", "cpus": 4, "memory": 0, "disk": 0}
            out = json.dumps(item) + "\n"
            if not comes_up and not begun.is_set():  # the start waits before its attempt
                begun.set()
                go.wait(5)
        elif argv[0] == "start":
            if comes_up:  # the attempt is under way
                begun.set()
                go.wait(5)
            state["status"] = "Running"
        elif argv[0] == "stop":
            state["status"] = "Stopped"
        return subprocess.CompletedProcess(list(argv), 0, out, "")

    async def body(vms: WorkVms) -> str:
        nonlocal name
        vm = await stopped_vm(vms)
        name = vm.lima_name
        home: Any = Lima(limactl, prefix="wp-t-")
        vms.deps.lima_for = lambda _slot: home
        before = asyncio.all_tasks()
        resuming = asyncio.create_task(vms._resume(vm))
        await asyncio.to_thread(begun.wait, 5)
        await lifecycle._finish_stray_tasks(0.5, before)
        assert resuming.cancelled()
        assert not vms._lock(vm.id).locked()
        world.boundary = False
        await vms.guard_pass()
        assert state["status"] == "Stopped"
        go.set()
        await drain()
        return state["status"]

    assert world.run(body) == "Stopped"


def test_a_vm_whose_ending_fails_loses_its_processes_all_the_same(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The store refuses the row while the guard ends the VM: its processes end anyway, and its disk stays."""

    async def body(vms: WorkVms) -> list[str]:
        await vms.request(session(), {"cpus": 4})

        async def failing(*_args: Any, **_named: Any) -> Any:
            raise psycopg.OperationalError

        world.boundary = False
        with monkeypatch.context() as patched:
            patched.setattr(records, "update", failing)
            assert await vms.guard_pass() == []
        await drain()
        return list(world.instances.values())

    assert world.run(body) == ["Stopped"]


def test_a_vm_that_ended_is_not_ended_again_when_the_store_fails_after_it(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #3189: the store failed after `limactl stop -f`, and a second one, given over without the VM's lock,
    could meet the VM once it was started again."""
    halts: list[str] = []
    halt, update = FakeLima.halt, records.update

    def counted(lima: FakeLima, name: str) -> None:
        halts.append(name)
        halt(lima, name)

    async def failing(*args: Any, **named: Any) -> Any:
        if named.get("state") == "stopped":
            raise psycopg.OperationalError
        return await update(*args, **named)

    async def body(vms: WorkVms) -> tuple[list[str], str]:
        await vms.request(session(), {"cpus": 4})
        world.boundary = False
        with monkeypatch.context() as patched:
            patched.setattr(FakeLima, "halt", counted)
            patched.setattr(records, "update", failing)
            assert await vms.guard_pass() == []
            await drain()
        world.boundary = True
        await vms.slot_pass()
        return list(world.instances.values()), rows(world)[0]["state"]

    assert world.run(body) == (["Stopped"], "stopped")
    assert len(halts) == 1


def test_a_pool_entry_whose_deletion_fails_is_stopped(world: World) -> None:
    """Review 2 of #3189: `limactl delete` refused, the entry was out of the pool and its VM ran on."""
    world.settings = dataclasses.replace(world.settings, pool_size=1)

    async def body(vms: WorkVms) -> list[str]:
        assert await vms.pool_pass() == 1
        [entry] = await records.pool(vms.deps.db)
        world.boundary = False
        world.fail.add("delete")
        await vms.guard_pass()
        return [world.instances[entry.lima_name]]

    assert world.run(body) == ["Stopped"]


def test_a_refused_deletion_of_the_guard_stops_the_vm(world: World) -> None:
    """Review 1 of #3189: the guard deletes the VM of a test run; `limactl delete` refused and the VM ran on."""

    async def body(vms: WorkVms) -> list[str]:
        await vms.obtain(session(), scope="run", cpus=4)
        world.boundary = False
        world.fail.add("delete")
        assert await vms.guard_pass() == []
        return list(world.instances.values())

    assert world.run(body) == ["Stopped"]


def test_an_ending_cut_off_before_it_began_ends_the_vm(world: World) -> None:
    async def body(vms: WorkVms) -> list[str]:
        await vms.request(session(), {"cpus": 4})
        live = await records.live(vms.deps.db)
        before = asyncio.all_tasks()
        ending = asyncio.create_task(vms._guard_ends(live, [], [], []))
        await asyncio.sleep(0)
        await lifecycle._finish_stray_tasks(0.5, before)
        await drain()
        assert ending.cancelled()
        return list(world.instances.values())

    assert world.run(body) == ["Stopped"]


@pytest.mark.parametrize("unread", [False, True])
def test_the_guard_leaves_a_vm_alone_that_started_again_since_it_began(
    world: World, monkeypatch: pytest.MonkeyPatch, unread: bool
) -> None:
    """Review 2 of #3189: the VM stops, the boundary comes back and the session starts it again before the guard reaches
    it, by its row or, when the rows cannot be read, by Lima's listing: the end by name killed the newer run."""

    async def body(vms: WorkVms) -> tuple[str, str]:
        created = await vms.request(session(), {"cpus": 4})
        vm = await records.get(vms.deps.db, created["workvm_id"])
        assert vm is not None
        live, guard_ends, guard_rest = records.live, vms._guard_ends, vms._guard_rest

        async def again() -> None:
            monkeypatch.setattr(records, "live", live)
            await vms.stop(vm, reason="session_paused")
            world.boundary = True
            resumed = await vms._resume(vm)
            assert resumed is not None

        async def late_ends(*args: Any) -> None:
            await again()
            await guard_ends(*args)

        async def late_rest(named: Any, *, read: bool) -> None:
            await again()
            await guard_rest(named, read=read)

        async def failing(*_args: Any) -> Any:
            raise psycopg.OperationalError

        if unread:
            monkeypatch.setattr(records, "live", failing)
            vms._guard_rest = late_rest  # type: ignore[method-assign]
        else:
            vms._guard_ends = late_ends  # type: ignore[method-assign,assignment]
        world.boundary = False
        with contextlib.suppress(psycopg.OperationalError):
            await vms.guard_pass()
        return world.instances[vm.lima_name], rows(world)[0]["state"]

    assert world.run(body) == ("Running", "running")


def test_a_start_waits_for_an_end_by_force_under_way(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #3189: an end without the VM's lock, still in its thread, killed the start that followed it."""
    begun, go = threading.Event(), threading.Event()
    halt = FakeLima.halt

    def slow(lima: FakeLima, name: str) -> None:
        begun.set()
        go.wait(5)
        halt(lima, name)

    async def body(vms: WorkVms) -> tuple[bool, str]:
        vm = await stopped_vm(vms)
        with monkeypatch.context() as patched:
            patched.setattr(FakeLima, "halt", slow)
            ending = asyncio.create_task(vms._halt_ahead(vms.deps.lima_for(vm.slot), vm.lima_name))
            await asyncio.to_thread(begun.wait, 5)
            resuming = asyncio.create_task(vms._resume(vm))
            await asyncio.sleep(0.2)
            waits = not resuming.done() and world.instances[vm.lima_name] == "Stopped"
            go.set()
            await ending
        assert await resuming is not None
        return waits, world.instances[vm.lima_name]

    assert world.run(body) == (True, "Running")


def test_a_cancelled_recovery_keeps_the_lock_until_its_end_by_force_ended(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #3189: the cancelled request gave the lock free while `limactl stop -f` went on in its thread, and
    the next request's start met it."""
    begun, go = threading.Event(), threading.Event()
    halt = FakeLima.halt

    def slow(lima: FakeLima, name: str) -> None:
        begun.set()
        go.wait(5)
        halt(lima, name)

    async def body(vms: WorkVms) -> tuple[bool, str]:
        vm = await stopped_vm(vms)
        left = await records.update(vms.deps.db, vm.id, state="stopping")
        with monkeypatch.context() as patched:
            patched.setattr(FakeLima, "halt", slow)
            first = asyncio.create_task(vms._settled(left))
            await asyncio.to_thread(begun.wait, 5)
            first.cancel()
            await asyncio.sleep(0.05)
            held = vms._lock(vm.id).locked()
            go.set()
            with pytest.raises(asyncio.CancelledError):
                await first
        await vms.request(session(), {"cpus": 4})
        await drain()
        return held, world.instances[vm.lima_name]

    assert world.run(body) == (True, "Running")


@pytest.mark.parametrize("steps", [0, 1, 2, 3, 5, 8])
def test_a_guard_the_daemon_stops_at_any_step_leaves_no_vm_running(
    world: World, monkeypatch: pytest.MonkeyPatch, steps: int
) -> None:
    """Reviews 1 and 2 of #3189: the two endings had no teardown name, so the stop of the daemon cancelled them first -
    before either had begun, nothing was handed over, and the write of the page cache was always dropped."""
    flushed: list[bool] = []

    async def body(vms: WorkVms) -> list[str]:
        await vms.request(session(), {"cpus": 4})
        await vms.request(session(CHILD, task_id=TASK_B), {"cpus": 4})
        live = await records.live(vms.deps.db)
        begun = asyncio.Event()

        async def read(value: Any) -> Any:
            return value

        async def short(argv: Any, **_named: Any) -> ShellResult:
            assert list(argv) == ["sudo", "-n", "sync"]
            await asyncio.sleep(0.05)
            flushed.append(True)
            return ShellResult(0, b"", False)

        def named(*_args: Any) -> Any:
            begun.set()
            return read(live)

        vms.deps.shell_for = lambda _vm: short
        world.boundary = False
        before = asyncio.all_tasks()
        with monkeypatch.context() as patched:
            patched.setattr(records, "pool", lambda *_args: read([]))
            patched.setattr(records, "live", named)
            guard = asyncio.create_task(vms.guard_pass())
            await begun.wait()
            for _ in range(steps):
                await asyncio.sleep(0)
            await lifecycle._finish_stray_tasks(1.0, before, teardown=2.0)
        await drain()
        assert guard.done()
        return sorted(world.instances.values())

    assert world.run(body) == ["Stopped", "Stopped"]
    assert flushed == [True, True]


def test_a_vm_still_cloned_when_the_guard_runs_does_not_start(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #3189: with the rows unread, a clone Lima does not list as running was in no list, and it booted
    after the guard."""
    begun, go = threading.Event(), threading.Event()
    clone = FakeLima.clone

    def slow(lima: FakeLima, source: str, name: str, *, sets: Any = ()) -> None:
        clone(lima, source, name, sets=sets)
        begun.set()
        go.wait(5)

    async def body(vms: WorkVms) -> int:
        async def failing(*_args: Any) -> Any:
            raise psycopg.OperationalError

        monkeypatch.setattr(FakeLima, "clone", slow)
        starting = asyncio.create_task(vms.obtain(session(), scope="run", cpus=4))
        await asyncio.to_thread(begun.wait, 5)
        world.boundary = False
        with monkeypatch.context() as patched:
            patched.setattr(records, "live", failing)
            with pytest.raises(psycopg.OperationalError):
                await vms.guard_pass()
        world.boundary = True
        go.set()
        with pytest.raises(OperationFailed):
            await starting
        return len(world.instances)

    assert world.run(body) == 0


@pytest.mark.parametrize("why", ["boundary", "deleted"])
def test_a_new_vm_is_looked_at_again_right_before_its_clone(world: World, why: str) -> None:
    """Review 1 of #3189: the boundary was looked at only before the queue, and a VM the guard deleted between its row
    and its clone booted without one."""

    async def body(vms: WorkVms) -> str:
        boot = vms._boot

        async def after(vm: WorkVm, phases: Any) -> WorkVm:
            world.boundary = False
            if why == "deleted":
                await vms.guard_pass()
                world.boundary = True
            return await boot(vm, phases)

        vms._boot = after  # type: ignore[method-assign]
        with pytest.raises(OperationFailed) as refused:
            await vms.obtain(session(), scope="run", cpus=4)
        return refused.value.code

    assert world.run(body) == ("workvm_unavailable" if why == "boundary" else "upstream_error")
    assert not [name for name, _ in world.calls if name in ("clone", "start")]


def test_a_start_that_hangs_is_ended_before_it_gives_its_lock_free(world: World) -> None:
    """Review 1 of #3189: the guard waited for the lock the start held, up to half an hour, while the VM ran on."""

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        vm = await stopped_vm(vms)
        up, go = asyncio.Event(), asyncio.Event()

        async def hanging(_vm: Any) -> None:
            up.set()
            await go.wait()
            raise WorkVmError("workvm_not_ready")

        vms._wait_ready = hanging  # type: ignore[method-assign,assignment]
        resuming = asyncio.create_task(vms._resume(vm))
        await up.wait()
        assert world.instances[vm.lima_name] == "Running"
        world.boundary = False
        guard = asyncio.create_task(vms.guard_pass())
        for _ in range(100):
            if world.instances[vm.lima_name] == "Stopped":
                break
            await asyncio.sleep(0.02)
        ended = world.instances[vm.lima_name], vms._lock(vm.id).locked(), guard.done()
        go.set()
        with pytest.raises(OperationFailed):
            await resuming
        await guard
        return *ended, rows(world)[0]["state"]

    assert world.run(body) == ("Stopped", True, False, "stopped")


def test_a_stop_the_guard_cuts_short_keeps_a_vm_without_unsaved_files(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #3189: Lima's stop failed because the guard ended the VM under it, and the VM was deleted with its
    disk like one that cannot be stopped."""
    monkeypatch.setattr(manager, "FLUSH_SECONDS", 0.1)
    begun, halted = threading.Event(), threading.Event()
    halt = FakeLima.halt

    def cut_short(_lima: FakeLima, _name: str) -> None:
        begun.set()
        halted.wait(10)
        raise LimaError("lima_failed", "stop", returncode=1)

    def ending(lima: FakeLima, name: str) -> None:
        halt(lima, name)
        halted.set()

    async def body(vms: WorkVms) -> str:
        await vms.request(session(), {"cpus": 4})
        [vm] = await records.live(vms.deps.db)
        unsaved_of(vms, monkeypatch, None)
        monkeypatch.setattr(FakeLima, "stop", cut_short)
        monkeypatch.setattr(FakeLima, "halt", ending)
        stopping = asyncio.create_task(vms.stop(vm, reason="session_paused"))
        await asyncio.to_thread(begun.wait, 10)
        world.boundary = False
        await vms.guard_pass()
        assert await stopping
        return world.instances[vm.lima_name]

    assert world.run(body) == "Stopped"
    assert rows(world)[0]["state"] == "stopped"
    assert not any(operation == "delete" for operation, _ in world.calls)


def test_the_guard_ends_its_round_while_a_vm_it_ended_keeps_its_lock(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #3189: a call that hung after the forced end held the round, and no other round looked at the
    boundary."""
    monkeypatch.setattr(manager, "HELD_SECONDS", 0.1)
    monkeypatch.setattr(manager, "FLUSH_SECONDS", 0.1)

    async def body(vms: WorkVms) -> list[str]:
        await vms.request(session(), {"cpus": 4})
        [vm] = await records.live(vms.deps.db)
        world.boundary = False
        async with vms._lock(vm.id), asyncio.timeout(10):
            await vms.guard_pass()
        return list(world.instances.values())

    assert world.run(body) == ["Stopped"]


def test_the_guard_leaves_a_pool_entry_alone_that_was_made_since_it_began(world: World) -> None:
    """Review 2 of #3189: an entry added after the boundary came back was taken out and deleted."""
    world.settings = dataclasses.replace(world.settings, pool_size=1)

    async def body(vms: WorkVms) -> int:
        assert await vms.pool_pass() == 1
        [entry] = await records.pool(vms.deps.db)
        vms.started_since = {entry.lima_name}
        taken: list[Any] = []
        await vms._take_pool(taken)
        assert taken == []
        return len(await records.pool(vms.deps.db))

    assert world.run(body) == 1


@pytest.mark.parametrize("silent", [False, True])
def test_a_vm_in_the_middle_of_its_stop_writes_its_page_cache_before_its_end(world: World, silent: bool) -> None:
    """Review 1 of #3189: the guard ended a VM whose stop still looked through it at once, and what the guest had
    written in the last seconds never reached its disk. One that does not answer is not asked."""

    async def body(vms: WorkVms) -> tuple[list[str], str]:
        created = await vms.request(session(), {"cpus": 4})
        vm = await records.get(vms.deps.db, created["workvm_id"])
        assert vm is not None
        looking, go = asyncio.Event(), asyncio.Event()
        steps: list[str] = []

        async def held(_vm: Any) -> str | None:
            looking.set()
            await go.wait()
            return "changed_files"

        async def shell(argv: Any, **_named: Any) -> ShellResult:
            steps.append(f"{argv[-1]} {world.instances[vm.lima_name]}")
            return ShellResult(0, b"", False)

        vms._unsaved = held  # type: ignore[method-assign,assignment]
        vms.deps.shell_for = lambda _vm: shell
        stopping = asyncio.create_task(vms.stop(vm, reason="session_paused"))
        await looking.wait()
        assert (rows(world)[0]["state"], vms._lock(vm.id).locked()) == ("stopping", True)
        if silent:
            vms.silent[vm.id] = vms.deps.now()
        world.boundary = False
        guard = asyncio.create_task(vms.guard_pass())
        for _ in range(300):
            if world.instances[vm.lima_name] == "Stopped":
                break
            await asyncio.sleep(0.02)
        assert (world.instances[vm.lima_name], stopping.done()) == ("Stopped", False)
        go.set()
        await stopping
        await guard
        return steps, rows(world)[0]["state"]

    assert world.run(body) == ([] if silent else ["sync Running"], "stopped")


@pytest.mark.parametrize("saved", [False, True])
@pytest.mark.parametrize("during", ["start", "looks"])
def test_a_start_the_guard_ends_is_no_failed_start(world: World, saved: bool, during: str) -> None:
    """Reviews 1 and 2 of #3189: a VM with nothing unsaved was deleted, and any other refused as one that does not
    start, although the guard had ended it."""

    async def body(vms: WorkVms) -> tuple[str | None, str, str]:
        vm = await stopped_vm(vms)
        if saved:
            vms.nothing_unsaved.add(vm.id)
        else:
            vms.nothing_unsaved.discard(vm.id)
        looks = vms._resume_held

        async def guarded() -> None:
            world.boundary = False
            guard = asyncio.create_task(vms.guard_pass())
            while world.instances[vm.lima_name] != "Stopped":
                await asyncio.sleep(0.01)
            if during == "looks":
                await guard
            world.boundary = True

        async def unready(_vm: Any) -> None:
            if during == "start":
                await guarded()
            raise WorkVmError("workvm_not_ready")

        async def looked(*args: Any, **named: Any) -> str | None:
            if during == "looks":
                await guarded()
            return await looks(*args, **named)

        vms._wait_ready = unready  # type: ignore[method-assign,assignment]
        vms._resume_held = looked  # type: ignore[method-assign]
        with pytest.raises(OperationFailed) as refused:
            await vms._resume(vm)
        await drain()
        return refused.value.message, rows(world)[0]["state"], world.instances[vm.lima_name]

    assert world.run(body) == (NO_BOUNDARY_STOPPED, "stopped", "Stopped")
    assert any("resume_kept" in line and "cause=boundary" in line for line in world.logs)


@pytest.mark.parametrize("since", ["before", "while-it-waits"])
def test_the_guard_waits_for_no_start_asked_for_since_it_began(world: World, since: str) -> None:
    """Review 1 of #3189: the guard waited for the lock such a start holds, up to half an hour, and no further round
    looked at the boundary meanwhile."""

    async def body(vms: WorkVms) -> bool:
        await vms.request(session(), {"cpus": 4})
        [vm] = await records.live(vms.deps.db)
        vms.started_since = {vm.lima_name} if since == "before" else set()
        async with vms._lock(vm.id):
            ending = asyncio.create_task(vms._cut(vm, {}))
            if since == "while-it-waits":
                while world.instances[vm.lima_name] != "Stopped":
                    await asyncio.sleep(0.01)
                vms.started_since.add(vm.lima_name)
                world.instances[vm.lima_name] = "Running"
            assert await asyncio.wait_for(ending, 10) is False
        return world.instances[vm.lima_name] == "Running" and rows(world)[0]["state"] == "running"

    assert world.run(body)


def test_an_ending_cut_off_leaves_a_vm_started_since_alone(world: World) -> None:
    """Review 1 of #3189: the stop of the daemon handed over the end of a VM that had started again."""

    async def body(vms: WorkVms) -> tuple[list[str], bool]:
        await vms.request(session(), {"cpus": 4})
        [vm] = await records.live(vms.deps.db)
        left: dict[str, Any] = {vm.lima_name: vm}
        vms.started_since = {vm.lima_name}
        vms._cut_off(left, vm.lima_name)
        await drain()
        return list(world.instances.values()), bool(left)

    assert world.run(body) == (["Running"], False)


def test_the_guard_ends_a_vm_whose_deletion_failed_meanwhile(world: World) -> None:
    """Review 1 of #3189: it was named among the live VMs, so Lima's list skipped it, and its row was live no more."""

    async def body(vms: WorkVms) -> tuple[bool, list[str]]:
        await vms.request(session(), {"cpus": 4})
        [vm] = await records.live(vms.deps.db)
        await records.update(vms.deps.db, vm.id, state="deleting")
        return await vms._cut(vm, {}), list(world.instances.values())

    assert world.run(body) == (False, ["Stopped"])
    assert rows(world)[0]["state"] == "deleting"


@pytest.mark.parametrize("held", ["LOCK TABLE runner.workvm_pool", "LOCK TABLE runner.workvm", "row"])
@pytest.mark.parametrize("scope", ["session", "run"])
def test_a_store_that_hangs_holds_no_end_of_the_guard_up(
    world: World, monkeypatch: pytest.MonkeyPatch, held: str, scope: str
) -> None:
    """Review 1 of #3189: a statement that failed led on to the forced end, one that hung kept the VM running."""
    monkeypatch.setattr(manager, "STORE_SECONDS", 0.2)

    async def body(vms: WorkVms) -> str:
        vm = await vms.obtain(session(), scope=scope, cpus=4)
        [name] = world.instances
        async with await psycopg.AsyncConnection.connect(world.dsn) as other:
            if held == "row":
                await other.execute("SELECT 1 FROM runner.workvm WHERE id = %s FOR UPDATE", (vm.id,))
            else:
                await other.execute(f"{held} IN ACCESS EXCLUSIVE MODE")
            world.boundary = False
            guard = asyncio.create_task(vms.guard_pass())
            async with asyncio.timeout(10):
                while world.instances.get(name) == "Running":
                    await asyncio.sleep(0.01)
            ended = world.instances.get(name, "Stopped")  # a VM the guard deleted already has ended as well
            await other.rollback()
        with contextlib.suppress(TimeoutError):
            await guard
        return ended

    assert world.run(body) == "Stopped"


@pytest.mark.parametrize("listed", [True, False])
def test_rows_that_come_late_still_name_the_vms_the_guard_ends(
    world: World, monkeypatch: pytest.MonkeyPatch, listed: bool
) -> None:
    """Review 2 of #3224: a store that was only slow was not waited for. A VM Lima could not list ran on without the
    boundary, and one it listed was ended without its page cache."""
    monkeypatch.setattr(manager, "STORE_SECONDS", 0.05)
    monkeypatch.setattr(manager, "END_AGAIN_SECONDS", 0.05)
    monkeypatch.setattr(manager, "HELD_SECONDS", 2.0)
    live = records.live

    async def late(db: Any, *states: str) -> list[WorkVm]:
        if "running" in states:
            await asyncio.sleep(0.5)
        return await live(db, *states)

    async def body(vms: WorkVms) -> bool:
        await vms.request(session(), {"cpus": 4})
        [vm] = await records.live(vms.deps.db)
        record_syncs(world, vms)
        world.boundary = False
        if not listed:
            world.fail_list = {vm.slot}
        monkeypatch.setattr(records, "live", late)
        return await vms.guard_pass() == [vm.id]

    assert world.run(body)
    ends = [name for name, _ in world.calls if name in ("sync", "halt")]
    assert ends[:2] == ["sync", "halt"]
    assert list(world.instances.values()) == ["Stopped"]
    assert rows(world)[0]["state"] == "stopped"


@pytest.mark.parametrize("found", ["getting ready", "coming up"])
def test_an_old_row_deletes_no_vm_that_came_up_since(world: World, monkeypatch: pytest.MonkeyPatch, found: str) -> None:
    """Review 2 of #3254: the store read a new VM as `starting` and answered only once its session worked in it, and
    the guard deleted it as one that never ran. One that becomes ready after the guard began is refused; one on its way
    to `running` then stays with its disk."""
    monkeypatch.setattr(manager, "STORE_SECONDS", 0.05)
    live, update = records.live, records.update
    seen = {name: asyncio.Event() for name in ("begun", "read", "up")}

    async def late(db: Any, *states: str) -> list[WorkVm]:
        rows_then = await live(db, *states)
        reader = asyncio.current_task()
        if reader is not None and reader.get_name().endswith("guard rows"):  # the request reads rows as well
            seen["read"].set()
            await seen["up"].wait()
        return rows_then

    async def coming_up(*args: Any, **named: Any) -> WorkVm | None:
        if found == "coming up" and named.get("state") == "running":
            seen["begun"].set()
            await seen["read"].wait()
        return await update(*args, **named)

    async def body(vms: WorkVms) -> str:
        ready = vms._wait_ready

        async def becoming(vm: WorkVm) -> None:
            if found == "getting ready":
                seen["begun"].set()
                await seen["read"].wait()
            await ready(vm)

        async def answered() -> str:
            try:
                await vms.request(session(), {"cpus": 4})
            except OperationFailed as refused:
                return refused.code
            finally:
                seen["up"].set()
            return "up"

        vms._wait_ready = becoming  # type: ignore[method-assign]
        record_syncs(world, vms)
        monkeypatch.setattr(records, "live", late)
        monkeypatch.setattr(records, "update", coming_up)
        request = asyncio.create_task(answered())
        async with asyncio.timeout(20):
            await seen["begun"].wait()
            world.fail_list = set(range(world.settings.slots))
            world.boundary = False
            await vms.guard_pass()
            return await request

    answer = world.run(body)
    ends = [name for name, _ in world.calls if name in ("sync", "halt")]
    if found == "coming up":
        assert (answer, rows(world)[0]["state"], ends) == ("up", "stopped", ["sync", "halt"])
        assert list(world.instances.values()) == ["Stopped"]
    else:
        assert (answer, rows(world)[0]["state"]) == ("workvm_unavailable", "deleted")
        assert not world.instances


def test_a_slot_lima_lists_only_later_ends_while_the_store_hangs(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #3224: neither the store nor Lima named the VM, and the round was over."""
    monkeypatch.setattr(manager, "STORE_SECONDS", 0.05)
    monkeypatch.setattr(manager, "END_AGAIN_SECONDS", 0.05)
    monkeypatch.setattr(manager, "HELD_SECONDS", 2.0)

    async def hanging(*_args: Any) -> list[WorkVm]:
        await asyncio.Event().wait()
        return []

    async def body(vms: WorkVms) -> None:
        await vms.request(session(), {"cpus": 4})
        [vm] = await records.live(vms.deps.db)
        record_syncs(world, vms)
        world.boundary = False
        world.fail_list = {vm.slot}
        monkeypatch.setattr(records, "live", hanging)
        guard = asyncio.create_task(vms.guard_pass())
        await asyncio.sleep(0.3)
        assert world.instances[vm.lima_name] == "Running"
        world.fail_list = set()
        with contextlib.suppress(TimeoutError):
            await guard

    world.run(body)
    assert list(world.instances.values()) == ["Stopped"]
    assert [name for name, _ in world.calls if name in ("sync", "halt")] == ["sync", "halt"]


@pytest.mark.parametrize("refused", [0, 1])
def test_a_deletion_that_waits_holds_neither_the_end_nor_the_round_up(
    world: World, monkeypatch: pytest.MonkeyPatch, refused: int
) -> None:
    """Review 1 of #3224: the guard waited for the deletion without a limit, and tried an end Lima had refused again
    only after it."""
    monkeypatch.setattr(manager, "END_AGAIN_SECONDS", 0.05)
    monkeypatch.setattr(manager, "HELD_SECONDS", 0.5)
    halt = FakeLima.halt
    tries: list[str] = []

    def refusing(lima: FakeLima, name: str) -> None:
        tries.append(name)
        if len(tries) <= refused:
            raise LimaError("lima_failed", "stop", returncode=1)
        halt(lima, name)

    async def body(vms: WorkVms) -> None:
        vm = await vms.obtain(session(), scope="run", cpus=4)
        monkeypatch.setattr(FakeLima, "halt", refusing)
        world.boundary = False
        async with vms._lock(vm.id), asyncio.timeout(10):
            assert await vms.guard_pass() == []
            assert world.instances[vm.lima_name] == "Stopped"
            deletion = vms.guard_deletions[vm.id]
            assert await vms.guard_pass() == []
            assert vms.guard_deletions[vm.id] is deletion  # one deletion, however many rounds
        assert await deletion
        assert not vms.guard_deletions

    world.run(body)
    assert not world.instances
    assert rows(world)[0]["state"] == "deleted"


@pytest.mark.parametrize("hangs", [0, 1, None])
def test_an_end_that_hangs_holds_no_round_up(world: World, monkeypatch: pytest.MonkeyPatch, hangs: int | None) -> None:
    """Review 2 of #3254: an end begun shortly before the round's limit, or repeated after it, held the round for as
    long as `limactl` took. `hangs`: which end hangs, the ones before are refused; None: the first one is confirmed,
    and no other follows."""
    monkeypatch.setattr(manager, "END_AGAIN_SECONDS", 0.05)
    monkeypatch.setattr(manager, "HELD_SECONDS", 0.5)
    halt = FakeLima.halt
    tries: list[str] = []
    released = threading.Event()

    def hanging(lima: FakeLima, name: str) -> None:
        tries.append(name)
        if hangs is not None:
            if len(tries) <= hangs:
                raise LimaError("lima_failed", "stop", returncode=1)
            released.wait(20)
        halt(lima, name)

    async def body(vms: WorkVms) -> None:
        vm = await vms.obtain(session(), scope="run", cpus=4)
        monkeypatch.setattr(FakeLima, "halt", hanging)
        world.boundary = False
        async with vms._lock(vm.id), asyncio.timeout(10):
            assert await vms.guard_pass() == []
            assert await vms.guard_pass() == []  # takes up the end that still hangs, and begins no second one
            assert len(tries) == (2 if hangs is None else hangs + 1)
            released.set()
            while vms.guard_ends:
                await asyncio.sleep(0.01)
            assert world.instances[vm.lima_name] == "Stopped"
        assert await vms.guard_deletions[vm.id]

    world.run(body)
    assert not world.instances


def test_the_guard_does_not_ask_a_vm_it_ended_for_its_jobs(world: World) -> None:
    """Review 1 of #3224: the deletion asked the VM it had ended before for each job."""
    asked: list[bool] = []

    async def settled(_vm: WorkVm, *, ended: Any, ask: bool = True) -> None:
        asked.append(ask)

    async def body(vms: WorkVms) -> None:
        await vms.obtain(session(), scope="run", cpus=4)
        vms._settle_runs = settled  # type: ignore[method-assign,assignment]
        world.boundary = False
        assert len(await vms.guard_pass()) == 1

    world.run(body)
    assert asked == [False]


def test_a_last_update_that_hangs_ends_with_the_round(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #3224: the update to `stopped` had no limit. The VM stays `stopping`, and the next round goes on."""
    monkeypatch.setattr(manager, "STORE_SECONDS", 0.1)
    update = records.update

    async def hanging(*args: Any, **named: Any) -> WorkVm | None:
        if named.get("state") == "stopped":
            await asyncio.Event().wait()
        return await update(*args, **named)

    async def body(vms: WorkVms) -> tuple[list[str], str, int]:
        await vms.request(session(), {"cpus": 4})
        world.boundary = False
        with monkeypatch.context() as patched:
            patched.setattr(records, "update", hanging)
            async with asyncio.timeout(10):
                first = await vms.guard_pass()
        state = rows(world)[0]["state"]
        return first, state, len(await vms.guard_pass())

    assert world.run(body) == ([], "stopping", 1)
    assert rows(world)[0]["state"] == "stopped"


def test_an_alarm_that_hangs_holds_no_end_of_the_guard_up(world: World) -> None:
    """Review 1 of #3254: the look that finds the boundary lost waited for the alarm's audit row, so the guard never
    began while the store hung."""
    lines: list[str] = []

    async def hanging(_problems: Sequence[str]) -> None:
        await asyncio.Event().wait()

    def refused(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(argv), 1, "", "")

    async def body(vms: WorkVms) -> list[str]:
        await vms.request(session(), {"cpus": 4})
        config = SimpleNamespace(workvm_slots_self=False, test_mode=False)
        boundary = service.Boundary(config, [(0, "_agwvm0", 60100)], refused, log=lines.append, alert=hanging)
        vms.deps.boundary_holds = boundary.holds
        async with asyncio.timeout(10):
            return await vms.guard_pass()

    assert len(world.run(body)) == 1
    assert list(world.instances.values()) == ["Stopped"]
    assert [line for line in lines if line.startswith("runner.alert workvm_boundary ")] == lines


def test_a_store_that_hangs_after_the_pool_was_read_holds_no_round_up(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #3254: after the deletion of a pool entry the round asked the store for the bases of its slot without
    a limit, so no later round looked at the boundary."""
    world.settings = dataclasses.replace(world.settings, pool_size=1)
    live = records.live

    async def hanging(db: Any, *states: str) -> list[WorkVm]:
        if not states:  # the read of `_end_bases`
            await asyncio.Event().wait()
        return await live(db, *states)

    async def body(vms: WorkVms) -> None:
        assert await vms.pool_pass() == 1
        world.boundary = False
        monkeypatch.setattr(records, "live", hanging)
        async with asyncio.timeout(10):
            await vms.guard_pass()

    world.run(body)
    assert not [name for name, state in world.instances.items() if state == "Running"]


@pytest.mark.parametrize("fails", ["pool", "pool_remove"])
def test_a_pool_entry_nobody_names_is_looked_for_again(
    world: World, monkeypatch: pytest.MonkeyPatch, fails: str
) -> None:
    """Review 1 of #3254: the live rows were read, the pool was not, and Lima could not list the slot: its VM ran on
    until the next round."""
    monkeypatch.setattr(manager, "END_AGAIN_SECONDS", 0.05)
    monkeypatch.setattr(manager, "HELD_SECONDS", 5.0)
    world.settings = dataclasses.replace(world.settings, pool_size=1)

    async def failing(*_args: Any) -> Any:
        raise psycopg.OperationalError

    async def body(vms: WorkVms) -> None:
        assert await vms.pool_pass() == 1
        [entry] = await records.pool(vms.deps.db)
        world.boundary = False
        world.fail_list = {entry.slot}
        monkeypatch.setattr(records, fails, failing)
        guard = asyncio.create_task(vms.guard_pass())
        await asyncio.sleep(0.3)
        assert world.instances[entry.lima_name] == "Running"
        world.fail_list = set()
        with contextlib.suppress(psycopg.OperationalError):
            await guard
        assert world.instances[entry.lima_name] == "Stopped"

    world.run(body)


def test_a_start_waits_for_every_end_by_force_under_way(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #3254: a second end took the mark of the first one, and its end freed the start of the VM while the
    first still ran."""
    first = threading.Event()
    calls: list[str] = []

    def halt(_lima: FakeLima, name: str) -> None:
        calls.append(name)
        if len(calls) == 1:
            first.wait(10)

    async def body(vms: WorkVms) -> None:
        monkeypatch.setattr(FakeLima, "halt", halt)
        lima = vms.deps.lima_for(0)
        slow = asyncio.create_task(vms._halt_ahead(lima, "vm"))
        while not calls:
            await asyncio.sleep(0.01)
        await vms._halt_ahead(lima, "vm")
        assert vms.ahead["vm"]
        first.set()
        await slow
        assert not vms.ahead

    world.run(body)


def test_a_stopped_vm_is_kept_while_the_boundary_does_not_hold(world: World) -> None:
    """Review 1 of #3254: the guard moves the keep time along, but the idle pass may come before its first round."""

    async def body(vms: WorkVms) -> tuple[list[str], int]:
        await vms.request(session(), {"cpus": 4})
        [vm] = await records.live(vms.deps.db, "running")
        await vms.stop(vm, reason="session_paused")
        world.now += timedelta(seconds=vms.deps.settings.keep_stopped_seconds)
        world.boundary = False
        kept = await vms.idle_pass()
        world.boundary = True
        return kept, len(await vms.idle_pass())

    assert world.run(body) == ([], 1)


async def expired(world: World, vms: WorkVms) -> WorkVm:
    """The VM of the session, stopped for its whole keep time."""
    await vms.request(session(), {"cpus": 4})
    [vm] = await records.live(vms.deps.db, "running")
    await vms.stop(vm, reason="session_paused")
    [vm] = await records.live(vms.deps.db, "stopped")
    world.now += timedelta(seconds=vms.deps.settings.keep_stopped_seconds)
    return vm


def kept_with_its_disk(world: World) -> str:
    """The state of the only VM, whose instance nothing deleted."""
    assert not any(name == "delete" for name, _ in world.calls)
    [row] = rows(world)
    return str(row["state"])


@pytest.mark.parametrize(
    ("event", "look", "state"),
    [
        ("renewed", 1, "stopped"),
        ("resumed", 1, "running"),
        ("stopped again", 1, "stopped"),
        ("renewed", 2, "stopped"),  # the second look at the boundary is the one under the VM's lock
        ("resumed", 2, "running"),
    ],
)
def test_the_idle_pass_deletes_an_expired_vm_only_as_it_still_is(
    world: World, event: str, look: int, state: str
) -> None:
    """Review 2 of #3254: the look at the boundary let the guard renew the keep time or a call start the VM again, and
    the pass deleted it by the row it had read before - with its files, even while it ran."""

    async def body(vms: WorkVms) -> list[str]:
        vm = await expired(world, vms)
        holds, looks = vms._boundary_holds, 0
        starts: list[asyncio.Task[WorkVm | None]] = []

        async def meanwhile() -> None:
            if event == "renewed":
                world.boundary = False
                await vms.guard_pass()
                world.boundary = True
                return
            starts.append(asyncio.create_task(vms._resume(vm)))
            if look == 1:
                await starts[0]
            while (await records.get(vms.deps.db, vm.id)).state == "stopped":  # type: ignore[union-attr]
                await asyncio.sleep(0.01)
            if event == "stopped again":
                [running] = await records.live(vms.deps.db, "running")
                await vms.stop(running, reason="session_paused")

        async def slow() -> bool:
            nonlocal looks
            looks += 1
            if looks == look:
                await meanwhile()
            return await holds()

        vms._boundary_holds = slow  # type: ignore[method-assign]
        changed = await vms.idle_pass()
        await asyncio.gather(*starts)
        return changed

    changed = world.run(body)
    assert kept_with_its_disk(world) == state
    assert changed == []


def test_a_keep_time_renewed_right_before_the_mark_keeps_the_vm(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard renews without any lock: the mark itself asks for the stop the pass had read."""

    async def body(vms: WorkVms) -> list[str]:
        vm = await expired(world, vms)
        get, looks = records.get, 0

        async def renewed_after(db: Any, workvm_id: str) -> WorkVm | None:
            nonlocal looks
            looks += 1
            found = await get(db, workvm_id)
            if looks == 2:  # the look right before the mark
                await records.update(db, vm.id, expect=("stopped",), stopped_at=world.now)
            return found

        monkeypatch.setattr(records, "get", renewed_after)
        changed = await vms.idle_pass()
        assert looks >= 2
        return changed

    changed = world.run(body)
    assert kept_with_its_disk(world) == "stopped"
    assert changed == []


@pytest.mark.parametrize("lost", ["the boundary", "the age"])
def test_the_second_look_under_the_lock_keeps_the_vm(world: World, lost: str) -> None:
    """Review 2 of #3330: the boundary fails, or the clock of the device moves back, after the first look of the pass;
    neither changes the row, and the VM goes once both are right again."""

    async def body(vms: WorkVms) -> tuple[list[str], list[str]]:
        vm = await expired(world, vms)
        looks = 0

        async def slow() -> bool:
            nonlocal looks
            looks += 1
            if looks == 1 and lost == "the age":
                world.now -= timedelta(minutes=5)
            return lost == "the age" or looks != 2

        vms._boundary_holds = slow  # type: ignore[method-assign]
        kept = await vms.idle_pass()
        assert looks == 2
        assert kept_with_its_disk(world) == "stopped"
        assert (await records.live(vms.deps.db, "stopped"))[0].stopped_at == vm.stopped_at
        world.now += timedelta(minutes=5)
        return kept, await vms.idle_pass()

    kept, later = world.run(body)
    assert (kept, len(later)) == ([], 1)


def test_a_call_that_comes_during_the_mark_gets_the_vm_with_its_files(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #3330: the call registered its start while the store marked the VM, and found it deleted."""

    async def body(vms: WorkVms) -> list[str]:
        vm = await expired(world, vms)
        claim = records.claim_stopped
        starts: list[asyncio.Task[WorkVm | None]] = []

        async def called(db: Any, marked: WorkVm, reason: str) -> bool:
            starts.append(asyncio.create_task(vms._resume(vm)))
            while not vms.resuming[vm.id]:
                await asyncio.sleep(0)
            return await claim(db, marked, reason)

        monkeypatch.setattr(records, "claim_stopped", called)
        changed = await vms.idle_pass()
        [resumed] = await asyncio.gather(*starts)
        assert resumed is not None
        assert resumed.id == vm.id
        return changed

    changed = world.run(body)
    assert kept_with_its_disk(world) == "running"
    assert changed == []
    assert rows(world)[0]["delete_reason"] is None


@pytest.mark.parametrize("lost", ["the age", "the boundary", "the boundary on the way back"])
def test_a_condition_lost_during_the_mark_keeps_the_vm(
    world: World, monkeypatch: pytest.MonkeyPatch, lost: str
) -> None:
    """Reviews of #3350: while the store marks the VM the clock of the device moves back, or a round of the network
    guard runs, which does not renew the keep time of a VM that is not `stopped`. The round may also run while the row
    goes back to `stopped`."""

    async def body(vms: WorkVms) -> tuple[list[str], list[str], list[str]]:
        vm = await expired(world, vms)
        claim, update = records.claim_stopped, records.update
        rounds = vms.guard_rounds
        renewed: list[bool] = []

        async def guarded() -> None:
            world.boundary = False
            await vms.guard_pass()
            world.boundary = True

        async def slow(db: Any, marked: WorkVm, reason: str) -> bool:
            done = await claim(db, marked, reason)
            if lost == "the boundary":
                await guarded()
            else:
                world.now -= timedelta(minutes=5)
            return done

        async def back(db: Any, workvm_id: str, **fields: Any) -> WorkVm | None:
            if fields.get("expect") == ("deleting",):
                renewed.append("stopped_at" in fields)
                if lost == "the boundary on the way back":
                    await guarded()
            return await update(db, workvm_id, **fields)

        with monkeypatch.context() as patched:
            patched.setattr(records, "claim_stopped", slow)
            patched.setattr(records, "update", back)
            kept = await vms.idle_pass()
        assert kept_with_its_disk(world) == "stopped"
        assert rows(world)[0]["delete_reason"] is None
        assert renewed == [lost == "the boundary"]  # a round known already is in the way back itself
        assert vms.guard_rounds == rounds + (lost != "the age")
        [stopped] = await records.live(vms.deps.db, "stopped")
        assert stopped.stopped_at == (vm.stopped_at if lost == "the age" else world.now)
        world.now += timedelta(minutes=5)
        soon = await vms.idle_pass()
        world.now += timedelta(seconds=vms.deps.settings.keep_stopped_seconds)
        return kept, soon, await vms.idle_pass()

    kept, soon, later = world.run(body)
    assert kept == []
    assert (len(soon), len(later)) == ((1, 0) if lost == "the age" else (0, 1))


def test_a_short_disk_takes_no_stopped_vm_while_the_boundary_does_not_hold(world: World) -> None:
    """Its session cannot fetch the files then (Review 1 of #3330)."""

    async def body(vms: WorkVms) -> tuple[bool, bool]:
        await expired(world, vms)
        world.boundary = False
        kept = await vms._drop_one_stopped()
        assert kept_with_its_disk(world) == "stopped"
        world.boundary = True
        return kept, await vms._drop_one_stopped()

    assert world.run(body) == (False, True)


def test_a_vm_started_again_while_the_disk_is_short_is_not_dropped(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same stale row in `_drop_one_stopped`: a call started the VM after the list of the stopped ones was read."""

    async def body(vms: WorkVms) -> bool:
        vm = await expired(world, vms)
        live = records.live

        async def started_after(db: Any, *states: str) -> list[WorkVm]:
            found = await live(db, *states)
            monkeypatch.setattr(records, "live", live)
            assert await vms._resume(vm) is not None
            return found

        monkeypatch.setattr(records, "live", started_after)
        return await vms._drop_one_stopped()

    dropped = world.run(body)
    assert kept_with_its_disk(world) == "running"
    assert dropped is False


def test_a_stopped_vm_a_call_waits_for_goes_neither_for_its_age_nor_for_the_disk(world: World) -> None:
    """Its session is back and waits for the slot: the files are asked for right now."""

    async def body(vms: WorkVms) -> tuple[list[str], bool, list[str]]:
        vm = await expired(world, vms)
        with vms._resuming(vm.id):
            waiting = await vms.idle_pass(), await vms._drop_one_stopped()
            assert kept_with_its_disk(world) == "stopped"
        return *waiting, [vm.id] if await vms.idle_pass() == [vm.id] else []

    kept, dropped, later = world.run(body)
    assert (kept, dropped, len(later)) == ([], False, 1)


@pytest.mark.parametrize("why", ["back during the deletion", "not ready", "ended", "ended but ready"])
def test_a_new_vm_refused_by_the_boundary_names_it(world: World, why: str) -> None:
    """Review 2 of #3224: the boundary was looked at again only after the deletion, and may be back by then. Review 1:
    a VM that lost it while it became ready was answered as a failed start. Review 2 of #3254: so was one the guard had
    ended when the boundary was back before that start failed, or before it was ready."""

    async def body(vms: WorkVms) -> tuple[str, str]:
        boot, remove = vms._boot, vms._remove

        async def after(vm: WorkVm, phases: Any) -> WorkVm:
            world.boundary = why != "back during the deletion"
            return await boot(vm, phases)

        async def slow(vm: WorkVm, **named: Any) -> bool:
            world.boundary = True
            return await remove(vm, **named)

        async def lost(_vm: Any) -> None:
            world.boundary = False
            if why != "not ready":
                await vms.guard_pass()
                world.boundary = True
            if why != "ended but ready":
                raise WorkVmError("workvm_not_ready")

        vms._boot = after  # type: ignore[method-assign]
        vms._remove = slow  # type: ignore[method-assign]
        if why != "back during the deletion":
            vms._wait_ready = lost  # type: ignore[method-assign,assignment]
        with pytest.raises(OperationFailed) as refused:
            await vms.obtain(session(), scope="run", cpus=4)
        return refused.value.code, str(refused.value.message)

    assert world.run(body) == ("workvm_unavailable", manager.NO_BOUNDARY)


@pytest.mark.parametrize("found", ["request", "broken", "stopped"])
def test_a_vm_that_may_still_run_writes_its_page_cache_before_its_forced_end(world: World, found: str) -> None:
    """Review 1 of #3189: a stop cancelled during its look left the VM running as `stopping`, and the next request ended
    it by force at once, without the last seconds it had written."""

    async def body(vms: WorkVms) -> list[str]:
        await vms.request(session(), {"cpus": 4})
        [vm] = await records.live(vms.deps.db)
        record_syncs(world, vms)
        if found == "broken":
            world.instances[vm.lima_name] = "Broken"
            await vms.slot_pass()
        elif found == "stopped":
            await records.update(vms.deps.db, vm.id, state="stopped", stopped_at=world.now)
            await vms.slot_pass()
        else:
            await records.update(vms.deps.db, vm.id, state="stopping")
            await vms.request(session(), {"cpus": 4})
        return [name for name, _ in world.calls if name in ("sync", "halt")]

    assert world.run(body) == ["sync", "halt"]


@pytest.mark.parametrize("named", [True, False])
def test_a_vm_that_cannot_be_listed_again_is_not_settled(world: World, named: bool) -> None:
    """Review 1 of #3189: the listing under the lock failed, and the older one settled a VM started again since. Review
    2 of #3224: so it did when the new listing did not name the VM."""

    async def body(vms: WorkVms) -> bool:
        await vms.request(session(), {"cpus": 4})
        [vm] = await records.live(vms.deps.db)
        if named:
            world.fail_list = {vm.slot}
        else:
            world.instances.clear()
        return await vms._settle_not_running(vm)

    assert world.run(body) is False
    assert rows(world)[0]["state"] == "running"


def test_an_old_listing_never_settles_a_vm_that_runs_again(world: World) -> None:
    """Review 2 of #3189: the VM stopped and started between the listing and the lock, and its row became `stopped`
    while it ran."""

    async def body(vms: WorkVms) -> bool:
        await vms.request(session(), {"cpus": 4})
        [vm] = await records.live(vms.deps.db)
        return await vms._settle_not_running(vm)

    assert world.run(body) is False
    assert rows(world)[0]["state"] == "running"


@pytest.mark.parametrize("cause", ["guard", "broken"])
def test_a_vm_left_stopping_from_running_starts_again_on_the_next_request(world: World, cause: str) -> None:
    """Reviews 1 and 2 of #3189: only a start that failed left a `stopping` VM a request ended again; one the guard or
    the slot pass could not end was reported gone."""

    async def body(vms: WorkVms) -> tuple[str, str]:
        created = await vms.request(session(), {"cpus": 4})
        [name] = world.instances
        world.fail = {"halt"}
        if cause == "guard":
            world.boundary = False
            await vms.guard_pass()
            world.boundary = True
        else:
            world.instances[name] = "Broken"
            await vms.slot_pass()
        assert rows(world)[0]["state"] == "stopping"
        with pytest.raises(OperationFailed) as refused:
            await vms.request(session(), {"cpus": 4})
        world.fail = set()
        again = await vms.request(session(), {"cpus": 4})
        assert again["workvm_id"] == created["workvm_id"]
        return refused.value.code, world.instances[name]

    assert world.run(body) == ("workvm_unavailable", "Running")
    assert rows(world)[0]["state"] == "running"


def test_a_broken_instance_is_not_taken_up_as_stopped_after_a_restart(world: World) -> None:
    """Reviews 1 and 2 of #3189: the restart gave the slot of a VM free that may still run."""

    async def body(vms: WorkVms) -> list[str]:
        await vms.request(session(), {"cpus": 4})
        [name] = world.instances
        world.instances[name], world.fail = "Broken", {"halt"}
        again = WorkVms(vms.deps)
        await again.reconcile()
        found = [rows(world)[0]["state"]]
        world.fail = set()
        await again.slot_pass()
        return [*found, rows(world)[0]["state"], world.instances[name]]

    assert world.run(body) == ["stopping", "stopped", "Stopped"]


def test_a_failed_start_keeps_the_mark_of_a_vm_without_unsaved_files(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mark went when the resume began: after one start that failed, a VM with nothing unsaved counted as one
    with. It goes only once the VM runs."""

    async def body(vms: WorkVms) -> list[bool]:
        created = await vms.request(session(), {"cpus": 4})
        vm = await records.get(vms.deps.db, created["workvm_id"])
        assert vm is not None
        unsaved_of(vms, monkeypatch, None)
        await vms.stop(vm, reason="session_paused")
        world.fail.add("start")
        world.lima_stderr = 'level=fatal msg="hostagent (\\"/var/lima/wvm/ha.pid\\") did not start up in 5s"'
        with pytest.raises(OperationFailed):
            await vms._resume(vm)
        kept = vm.id in vms.nothing_unsaved
        world.fail.discard("start")
        await vms._resume(vm)
        return [kept, vm.id in vms.nothing_unsaved]

    assert world.run(body) == [True, False]


def test_a_vm_the_guard_ended_before_its_start_does_not_start(world: World) -> None:
    """The guard ends the VM between the queue and the lock, and the boundary holds again by then: the slot was free
    meanwhile, so the start is refused."""

    async def body(vms: WorkVms) -> tuple[str, int]:
        created = await vms.request(session(), {"cpus": 4})
        vm = await records.get(vms.deps.db, created["workvm_id"])
        assert vm is not None
        await vms.stop(vm, reason="session_paused")
        begin = vms._start_stopped

        async def after_a_cut(starting: Any, **named: Any) -> Any:
            world.boundary = False
            assert await vms.guard_pass() == [vm.id]
            world.boundary = True
            return await begin(starting, **named)

        vms._start_stopped = after_a_cut  # type: ignore[method-assign,assignment]
        before = sum(name == "start" for name, _ in world.calls)
        with pytest.raises(OperationFailed) as refused:
            await vms._resume(vm)
        return refused.value.code, sum(name == "start" for name, _ in world.calls) - before

    assert world.run(body) == ("workvm_unavailable", 0)
    assert [row["state"] for row in rows(world)] == ["stopped"]


def test_a_cut_start_of_a_stopped_vm_keeps_its_disk(world: World) -> None:
    """A stopped VM whose start a crash cut off was deleted with its disk, by the slot pass and at the next start of the
    runner. Now it is stopped again, or goes on when its instance runs."""

    async def body(vms: WorkVms) -> tuple[Any, ...]:
        created = await vms.request(session(), {"cpus": 4})
        vm = await records.get(vms.deps.db, created["workvm_id"])
        assert vm is not None

        async def cut_off(status: str) -> None:
            world.instances[vm.lima_name] = status
            await records.update(vms.deps.db, vm.id, state="starting", stopped_at=world.now)

        await cut_off("Running")
        await vms.slot_pass()
        settled = rows(world)[0]["state"], world.instances[vm.lima_name]
        found = [settled]
        for status in ("Running", "Stopped"):
            await cut_off(status)
            await WorkVms(vms.deps).reconcile()
            found.append((rows(world)[0]["state"], world.instances[vm.lima_name]))
        return tuple(found)

    assert world.run(body) == (("stopped", "Stopped"), ("running", "Running"), ("stopped", "Stopped"))
    assert not any(operation == "delete" for operation, _ in world.calls)


def test_a_short_disk_takes_the_stopped_vm_without_unsaved_files_first(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[str, str]:
        older = await vms.request(session(), {"cpus": 4})
        world.now += timedelta(seconds=1)
        newer = await vms.request(session(CHILD, task_id=TASK_B), {"cpus": 4})
        for vm in await records.live(vms.deps.db, "running"):
            await vms.stop(vm, reason="session_paused")
        vms.nothing_unsaved = {newer["workvm_id"]}
        assert await vms._drop_one_stopped() is True
        return older["workvm_id"], (await records.live(vms.deps.db, "stopped"))[0].id

    older, left = world.run(body)
    assert left == older


def test_a_failing_stop_deletes_a_vm_without_unsaved_files(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(vms: WorkVms) -> bool:
        created = await vms.request(session(), {"cpus": 4})
        unsaved_of(vms, monkeypatch, None)
        world.fail.add("stop")
        return await vms.stop(await records.get(vms.deps.db, created["workvm_id"]), reason="session_paused")  # type: ignore[arg-type]

    assert world.run(body) is False
    assert rows(world)[0]["delete_reason"] == "failed"
    assert states(world)[-1] == ("deleted", "failed")


# -- credit ----------------------------------------------------------------------------------------------------------


def test_without_credit_no_new_vm_and_no_restart(world: World) -> None:
    async def body(vms: WorkVms) -> list[str]:
        created = await vms.request(session(), {"cpus": 4})
        await vms.stop(await records.get(vms.deps.db, created["workvm_id"]), reason="credit_exhausted")  # type: ignore[arg-type]
        world.exhausted.add(ORG)
        found: list[str] = []
        with pytest.raises(OperationFailed) as failed:
            await vms.request(session(), {"cpus": 4})
        found.append(failed.value.code)
        with pytest.raises(OperationFailed) as failed:
            await vms.request(session(CHILD, task_id=TASK_B), {"cpus": 4})
        found.append(failed.value.code)
        with pytest.raises(CallFailed) as call:
            await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "true"})
        found.append(call.value.error)
        return found

    assert world.run(body) == ["credit_exhausted", "credit_exhausted", "unavailable"]


# -- closed tasks, run VMs, deletion --------------------------------------------------------------------------------


def test_closing_a_task_deletes_every_vm_of_it(world: World) -> None:
    async def body(vms: WorkVms) -> list[str]:
        await vms.request(session(), {"cpus": 4})
        await vms.obtain(session(), scope="run", cpus=4)
        going = await vms.request(session(CHILD), {"cpus": 4, "scope": "session"})
        await records.update(vms.deps.db, going["workvm_id"], state="deleting")
        await vms.request(session(CHILD, task_id=TASK_B), {"cpus": 4})
        return await vms.close_task(TASK)

    world.settings = dataclasses.replace(world.settings, slots=4)
    removed = world.run(body)
    assert len(removed) == 2
    assert Counter(row["delete_reason"] for row in rows(world)) == {"task_closed": 2, None: 2}
    assert states(world).count(("deleted", "task_closed")) == 1  # the run VM is no work VM


def test_run_vms_skip_the_idle_pass(world: World) -> None:
    world.settings = dataclasses.replace(world.settings, slots=3)

    async def body(vms: WorkVms) -> list[str]:
        await vms.request(session(), {"cpus": 4})
        run = await vms.obtain(session(), scope="run", cpus=4)
        world.now += timedelta(seconds=10_000)
        removed = await vms.idle_pass()
        assert run.id not in removed
        assert run.session_id == SESSION
        return removed

    assert len(world.run(body)) == 1


def test_a_failed_deletion_keeps_the_row_until_the_sweep_deletes_it(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[int, int, int]:
        created = await vms.request(session(), {"cpus": 4})
        run = await vms.obtain(session(), scope="run", cpus=4)
        world.fail.add("delete")
        await vms.delete(await records.get(vms.deps.db, created["workvm_id"]), reason="released")  # type: ignore[arg-type]
        await vms.delete(run, reason="run_ended")
        assert {row["state"] for row in rows(world)} == {"deleting"}
        assert await records.used_slots(vms.deps.db) == {0, 1}  # no slot is given back for a VM that may run
        failing = await vms.sweep()
        world.fail.discard("delete")
        lock = vms._lock(created["workvm_id"])
        async with lock:
            locked = await vms.sweep()  # the VM being deleted now is left alone, the other goes
        swept = await vms.sweep()
        return failing, locked, swept

    assert world.run(body) == (0, 1, 1)
    assert sorted(row["delete_reason"] for row in rows(world)) == ["released", "run_ended"]
    assert states(world).count(("deleted", "released")) == 1


def test_an_ended_vm_leaves_the_lima_home_of_its_slot_as_it_was(world: World) -> None:
    """A device keeps nothing of an ended VM: its instance and the clone base of its slot go, the base only with the
    slot's last VM (a stopped VM of the slot still shares its blocks), and the other slots are not touched."""
    world.instances["wp-t-wbase-1111"] = "Stopped"
    world.slot_of["wp-t-wbase-1111"] = 1
    before = dict(world.instances)

    async def body(vms: WorkVms) -> None:
        base_for = vms.deps.base_for

        async def make(slot: int, image: str) -> str:
            world.instances["wp-t-wbase-0000"] = "Stopped"
            world.slot_of["wp-t-wbase-0000"] = slot
            return await base_for(slot, image)

        vms.deps.base_for = make
        created = await vms.request(session(), {"cpus": 4})
        vm = await records.get(vms.deps.db, created["workvm_id"])
        assert vm is not None
        assert vm.slot == 0
        await vms._end_bases(0)  # a running VM keeps the base of its slot
        assert "wp-t-wbase-0000" in world.instances
        assert len(await records.disks(vms.deps.db)) == 1  # what the hub reserves for it (the measured growth)
        await vms.delete(vm, reason="released")
        assert await records.disks(vms.deps.db) == []
        assert await records.pool(vms.deps.db) == []

    world.run(body)
    assert world.instances == before
    assert "runner.workvm base_deleted slot=0" in world.logs


def test_a_base_is_not_deleted_between_its_creation_and_the_clone(world: World) -> None:
    """The deletion of a slot's bases waits for the clone in flight and then finds the row of its VM."""

    async def body(vms: WorkVms) -> bool:
        base_for, reached, go = vms.deps.base_for, asyncio.Event(), asyncio.Event()

        async def make(slot: int, image: str) -> str:
            world.instances["wp-t-wbase-0000"] = "Stopped"
            world.slot_of["wp-t-wbase-0000"] = slot
            reached.set()
            await go.wait()
            return await base_for(slot, image)

        vms.deps.base_for = make
        start = asyncio.create_task(vms.request(session(), {"cpus": 4}))
        await reached.wait()
        ending = asyncio.create_task(vms._end_bases(0))
        await asyncio.sleep(0.05)
        waited = not ending.done()
        go.set()
        await start
        await ending
        return waited

    assert world.run(body)
    assert "wp-t-wbase-0000" in world.instances


async def register_the_next_image(db: Any) -> None:
    """What a build writes to the store: the next image is ready, the one before is retired."""
    await records.set_image(db, "wp-t-wimg-next", "ready", START + timedelta(minutes=1))
    await records.set_image(db, "wp-t-wimg-1", "retired", START)


def test_a_start_whose_image_was_retired_meanwhile_is_made_from_the_new_one(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A device keeps one work image: the build that registers the next one removes the disk this start read."""

    async def body(vms: WorkVms) -> tuple[str, str | None]:
        base_for, old = vms.deps.base_for, await records.ready_image(vms.deps.db)

        async def make(slot: int, image: str) -> str:
            if image == old:
                raise WorkVmError("workvm_image_missing", image)
            return await base_for(slot, image)

        availability = vms._availability

        async def before() -> tuple[str | None, str | None]:
            found = await availability()
            await register_the_next_image(vms.deps.db)  # right after the read
            return found

        monkeypatch.setattr(vms, "_availability", before)
        vms.deps.base_for = make
        created = await vms.request(session(), {"cpus": 4})
        vm = await records.get(vms.deps.db, created["workvm_id"])
        assert vm is not None
        assert vm.state == "running"
        return vm.image, old

    image, old = world.run(body)
    assert image == "wp-t-wimg-next" != old
    assert any("image_replaced" in line for line in world.logs)


def test_a_cancelled_start_keeps_the_bases_of_its_slot_until_its_clone_ended(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The clone goes on after its start was cancelled, so the slot's base lock stays held: the deletion of the
    slot's bases waits for it."""
    began, release, clone = threading.Event(), threading.Event(), FakeLima.clone

    def held(self: FakeLima, source: str, name: str, *, sets: Sequence[str] = ()) -> None:
        began.set()
        assert release.wait(10)
        clone(self, source, name, sets=sets)

    async def body(vms: WorkVms) -> tuple[bool, bool]:
        created = await vms.request(session(), {"cpus": 4})
        vm = await records.get(vms.deps.db, created["workvm_id"])
        assert vm is not None
        await records.update(vms.deps.db, vm.id, state="starting")  # a clone is made only for a start in progress
        monkeypatch.setattr(FakeLima, "clone", held)
        start = asyncio.create_task(vms._clone_and_start(dataclasses.replace(vm, lima_name="wp-t-wvm-cancelled")))
        while not began.is_set() and not start.done():
            await asyncio.sleep(0.01)
        start.cancel()
        ending = asyncio.create_task(vms._end_bases(vm.slot))
        await asyncio.sleep(0.05)
        waited = not ending.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await start
        await ending
        return waited, "wp-t-wvm-cancelled" in world.instances

    assert world.run(body) == (True, True)


def replace_the_image(world: World, monkeypatch: pytest.MonkeyPatch, *, always: bool = False) -> list[str]:
    """The next image is registered in the store while the first clone runs, over a connection of its own as the build
    does, and that clone fails half done (every clone with `always`); the sources of the clones."""
    sources: list[str] = []
    clone = FakeLima.clone

    async def register() -> None:
        db = await open_pool(world.dsn)
        try:
            await register_the_next_image(db)
        finally:
            await db.close()

    def overtaken(self: FakeLima, source: str, name: str, *, sets: Sequence[str] = ()) -> None:
        sources.append(source)
        clone(self, source, name, sets=sets)
        if len(sources) == 1:
            asyncio.run(register())  # in the thread of the `limactl` call, while the start waits for it
        if always or len(sources) == 1:
            raise LimaError("lima_failed", "clone", returncode=1)

    monkeypatch.setattr(FakeLima, "clone", overtaken)
    return sources


def test_a_start_whose_image_is_replaced_during_its_clone_is_made_from_the_new_one(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    sources = replace_the_image(world, monkeypatch)
    world.bases["wp-t-wimg-1"] = 100  # larger than the VM's booked disk; the new image's base is not

    async def body(vms: WorkVms) -> WorkVm | None:
        created = await vms.request(session(), {"cpus": 4})
        return await records.get(vms.deps.db, created["workvm_id"])

    vm = world.run(body)
    assert vm is not None
    assert (vm.state, vm.image) == ("running", "wp-t-wimg-next")
    assert vm.disk_gib < 100
    assert f'.disk="{vm.disk_gib}GiB"' in world.sets[vm.lima_name]  # the row names the disk the VM really has
    assert sources == ["wp-t-wimg-1", "wp-t-wimg-next"]
    assert [call for call, _slot in world.calls if call in ("clone", "delete", "start")] == [
        "clone",
        "delete",  # what the first clone left
        "clone",
        "start",
    ]


@pytest.mark.parametrize("case", ["fails again", "cannot be deleted", "same image"])
def test_a_failed_clone_is_made_again_only_once_and_only_from_a_new_image(
    world: World, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    if case == "same image":
        sources = list[str]()
        world.fail.add("clone")
    else:
        sources = replace_the_image(world, monkeypatch, always=True)
    if case == "cannot be deleted":
        world.fail.add("delete")

    async def body(vms: WorkVms) -> None:
        with pytest.raises(OperationFailed):
            await vms.request(session(), {"cpus": 4})

    world.run(body)
    assert len([call for call, _slot in world.calls if call == "clone"]) == (2 if case == "fails again" else 1)
    assert sources[1:] == (["wp-t-wimg-next"] if case == "fails again" else [])
    assert any("start_failed" in line and "lima_failed" in line for line in world.logs)


def test_a_pool_entry_whose_image_is_replaced_is_left_to_the_next_refill(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(vms: WorkVms) -> list[str]:
        created = await vms.request(session(), {"cpus": 4})
        vm = await records.get(vms.deps.db, created["workvm_id"])
        assert vm is not None
        sources = replace_the_image(world, monkeypatch)
        with pytest.raises(LimaError):
            await vms._clone_and_start(dataclasses.replace(vm, id=POOL_PROBE_ID, lima_name="wp-t-wvm-pool"))
        return sources

    assert world.run(body) == ["wp-t-wimg-1"]


def test_the_daemon_clears_the_templates_of_every_slot_once(world: World) -> None:
    cleared: list[tuple[int, bool]] = []

    async def body(vms: WorkVms) -> None:
        async def clear(slot: int) -> None:
            cleared.append((slot, vms._base_lock(slot).locked()))
            if slot == 0:
                raise PermissionError

        vms.deps.clear_templates = clear
        await vms.reconcile()
        await vms.reconcile()

    world.run(body)
    assert cleared == [(0, True), (1, True)]
    assert any("step_failed step=reconcile templates slot=0" in line for line in world.logs)


def test_a_start_without_any_image_left_fails(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        async def gone(_slot: int, image: str) -> str:
            raise WorkVmError("workvm_image_missing", image)

        vms.deps.base_for = gone
        with pytest.raises(OperationFailed):
            await vms.request(session(), {"cpus": 4})

    world.run(body)
    assert any("start_failed" in line and "workvm_image_missing" in line for line in world.logs)


def test_the_sweep_deletes_orphan_instances_and_logs_a_failure(world: World) -> None:
    """An instance without a row and the base of a slot without a VM; both are tried again after a failure."""
    world.instances["wp-t-wvm-deadbeef"] = "Running"
    world.instances["wp-t-wbase-0000"] = "Stopped"

    async def body(vms: WorkVms) -> tuple[int, int]:
        world.fail.add("delete")
        failing = await vms.sweep()
        world.fail.discard("delete")
        return failing, await vms.sweep()

    assert world.run(body) == (0, 1)
    assert "wp-t-wvm-deadbeef" not in world.instances
    assert "wp-t-wbase-0000" not in world.instances
    assert any("orphan_delete_failed" in line for line in world.logs)
    assert any("base_delete_failed" in line for line in world.logs)


@pytest.mark.parametrize("pooled", [False, True])
def test_the_sweep_of_slots_that_share_one_lima_home_keeps_the_vms_of_the_others(world: World, pooled: bool) -> None:
    """In self mode a slot without a VM lists the VMs of every slot: only an instance without a row or pool entry is
    an orphan."""
    world.instances["wp-t-wvm-deadbeef"] = "Running"

    async def body(vms: WorkVms) -> tuple[int, str]:
        created = await vms.request(session(), {"cpus": 4})
        vm = await records.get(vms.deps.db, created["workvm_id"])
        assert vm is not None
        name = vm.lima_name
        if pooled:  # the same instance as an entry of the pool
            await records.update(vms.deps.db, vm.id, state="deleted", deleted_at=world.now)
            entry = records.Pooled(name, vm.slot, vm.image, vm.memory_mib, "ready", world.now, vm.disk_gib)
            await records.pool_add(vms.deps.db, entry)
        world.slot_of.clear()  # every slot lists every instance
        return await vms.sweep(), name

    swept, name = world.run(body)
    assert swept == 1
    assert world.instances == {name: "Running"}


def test_a_sweep_finds_a_row_that_changed_meanwhile(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(vms: WorkVms) -> int:
        created = await vms.request(session(), {"cpus": 4})
        await records.update(vms.deps.db, created["workvm_id"], state="deleting")
        original = records.get

        async def changed(db: Any, workvm_id: str) -> WorkVm | None:
            found = await original(db, workvm_id)
            assert found is not None
            await records.update(db, workvm_id, state="running")
            return await original(db, workvm_id)

        monkeypatch.setattr(records, "get", changed)
        swept = await vms.sweep()
        assert await records.delete_reason(vms.deps.db, created["workvm_id"]) is None
        assert await records.delete_reason(vms.deps.db, "wvm-00000000") is None
        return swept

    assert world.run(body) == 0
    assert rows(world)[0]["state"] == "running"


# -- implicit start, logs --------------------------------------------------------------------------------------------


def test_an_implicit_start_announces_itself_first(world: World) -> None:
    world.run(lambda vms: vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "true", "sync": "none"}))
    assert [state for state, _reason in states(world)] == ["created"]


def test_a_request_starts_a_stopped_vm_again_and_pause_skips_a_vm_that_does_not_run(
    world: World, active: dict[str, int]
) -> None:
    async def body(vms: WorkVms) -> tuple[dict[str, Any], list[str], list[str]]:
        first = await vms.request(session(), {"cpus": 4})
        assert await vms.pause(session(), reason="session_paused") == [first["workvm_id"]]
        again = await vms.pause(session(), reason="session_paused", when_idle=True)  # stopped: not busy, not running
        resumed = await vms.request(session(), {"cpus": 4})
        return resumed, again, [first["workvm_id"]]

    resumed, again, first = world.run(body)
    assert again == []
    assert (resumed["workvm_id"], resumed["created"]) == (first[0], False)


def test_a_work_vm_handed_over_from_the_pool_settles_under_its_id(world: World) -> None:
    """Review of DFXswiss/agent#1313: a ready pool entry handed to a request (`_from_pool`) starts its work now, so it
    settles in the device's admission under the work VM's id; once that VM is deleted it counts no more."""
    world.settings = dataclasses.replace(world.settings, pool_size=1)

    async def body(vms: WorkVms) -> tuple[int, int, int]:
        assert await vms.pool_pass() == 1
        vm = await vms.obtain(session(), scope="run", cpus=4)
        handed = vms.deps.admission.settling_mib({vm.id})
        await vms.delete(vm, reason="idle")
        live = await records.live(vms.deps.db, *records.MEMORY_STATES)
        return handed, vms.deps.admission.settling_mib(records.memory_keys(live, [])), vm.memory_mib

    handed, after_delete, memory_mib = world.run(body)
    assert any("pooled=1" in line for line in world.logs)
    assert (handed, after_delete) == (vm_footprint_mib(memory_mib), 0)


def test_a_run_vm_from_the_pool_writes_no_work_vm_event(world: World) -> None:
    world.settings = dataclasses.replace(world.settings, pool_size=1)

    async def body(vms: WorkVms) -> WorkVm:
        assert await vms.pool_pass() == 1
        return await vms.obtain(session(), scope="run", cpus=4)

    vm = world.run(body)
    assert vm.scope == "run"
    assert states(world) == []
    assert any("pooled=1" in line for line in world.logs)


def test_the_default_credit_check_never_refuses() -> None:
    from agent_runner.workvm import manager  # noqa: PLC0415

    assert manager._never(ORG) is False


def test_a_failed_implicit_start_leaves_nothing(world: World) -> None:
    world.free_mib = 1024  # no VM fits: the queue times out

    with pytest.raises(CallFailed):
        world.run(lambda vms: vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "true", "sync": "none"}))
    assert rows(world) == []
    assert any("runner.workvm implicit_start_failed" in line for line in world.logs)


def test_a_failing_stop_whose_deletion_fails_too_leaves_it_deleting(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(vms: WorkVms) -> bool:
        created = await vms.request(session(), {"cpus": 4})
        unsaved_of(vms, monkeypatch, None)
        world.fail.update({"stop", "delete"})
        vm = await records.get(vms.deps.db, created["workvm_id"])
        assert vm is not None
        return await vms.stop(vm, reason="session_paused")

    assert world.run(body) is False
    assert rows(world)[0]["state"] == "deleting"
    assert states(world) == [("created", None)]


def test_a_session_of_a_closed_task_takes_its_vms_with_the_reason(world: World, active: dict[str, int]) -> None:
    async def body(vms: WorkVms) -> None:
        await vms.request(session(), {"cpus": 4})
        await vms.session_ended(session(), reason="task_closed")

    world.run(body)
    assert rows(world)[0]["delete_reason"] == "task_closed"
