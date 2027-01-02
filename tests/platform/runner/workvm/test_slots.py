"""Work VM slots (ADR-059 addendum 4, docs/platform/spec/05-runner.md section 3.7): a slot is held only while its VM
is needed - an idle VM is deleted and gives its slot back (ADR-5782), a closed task's VMs give theirs back at once, a
waiting request gets a freed slot at once and in the order the requests came in, a VM left stopped starts again with its
disk through the normal assignment, and the slot pass and the start reconciliation resolve slots nobody needs."""

from __future__ import annotations

import asyncio
import dataclasses
from collections import Counter
from collections.abc import Callable, Coroutine
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from agent_monitoring import sample
from psycopg.rows import dict_row

from agent_runner.errors import RunnerError
from agent_runner.github import snapshot
from agent_runner.metrics import textfile
from agent_runner.metrics import workvm as workvm_metrics
from agent_runner.operations.extensions import OperationFailed
from agent_runner.sessions.records import LocalSession
from agent_runner.vm.lima import Instance, LimaError
from agent_runner.workvm import jobs, manager, records, service
from agent_runner.workvm.jobs import WorkVmError
from agent_runner.workvm.manager import (
    RELEASE_FAILED,
    RUN_SCOPE,
    SESSION_ENDING,
    CallFailed,
    Ended,
    SlotState,
    Waiter,
    WorkVms,
)
from agent_runner.workvm.records import WorkVm

from .kit import (
    CHILD,
    ORG,
    SESSION,
    START,
    TASK,
    TASK_B,
    WG,
    FakeLima,
    Job,
    World,
    before_the_last_look,
    pack_tar,
    session,
)

TASK_C = "0193000a-0000-7000-8000-0000000000c1"
TASK_D = "0193000a-0000-7000-8000-0000000000d1"
TASK_E = "0193000a-0000-7000-8000-0000000000e1"


@pytest.fixture
def world(migrated_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    created = World(dsn=migrated_dsn, tmp=tmp_path)

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


def main_of(task_id: str) -> str:
    """The ID of the main session of a task in these tests."""
    return "0193000b" + task_id[8:]


def of(task_id: str) -> LocalSession:
    return session(main_of(task_id), task_id=task_id)


def rows(world: World) -> list[dict[str, Any]]:
    with psycopg.connect(world.dsn, autocommit=True, row_factory=dict_row) as conn:
        return list(conn.execute("SELECT id, state, slot, task_id::text, delete_reason FROM runner.workvm ORDER BY id"))


def by_task(world: World) -> dict[str, dict[str, Any]]:
    return {row["task_id"]: row for row in rows(world) if row["state"] != "deleted"}


def since_of(world: World, ticket: str) -> Any:
    """When the queue's mirror (`runner.workvm_wait`) says the request `ticket` waits since; None without its row."""
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        row = conn.execute("SELECT since FROM runner.workvm_wait WHERE ticket = %s", (ticket,)).fetchone()
        return None if row is None else row[0]


def waits(world: World) -> int:
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        row = conn.execute("SELECT count(*) FROM runner.workvm_wait").fetchone()
        assert row is not None
        return int(row[0])


def states(world: World) -> list[tuple[str, str | None]]:
    return world.vm_states()


def add_session(world: World, session_id: str, task_id: str, state: str) -> None:
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO runner.session (id, task_id, org_id, wg_id, state, depth, created_at)"
            " VALUES (%s, %s, %s, %s, %s, 0, %s)",
            (session_id, task_id, ORG, WG, state, START),
        )


async def until(check: Callable[[], bool], what: str) -> None:
    """Let the other tasks run (real database round trips) until `check` holds, at most 5 s."""
    for _ in range(500):
        if check():
            return
        await asyncio.sleep(0.01)
    pytest.fail(f"not reached: {what}")


def hold_polls(vms: WorkVms) -> list[float]:
    """Replace the queue's poll by one that never ends: only a slot that becomes free wakes a waiting request."""
    polls: list[float] = []

    async def hold(seconds: float) -> None:
        polls.append(seconds)
        await asyncio.Event().wait()

    vms.deps.sleep = hold
    return polls


async def vm_of(vms: WorkVms, task_id: str) -> WorkVm:
    found = await records.for_scope(vms.deps.db, task_id=task_id, session_id=None)
    assert found is not None
    return found


# -- freed when not needed (Soll 1) ----------------------------------------------------------------------------------


def test_an_idle_vm_gives_its_slot_to_a_waiting_request_after_the_idle_time(world: World) -> None:
    world.settings = dataclasses.replace(world.settings, slots=1)
    add_session(world, main_of(TASK), TASK, "working")  # used just now by a working session: not idle yet

    async def body(vms: WorkVms) -> tuple[dict[str, Any], list[str], dict[str, Any]]:
        first = await vms.request(of(TASK), {"cpus": 4})
        polls = hold_polls(vms)
        waiting = asyncio.ensure_future(vms.request(of(TASK_B), {"cpus": 4}))
        # it waits once it looked and pauses: only then the clock may move past its deadline
        await until(lambda: len(vms.queue) == 1 and len(polls) == 1, "the second request waits")
        assert waits(world) == 1
        assert await vms.idle_pass() == []  # not idle long enough
        world.now += timedelta(seconds=world.settings.idle_seconds)
        ended = await vms.idle_pass()
        return first, ended, await asyncio.wait_for(waiting, 5)

    first, ended, second = world.run(body)
    assert ended == [first["workvm_id"]]
    assert second["created"] is True
    assert {(row["task_id"], row["state"], row["delete_reason"]) for row in rows(world)} == {
        (TASK, "deleted", "idle"),
        (TASK_B, "running", None),
    }
    assert by_task(world)[TASK_B]["slot"] == 0  # the one slot, which the idle VM gave back
    assert [state for state, _reason in states(world)] == ["created", "deleted", "created"]  # never stopped
    assert len(world.instances) == 1  # the idle VM's disk is gone
    assert waits(world) == 0


def test_a_vm_with_a_call_in_progress_is_not_idle(world: World) -> None:
    async def body(vms: WorkVms) -> list[str]:
        created = await vms.request(of(TASK), {"cpus": 4})
        world.now += timedelta(seconds=world.settings.idle_seconds + 1)
        vms.calls[created["workvm_id"]] += 1  # e.g. a long `workvm_sync`
        return await vms.idle_pass()

    assert world.run(body) == []


def test_the_end_of_a_call_counts_as_activity(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[int, Any]:
        await vms.request(of(TASK), {"cpus": 4})
        vm = await vm_of(vms, TASK)
        world.now += timedelta(seconds=30)
        await vms.call(None, of(TASK), "workvm_exec", {"cpus": 4, "command": "true", "sync": "none"})
        return vms.calls[vm.id], vms.last_call[vm.id]

    assert world.run(body) == (0, START + timedelta(seconds=30))


def test_a_closed_task_gives_its_slot_to_a_waiting_request_at_once(world: World) -> None:
    world.settings = dataclasses.replace(world.settings, slots=1)
    add_session(world, main_of(TASK), TASK, "working")

    async def body(vms: WorkVms) -> tuple[dict[str, Any], list[float]]:
        await vms.request(of(TASK), {"cpus": 4})
        polls = hold_polls(vms)
        waiting = asyncio.ensure_future(vms.request(of(TASK_B), {"cpus": 4}))
        await until(lambda: len(polls) == 1, "the second request waits")
        await vms.close_task(TASK)
        return await asyncio.wait_for(waiting, 5), polls

    second, polls = world.run(body)
    assert second["created"] is True
    assert polls == [2.0]  # woken by the freed slot, not by a later poll
    assert {(row["task_id"], row["state"], row["delete_reason"]) for row in rows(world)} == {
        (TASK, "deleted", "task_closed"),
        (TASK_B, "running", None),
    }
    assert waits(world) == 0


# -- in the order they came in; a stopped VM waits for its own slot (Soll 2, 3) --------------------------------------


def test_waiting_requests_go_in_order_and_a_stopped_vm_waits_for_its_own_slot(world: World) -> None:
    for task_id in (TASK, TASK_B, TASK_C, TASK_D, TASK_E):
        add_session(world, main_of(task_id), task_id, "working")  # every VM in use: none gives its slot away

    async def body(vms: WorkVms) -> tuple[dict[str, Any], dict[str, Any]]:
        first = await vms.request(of(TASK), {"cpus": 4})
        await vms.stop(await vm_of(vms, TASK), reason="idle")
        await vms.request(of(TASK_B), {"cpus": 4})  # slot 1: a free slot without a stopped VM comes first
        await vms.request(of(TASK_C), {"cpus": 4})  # slot 0: the only free one, beside the stopped VM's disk
        hold_polls(vms)
        resumed = asyncio.ensure_future(vms.request(of(TASK), {"cpus": 4}))  # waits for its own slot 0
        await until(lambda: len(vms.queue) == 1, "the stopped VM waits")
        new = asyncio.ensure_future(vms.request(of(TASK_D), {"cpus": 4}))  # came later
        await until(lambda: len(vms.queue) == 2, "D waits")
        await vms.close_task(TASK_B)  # slot 1 is free: the stopped VM cannot use it, so D goes first
        await asyncio.wait_for(new, 5)
        assert not resumed.done()
        late = asyncio.ensure_future(vms.request(of(TASK_E), {"cpus": 4}))
        await until(lambda: len(vms.queue) == 2, "E waits")
        await vms.close_task(TASK_C)  # slot 0 is free: the stopped VM before E
        again = await asyncio.wait_for(resumed, 5)
        assert not late.done()
        await vms.close_task(TASK_D)
        await asyncio.wait_for(late, 5)
        return first, again

    first, again = world.run(body)
    assert (again["workvm_id"], again["created"]) == (first["workvm_id"], False)
    found = by_task(world)
    assert {task: row["slot"] for task, row in found.items()} == {TASK: 0, TASK_E: 1}
    assert waits(world) == 0


def test_a_new_vm_prefers_a_free_slot_without_stopped_vms(world: World) -> None:
    world.settings = dataclasses.replace(world.settings, slots=3)

    async def body(vms: WorkVms) -> tuple[list[int], int | None]:
        await vms.request(of(TASK), {"cpus": 4})
        await vms.request(of(TASK_B), {"cpus": 4})
        await vms.stop(await vm_of(vms, TASK), reason="idle")  # slot 0 keeps a stopped VM's disk
        await vms.request(of(TASK_C), {"cpus": 4})
        await vms.request(of(TASK_D), {"cpus": 4})
        return [(await vm_of(vms, task_id)).slot for task_id in (TASK_C, TASK_D)], await vms._free_slot()

    assert world.run(body) == ([2, 0], None)


# -- a stopped VM starts again with its state (Soll 2) ---------------------------------------------------------------


def test_a_stopped_vm_starts_again_with_its_state_on_a_new_request(world: World) -> None:
    world.workspace = {"a.txt": b"one"}
    world.scripts["true"] = (b"", "exited", 0)

    async def body(vms: WorkVms) -> dict[str, Any]:
        first = await vms.call(None, of(TASK), "workvm_exec", {"cpus": 4, "command": "true"})  # mirrors the workspace
        vm = await vm_of(vms, TASK)
        stopped = await vms.stop(vm, reason="idle")  # left stopped, as by the boundary guard or a start that failed
        status = await vms.call(None, of(TASK), "workvm_status", {})
        again = await vms.request(of(TASK), {"cpus": 4})
        second = await vms.call(None, of(TASK), "workvm_exec", {"cpus": 4, "command": "true"})
        later = await vm_of(vms, TASK)
        return {"vm": vm, "stopped": stopped, "first": first, "status": status, "again": again, "second": second,
                "later": later}  # fmt: skip

    found = world.run(body)
    assert found["stopped"] is True
    assert found["status"]["workvm"]["state"] == "stopped"
    assert (found["again"]["workvm_id"], found["again"]["created"]) == (found["vm"].id, False)
    assert found["later"].lima_name == found["vm"].lima_name  # the same instance and disk, no new clone
    assert sum(1 for operation, _ in world.calls if operation == "clone") == 1
    assert [operation for operation, _ in world.calls if operation in ("stop", "start")] == ["start", "stop", "start"]
    assert found["first"]["synced"]["files"] == 1
    assert found["second"]["synced"]["files"] == 0  # what the VM had is still there: nothing to send again
    assert [state for state, _reason in states(world)] == ["created", "stopped", "created"]


def test_a_request_after_the_idle_end_gets_a_new_vm_with_the_workspace(world: World) -> None:
    """ADR-5782: an idle VM is deleted, so the next request gets a new one, and the workspace is mirrored anew."""
    world.workspace = {"a.txt": b"one"}
    world.scripts["true"] = (b"", "exited", 0)

    async def body(vms: WorkVms) -> tuple[WorkVm, list[str], dict[str, Any], dict[str, Any]]:
        await vms.call(None, of(TASK), "workvm_exec", {"cpus": 4, "command": "true"})
        vm = await vm_of(vms, TASK)
        world.now += timedelta(seconds=world.settings.idle_seconds)
        ended = await vms.idle_pass()
        assert vm.lima_name not in world.instances
        again = await vms.request(of(TASK), {"cpus": 4})
        return vm, ended, again, await vms.call(None, of(TASK), "workvm_exec", {"cpus": 4, "command": "true"})

    vm, ended, again, second = world.run(body)
    assert ended == [vm.id]
    assert (again["workvm_id"] != vm.id, again["created"]) == (True, True)
    assert second["synced"]["files"] == 1
    assert states(world) == [("created", None), ("deleted", "idle"), ("created", None)]


def test_a_stopped_vm_takes_its_slot_back_from_a_ready_pool_entry(world: World) -> None:
    world.settings = dataclasses.replace(world.settings, slots=1, pool_size=1)

    async def body(vms: WorkVms) -> tuple[dict[str, Any], int]:
        await vms.request(of(TASK), {"cpus": 4})
        await vms.stop(await vm_of(vms, TASK), reason="idle")
        assert await vms.pool_pass() == 1  # the stopped VM holds no slot: the pool takes slot 0
        again = await vms.request(of(TASK), {"cpus": 4})
        return again, len(await records.pool(vms.deps.db))

    again, pool = world.run(body)
    assert (again["created"], pool) == (False, 0)


def test_a_stopped_vm_waits_while_a_starting_pool_entry_holds_its_slot(world: World) -> None:
    world.settings = dataclasses.replace(world.settings, slots=1, queue_seconds=2)

    async def body(vms: WorkVms) -> str:
        await vms.request(of(TASK), {"cpus": 4})
        await vms.stop(await vm_of(vms, TASK), reason="idle")
        await records.pool_add(vms.deps.db, records.Pooled("wp-t-wvm-000000ab", 0, "img", 8192, "starting", START))
        with pytest.raises(OperationFailed) as caught:
            await vms.request(of(TASK), {"cpus": 4})
        return caught.value.code

    assert world.run(body) == "timeout"
    assert [row["state"] for row in rows(world)] == ["stopped"]  # nothing is lost: the disk stays


def test_a_task_keeps_its_place_over_a_time_out_and_a_new_request(world: World) -> None:
    """2026-12-02 05:05 MEZ: under lasting load 34 requests waited, the oldest 26 minutes; a request that timed out
    and came again stood at the back each time, so a task could never get its turn. The place belongs to the task: the
    time-out names it with an estimate and keeps it, and the new request of the task goes ahead of a request of another
    task that came in between - and gets the slot that frees first."""
    world.settings = dataclasses.replace(world.settings, slots=1, queue_seconds=4)
    add_session(world, main_of(TASK), TASK, "working")  # the VM in the one slot is in use: it does not give way
    add_session(world, main_of(TASK_B), TASK_B, "working")  # nor does the next one, to the request that still waits

    async def body(vms: WorkVms) -> list[Any]:
        await vms.request(of(TASK), {"cpus": 4})  # holds the one slot
        with pytest.raises(OperationFailed) as timed_out:
            await vms.request(of(TASK_B), {"cpus": 4})

        async def no_time(seconds: float) -> None:  # the waits from here on take no time of the world's clock
            await asyncio.sleep(0.01)

        vms.deps.sleep = no_time
        other = asyncio.ensure_future(vms.request(of(TASK_C), {"cpus": 4}))
        while len(vms.queue) < 1:
            await asyncio.sleep(0.01)
        again = asyncio.ensure_future(vms.request(of(TASK_B), {"cpus": 4}))
        while len(vms.queue) < 2:
            await asyncio.sleep(0.01)
        order = [waiter.place for waiter in vms.queue]
        await vms.delete(await vm_of(vms, TASK), reason="idle")  # the slot frees
        created = (await again)["created"]
        still = [waiter.place for waiter in vms.queue]
        other.cancel()
        with pytest.raises(asyncio.CancelledError):
            await other
        return [timed_out.value, order, created, still, sorted(vms.places)]

    error, order, created, still, places = world.run(body)
    assert (error.code, error.retryable) == ("timeout", True)
    assert error.retry_after > 60  # the pipeline never retries it inside the operation (`RETRY_AFTER_MAX_S`)
    assert "Place 1 of 1 in its queue" in error.message
    assert "The place is kept for 1 minute:" in error.message
    assert order == [("task", TASK_B), ("task", TASK_C)]  # the earlier place goes first
    assert created is True
    assert still == [("task", TASK_C)]
    assert places == []  # TASK_B got its VM, TASK_C's request was cancelled: no place is left


def test_a_request_that_continues_a_kept_place_is_mirrored_with_its_first_age(world: World) -> None:
    """Review 1 of dd2b4694: the queue's mirror (`runner.workvm_wait`, read by `agent-runner status` and the doctor
    check `workvm_queue`) names the place's first age, like the admission's ticket and its metric - not the time of
    the request that continues the place after a time-out."""
    world.settings = dataclasses.replace(world.settings, slots=1, queue_seconds=4)
    add_session(world, main_of(TASK), TASK, "working")  # the VM in the one slot is in use: it does not give way

    async def no_time(seconds: float) -> None:
        await asyncio.sleep(0.01)

    async def body(vms: WorkVms) -> list[Any]:
        await vms.request(of(TASK), {"cpus": 4})  # holds the one slot
        with pytest.raises(OperationFailed):
            await vms.request(of(TASK_B), {"cpus": 4})
        began = vms.places[("task", TASK_B)].began
        vms.deps.sleep = no_time
        again = asyncio.ensure_future(vms.request(of(TASK_B), {"cpus": 4}))
        mirrored = None
        for _ in range(500):
            if vms.queue and (mirrored := since_of(world, vms.queue[0].ticket)) is not None:
                break
            await asyncio.sleep(0.01)
        again.cancel()
        await asyncio.gather(again, return_exceptions=True)
        return [began, world.now, mirrored]

    began, now, mirrored = world.run(body)
    assert began < now  # the time-out took the queue time on the world's clock
    assert mirrored == began


def test_a_time_out_is_never_retried_inside_the_operation_also_without_a_queue_time(world: World) -> None:
    """Review of 0e65ecde: with `WORKVM_QUEUE_SECONDS=0` the retry hint is still above the pipeline's 60 s, so the
    operation answers at once instead of being retried three times."""
    world.settings = dataclasses.replace(world.settings, slots=1, queue_seconds=0)
    add_session(world, main_of(TASK), TASK, "working")  # the VM in the one slot is in use: it does not give way

    async def body(vms: WorkVms) -> float | None:
        await vms.request(of(TASK), {"cpus": 4})
        with pytest.raises(OperationFailed) as caught:
            await vms.request(of(TASK_B), {"cpus": 4})
        return caught.value.retry_after

    retry_after = world.run(body)
    assert retry_after is not None
    assert retry_after > 60


def test_parallel_requests_of_one_session_do_not_carry_their_first_age_forward(world: World) -> None:
    """Review of 7fe42228: only the request after a time-out continues a place. Test runs of one session that always
    have one request waiting would otherwise keep the first age for ever and push every other task back; a second run
    that comes while the first waits stands behind the task that came in between."""
    world.settings = dataclasses.replace(world.settings, slots=1, queue_seconds=1000)
    add_session(world, main_of(TASK), TASK, "working")  # the VM in the one slot is in use: it does not give way

    async def no_time(seconds: float) -> None:
        await asyncio.sleep(0.01)

    async def body(vms: WorkVms) -> list[Any]:
        await vms.request(of(TASK), {"cpus": 4})  # holds the one slot
        vms.deps.sleep = no_time
        waiting = []
        for task_id, scope in ((TASK_B, "run"), (TASK_C, "task"), (TASK_B, "run")):
            waiting.append(asyncio.ensure_future(vms.obtain(of(task_id), scope=scope, cpus=4)))
            while len(vms.queue) < len(waiting):
                await asyncio.sleep(0.01)
        order = [waiter.place for waiter in vms.queue]
        for pending in waiting:
            pending.cancel()
        await asyncio.gather(*waiting, return_exceptions=True)
        return [order, sorted(vms.places)]

    order, places = world.run(body)
    run_b = ("run", main_of(TASK_B))
    assert order == [run_b, ("task", TASK_C), run_b]
    assert places == []  # cancelled requests keep no place


def test_a_parallel_request_that_times_out_keeps_no_place_of_its_key(world: World) -> None:
    """Two requests of one session wait at once: the second has a place of its own. When it times out while the key's
    place belongs to the first, nothing is kept for it - the key keeps the first one's place, and that one is kept when
    the first times out."""
    key = ("run", main_of(TASK_B))

    async def body(vms: WorkVms) -> list[Any]:
        first, second = Waiter("00000000000000e1", place=key), Waiter("00000000000000e2", place=key)
        mine, own = vms._place(key), vms._place(key)
        vms._keep_place(second, own)
        after_second = (vms.places[key] is mine, own.kept_until, mine.kept_until)
        vms._keep_place(first, mine)
        return [after_second, vms.places[key] is mine, mine.kept_until is not None]

    after_second, still_first, kept = world.run(body)
    assert after_second == (True, None, None)
    assert (still_first, kept) == (True, True)


def test_a_slot_taken_inside_the_queue_ends_the_place(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Second review of bf842933: a slot taken meanwhile is answered with the same code `timeout` as the queue time-out,
    but it is no time-out of the queue - the place ends and is not left behind as if a request still waited."""
    world.settings = dataclasses.replace(world.settings, slots=1, queue_seconds=4)

    async def taken(db: Any, vm: Any) -> Any:
        raise RunnerError("workvm_exists")

    async def body(vms: WorkVms) -> list[Any]:
        monkeypatch.setattr(records, "insert", taken)
        with pytest.raises(OperationFailed) as conflict:
            await vms.request(of(TASK), {"cpus": 4})
        return [conflict.value.code, conflict.value.message, dict(vms.places), list(vms.queue)]

    code, message, places, queue = world.run(body)
    assert (code, message) == ("timeout", "The work VM slot was taken; try again.")
    assert places == {}
    assert queue == []


def test_the_answer_of_a_time_out_estimates_from_the_admissions_of_the_last_half_hour(world: World) -> None:
    """The estimate is the place times the mean interval of the work VMs admitted in the last 30 minutes - or, when
    none was admitted, says that there is no estimate instead of inventing one."""
    world.settings = dataclasses.replace(world.settings, slots=1, queue_seconds=4)
    add_session(world, main_of(TASK), TASK, "working")  # the VM in the one slot is in use: it does not give way

    async def body(vms: WorkVms) -> list[str]:
        clock = [0.0]
        vms.deps.admission.clock = lambda: clock[0]
        vms.deps.admission.born = -3600.0
        await vms.request(of(TASK), {"cpus": 4})  # one VM admitted at 0 s
        clock[0] = 1500.0
        with pytest.raises(OperationFailed) as estimated:
            await vms.request(of(TASK_B), {"cpus": 4})
        clock[0] = 4000.0  # that admission is older than half an hour now
        with pytest.raises(OperationFailed) as unknown:
            await vms.request(of(TASK_C), {"cpus": 4})
        return [str(estimated.value.message), str(unknown.value.message)]

    estimated, unknown = world.run(body)
    assert "at the rate of the last 30 minutes (1 started) the turn comes in about 30 minutes" in estimated
    assert "no VM of this kind started on this device in the last 30 minutes, so no estimate" in unknown
    assert "Place 1 of 1" in unknown  # TASK_B's kept place does not wait now: it is not counted


def test_a_kept_place_ends_with_its_session_or_after_the_kept_time(world: World) -> None:
    """A kept place outlives the wait its answer asks for before the next request (`retry_after`) and ends a queue time
    after it when nobody took it up; it ends at once with its session."""
    world.settings = dataclasses.replace(world.settings, slots=1, queue_seconds=4)
    add_session(world, main_of(TASK), TASK, "working")  # the VM in the one slot is in use: it does not give way

    async def body(vms: WorkVms) -> list[Any]:
        await vms.request(of(TASK), {"cpus": 4})
        for task_id in (TASK_B, TASK_C):
            with pytest.raises(OperationFailed) as timed_out:
                await vms.request(of(task_id), {"cpus": 4})
        kept = sorted(vms.places)
        await vms.session_ended(of(TASK_B))
        after_end = sorted(vms.places)
        world.now += timedelta(seconds=(retry_after := float(timed_out.value.retry_after or 0)) + 1)
        vms._place(None)
        after_wait = sorted(vms.places)
        world.now += timedelta(seconds=4)  # a queue time after that wait: past the kept time of TASK_C's place
        vms._place(None)
        return [kept, after_end, retry_after, after_wait, sorted(vms.places)]

    kept, after_end, retry_after, after_wait, expired = world.run(body)
    assert kept == [("task", TASK_B), ("task", TASK_C)]
    assert after_end == [("task", TASK_C)]
    assert retry_after == 4 + 61
    assert after_wait == [("task", TASK_C)]  # still kept when the session asks again as its answer said
    assert expired == []


def test_a_place_is_kept_for_a_session_that_asks_again_after_the_wait_its_answer_names(world: World) -> None:
    """2026-12-07: one session asked five times in 80 minutes and stood at the back of a queue of 39 to 68 each time; a
    place kept only as long as the wait before asking again was gone when it asked. The session waits as the answer
    asks (`retry_after`): its place is still there, its new request goes ahead of a request that came meanwhile, and
    the answer named the device by the name its organization gave it and how long the place is kept."""
    world.settings = dataclasses.replace(world.settings, slots=1, queue_seconds=60)
    add_session(world, main_of(TASK), TASK, "working")  # the VM in the one slot is in use: it does not give way

    places: list[dict[tuple[str, str], Any]] = []
    kept_while_named: list[bool] = []

    async def named(org_id: str) -> str | None:
        # review 1 of 4c4177b5: the name is read before the place is kept - no await between the keep and the raise
        kept_while_named.extend(place.kept_until is not None for place in places[0].values())
        return "Example device" if org_id == ORG else None

    async def no_time(seconds: float) -> None:  # the waits from here on take no time of the world's clock
        await asyncio.sleep(0.01)

    async def body(vms: WorkVms) -> list[Any]:
        vms.deps.device_name = named
        places.append(vms.places)
        await vms.request(of(TASK), {"cpus": 4})  # holds the one slot
        with pytest.raises(OperationFailed) as timed_out:
            await vms.request(of(TASK_B), {"cpus": 4})
        first = vms.places[("task", TASK_B)]
        world.now += timedelta(seconds=float(timed_out.value.retry_after or 0))  # it waits as the answer asks
        vms.deps.sleep = no_time
        other = asyncio.ensure_future(vms.request(of(TASK_C), {"cpus": 4}))
        await until(lambda: len(vms.queue) == 1, "the request of another task waits")
        again = asyncio.ensure_future(vms.request(of(TASK_B), {"cpus": 4}))
        await until(lambda: len(vms.queue) == 2, "the request asked again waits")
        order = [waiter.place for waiter in vms.queue]
        continued = vms.places[("task", TASK_B)] is first and first.kept_until is None
        for pending in (again, other):
            pending.cancel()
        await asyncio.gather(again, other, return_exceptions=True)
        return [timed_out.value, order, continued]

    error, order, continued = world.run(body)
    assert error.retry_after == 60 + 61
    expected = 'The device "Example device" is busy: no work VM could start yet (waited 1 minute).'
    assert error.message.startswith(expected)
    assert kept_while_named == [False]  # TASK_B's place, not yet kept while the name was read
    assert "The place is kept for 3 minutes: request again within that time and the request continues" in error.message
    assert order == [("task", TASK_B), ("task", TASK_C)]  # the place asked again goes first
    assert continued is True


def test_an_unreadable_device_name_leaves_the_answer_as_it_is(world: World) -> None:
    """The name of the device cannot be read (not enrolled, the store away): the time-out still answers, naming "this
    device", and the log says why."""
    world.settings = dataclasses.replace(world.settings, slots=1, queue_seconds=4)
    add_session(world, main_of(TASK), TASK, "working")  # the VM in the one slot is in use: it does not give way

    async def unreadable(org_id: str) -> str | None:
        raise RuntimeError(org_id)

    async def body(vms: WorkVms) -> OperationFailed:
        vms.deps.device_name = unreadable
        await vms.request(of(TASK), {"cpus": 4})
        with pytest.raises(OperationFailed) as timed_out:
            await vms.request(of(TASK_B), {"cpus": 4})
        return timed_out.value

    error = world.run(body)
    assert error.code == "timeout"
    assert (error.message or "").startswith("This device is busy: no work VM could start yet")
    assert "runner.workvm device_name_failed error=RuntimeError" in world.logs


@pytest.mark.parametrize(
    ("label", "named"),
    [
        ("Büro 3", 'the device "Buro 3"'),
        ("Rack\tA", 'the device "Rack?A"'),
        ("東京", "this device"),
        (None, "this device"),
    ],
)
def test_the_device_is_named_in_printable_ascii(world: World, label: str | None, named: str) -> None:
    """The messages that name the device are printable ASCII (`output_workvm_starting.message`, the operation's
    message), while a device label may hold any letter: accents are dropped, a control character becomes `?`, and a
    label with nothing left is "this device"."""

    async def body(vms: WorkVms) -> str:
        async def name(_org_id: str) -> str | None:
            return label

        vms.deps.device_name = name
        return await vms._device(ORG)

    assert world.run(body) == named


def test_a_call_answers_unavailable_while_the_stopped_vm_waits_for_its_slot(world: World) -> None:
    world.settings = dataclasses.replace(world.settings, slots=1, queue_seconds=2)
    add_session(world, main_of(TASK_B), TASK_B, "working")  # the VM in its slot is in use: it does not give way

    async def body(vms: WorkVms) -> CallFailed:
        await vms.request(of(TASK), {"cpus": 4})
        await vms.stop(await vm_of(vms, TASK), reason="idle")
        await vms.request(of(TASK_B), {"cpus": 4})
        with pytest.raises(CallFailed) as caught:
            await vms.call(None, of(TASK), "workvm_exec", {"cpus": 4, "command": "true", "sync": "none"})
        return caught.value

    failed = world.run(body)
    assert failed.error == "unavailable"
    assert failed.message.startswith("The stopped work VM could not start yet:")
    assert by_task(world)[TASK]["state"] == "stopped"


def test_a_stopped_vm_whose_slot_another_vm_holds_is_released(world: World) -> None:
    """2026-12-16 (`workvm.release` ended `upstream_error`): the release of a stopped VM whose slot another VM took
    deletes it without marking it `deleting`, a state that holds the slot. Red before: the mark violated the unique
    index `workvm_slot_held`, the release failed and the stopped VM stayed for good."""
    world.settings = dataclasses.replace(world.settings, slots=1)
    add_session(world, main_of(TASK_B), TASK_B, "working")

    async def body(vms: WorkVms) -> dict[str, Any]:
        await vms.request(of(TASK), {"cpus": 4})
        await vms.stop(await vm_of(vms, TASK), reason="idle")
        await vms.request(of(TASK_B), {"cpus": 4})  # the only slot, the stopped VM's
        return await vms.release(of(TASK), {})

    answer = world.run(body)
    assert answer["released"] is True
    assert TASK not in by_task(world)
    assert by_task(world)[TASK_B]["state"] == "running"
    assert [row["delete_reason"] for row in rows(world) if row["task_id"] == TASK] == ["released"]
    assert ("deleted", "released") in states(world)
    assert any("reason=released slot_held=true" in line for line in world.logs)


async def parked(vms: WorkVms, *, slot_taken: bool = True) -> WorkVm:
    """TASK's VM stopped; with `slot_taken`, TASK_B's busy VM in its slot (the device's only one)."""
    await vms.request(of(TASK), {"cpus": 4})
    await vms.stop(await vm_of(vms, TASK), reason="idle")
    if slot_taken:
        await vms.request(of(TASK_B), {"cpus": 4})
    return await vm_of(vms, TASK)


@pytest.fixture
def one_slot(world: World) -> World:
    world.settings = dataclasses.replace(world.settings, slots=1, queue_seconds=60)
    add_session(world, main_of(TASK_B), TASK_B, "working")
    return world


def test_a_stopped_vm_that_lima_did_not_delete_stays_and_its_release_says_so(one_slot: World) -> None:
    """Lima fails to delete a stopped VM whose slot another VM holds: the row stays `stopped` without a reason (it was
    never marked `deleting`), the release answers `upstream_error` instead of `released`, and the next release with
    Lima back deletes it."""

    async def body(vms: WorkVms) -> tuple[OperationFailed, dict[str, Any]]:
        vm = await parked(vms)
        one_slot.fail.add("delete")
        with pytest.raises(OperationFailed) as refused:
            await vms.release(of(TASK), {})
        assert vm.id not in vms.parked_deleting
        current = await records.get(vms.deps.db, vm.id)
        assert current is not None
        assert (current.state, await records.delete_reason(vms.deps.db, vm.id)) == ("stopped", None)
        one_slot.fail.discard("delete")
        return refused.value, await vms.release(of(TASK), {})

    refused, released = one_slot.run(body)
    assert (refused.code, refused.message) == ("upstream_error", RELEASE_FAILED)
    assert released["released"] is True
    assert TASK not in by_task(one_slot)
    assert any("runner.workvm release_failed" in line for line in one_slot.logs)


@pytest.mark.parametrize("why", ["renewed", "guarding", "guarded during the look"])
def test_a_stopped_vm_whose_slot_is_held_goes_only_as_it_still_is(
    one_slot: World, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    """Review 2 of #3254, the path without a mark (`parked_deleting`): the time of the stop was renewed during the pass,
    a round of the network guard has not renewed it yet while the boundary holds again, or one did right after the store
    read the row (Review 1 of #3330)."""

    async def body(vms: WorkVms) -> list[str]:
        vm = await parked(vms)
        one_slot.now += timedelta(minutes=1)  # a renewed time differs; TASK_B's VM is not idle yet
        found: list[str] = []
        if why == "guarding":

            async def round_of(_stopped: list[str], _removed: list[str]) -> None:
                one_slot.boundary = True
                found.extend(await vms.idle_pass())

            vms._guard_all = round_of  # type: ignore[method-assign,assignment]
            one_slot.boundary = False
            await vms.guard_pass()
        elif why == "guarded during the look":
            get, looks = records.get, 0

            async def read_before_the_round(db: Any, workvm_id: str) -> WorkVm | None:
                nonlocal looks
                looks += 1
                old = await get(db, workvm_id)
                if looks == 2:  # the look right before `parked_deleting`; the round is over when it answers
                    vms.guard_rounds += 1
                    await records.update(db, vm.id, expect=("stopped",), stopped_at=one_slot.now)
                return old

            monkeypatch.setattr(records, "get", read_before_the_round)
            found = await vms.idle_pass()
            assert looks >= 2
        else:
            holds = vms._boundary_holds

            async def renewed() -> bool:
                await records.update(vms.deps.db, vm.id, expect=("stopped",), stopped_at=one_slot.now)
                return await holds()

            vms._boundary_holds = renewed  # type: ignore[method-assign]
            found = await vms.idle_pass()
        assert vm.id not in vms.parked_deleting
        return [workvm_id for workvm_id in found if workvm_id == vm.id]

    changed = one_slot.run(body)
    assert not any(name == "delete" for name, _ in one_slot.calls)
    assert by_task(one_slot)[TASK]["state"] == "stopped"
    assert changed == []


def test_a_short_disk_quota_does_not_loop_on_a_stopped_vm_that_lima_keeps(world: World) -> None:
    """The disk room is short and the oldest stopped VM's slot is held by another VM while Lima fails to delete it:
    it stays stopped, and the waiting request asks Lima again only at its next wake, not in a tight loop (Review 1 of
    #1401: 231 deletions in 2 s)."""
    world.settings = dataclasses.replace(world.settings, slots=3, queue_seconds=2)
    add_session(world, main_of(TASK_B), TASK_B, "working")
    add_session(world, main_of(TASK_E), TASK_E, "working")

    async def body(vms: WorkVms) -> tuple[str, str]:
        await vms.request(of(TASK), {"cpus": 4})
        stopped = await vm_of(vms, TASK)
        await vms.stop(stopped, reason="idle")
        await vms.request(of(TASK_B), {"cpus": 4})
        await vms.request(of(TASK_C), {"cpus": 4})
        await vms.request(of(TASK_E), {"cpus": 4})  # the stopped VM's slot, the last one free
        assert (await vm_of(vms, TASK_E)).slot == stopped.slot
        await vms.release(of(TASK_C), {})  # a slot is free again; the disk of 2 running VMs and the stopped one is not
        world.disk_free_gib, world.disk_written_gib = 120, 30  # what is left is less than the reserve and a start
        world.fail.add("delete")
        with pytest.raises(OperationFailed) as waited:
            await vms.request(of(TASK_D), {"cpus": 4})
        return stopped.id, waited.value.code

    stopped_id, code = world.run(body)
    assert code == "timeout"
    failed = [line for line in world.logs if f"runner.workvm delete_failed workvm_id={stopped_id}" in line]
    assert 1 <= len(failed) <= 5
    assert [(row["state"], row["delete_reason"]) for row in rows(world) if row["task_id"] == TASK] == [
        ("stopped", None)
    ]


def test_a_resume_waits_while_its_stopped_vm_is_being_deleted(one_slot: World) -> None:
    """While a stopped VM is deleted with its slot held by another VM (`parked_deleting`), its resume takes nothing,
    also once the slot is free: it waits, here until its queue time ends, and the VM stays stopped."""

    async def body(vms: WorkVms) -> OperationFailed:
        vm = await parked(vms, slot_taken=False)
        vms.parked_deleting.add(vm.id)
        with pytest.raises(OperationFailed) as waited:
            await vms.request(of(TASK), {"cpus": 4})
        return waited.value

    assert one_slot.run(body).code == "timeout"
    assert by_task(one_slot)[TASK]["state"] == "stopped"


def test_a_stopped_vm_that_started_meanwhile_is_not_marked(one_slot: World) -> None:
    """The stopped VM started after its deletion read it (`_mark_deleting` under the slot lock looks again): it is
    neither marked nor remembered as being deleted."""

    async def body(vms: WorkVms) -> bool | None:
        vm = await parked(vms, slot_taken=False)
        await records.update(vms.deps.db, vm.id, state="starting")
        found = await vms._mark_deleting(vm, "released")
        assert vm.id not in vms.parked_deleting
        return found

    assert one_slot.run(body) is None
    assert [(row["state"], row["delete_reason"]) for row in rows(one_slot) if row["task_id"] == TASK] == [
        ("starting", None)
    ]


def test_a_stopped_vm_of_an_owned_scope_goes_while_another_vm_holds_its_slot(one_slot: World) -> None:
    """A VM of an owned scope (a test run, a browser, a login, a CI job) is deleted like a work VM while another VM
    holds its slot."""

    async def body(vms: WorkVms) -> bool:
        vm = await parked(vms)
        with psycopg.connect(one_slot.dsn, autocommit=True) as conn:
            conn.execute(  # an owned VM names its session
                "UPDATE runner.workvm SET scope = %s, session_id = %s WHERE id = %s", (RUN_SCOPE, main_of(TASK), vm.id)
            )
        owned = await records.get(vms.deps.db, vm.id)
        assert owned is not None
        return await vms.delete(owned, reason="failed")

    assert one_slot.run(body) is True
    assert any("reason=failed slot_held=true" in line for line in one_slot.logs)


def test_a_stopped_vm_whose_slot_is_free_is_marked_deleting_as_before(one_slot: World) -> None:
    """A stopped VM whose slot no other VM holds is marked `deleting` before Lima deletes it, as before."""

    async def body(vms: WorkVms) -> dict[str, Any]:
        await parked(vms, slot_taken=False)
        one_slot.fail.add("delete")
        return await vms.release(of(TASK), {})

    assert one_slot.run(body)["released"] is True
    assert [(row["state"], row["delete_reason"]) for row in rows(one_slot) if row["task_id"] == TASK] == [
        ("deleting", "released")
    ]


def test_a_short_disk_quota_deletes_the_oldest_stopped_vm_visibly(world: World) -> None:
    world.disk_free_gib, world.disk_written_gib = 120, 45  # two disks leave less than the reserve and a start

    async def body(vms: WorkVms) -> dict[str, Any]:
        await vms.request(of(TASK), {"cpus": 4})
        await vms.request(of(TASK_B), {"cpus": 4})
        await vms.stop(await vm_of(vms, TASK), reason="idle")  # its slot is free, its disk is not
        return await vms.request(of(TASK_C), {"cpus": 4})

    assert world.run(body)["created"] is True
    [gone] = [row for row in rows(world) if row["state"] == "deleted"]
    assert (gone["task_id"], gone["delete_reason"]) == (TASK, "idle")
    assert ("deleted", "idle") in states(world)


# -- reconciliation (Soll 4) -----------------------------------------------------------------------------------------


def test_the_start_reconciliation_resolves_every_assignment_left_over(world: World) -> None:
    async def body(vms: WorkVms) -> set[int]:
        await vms.request(of(TASK), {"cpus": 4})
        await vms.request(of(TASK_B), {"cpus": 4})
        await vms.stop(await vm_of(vms, TASK_B), reason="idle")
        await records.wait_add(vms.deps.db, "00000000000000aa", None, START)  # a request of the old daemon
        fresh = WorkVms(vms.deps)  # the restarted runner
        mine = Waiter("00000000000000bb")
        fresh.queue.append(mine)  # obtained while the test runs were reconciled
        await records.wait_add(vms.deps.db, mine.ticket, None, START)
        await fresh.reconcile()
        return await records.used_slots(vms.deps.db)

    # HOT-42: both VMs go on after the restart - the running one keeps its slot, the stopped one its disk
    assert len(world.run(body)) == 1
    assert sorted((row["state"], row["delete_reason"]) for row in rows(world)) == [
        ("running", None),
        ("stopped", None),
    ]
    assert "runner.workvm waits_cleared count=1" in world.logs
    assert waits(world) == 1  # the request of the running daemon stays


def test_the_slot_pass_resolves_assignments_without_a_vm(world: World) -> None:
    world.settings = dataclasses.replace(world.settings, slots=4)
    for task_id in (TASK, TASK_B, TASK_C, TASK_D):
        add_session(world, main_of(task_id), task_id, "working")

    async def body(vms: WorkVms) -> tuple[list[str], list[str], list[str]]:
        created = [
            (await vms.request(of(task_id), {"cpus": 4}))["workvm_id"] for task_id in (TASK, TASK_B, TASK_C, TASK_D)
        ]
        _missing, interrupted, _outside, _fine = created
        world.instances.pop((await vm_of(vms, TASK)).lima_name)  # deleted by hand
        await records.update(vms.deps.db, interrupted, state="starting")  # a start nobody finishes
        world.instances[(await vm_of(vms, TASK_C)).lima_name] = "Stopped"  # stopped outside the runner
        changed = await vms.slot_pass()
        return created, changed, await vms.slot_pass()

    (missing, interrupted, outside, fine), changed, again = world.run(body)
    assert sorted(changed) == sorted([missing, interrupted, outside])
    assert again == []  # nothing left to resolve
    by_id = {row["id"]: row for row in rows(world)}
    assert (by_id[missing]["state"], by_id[missing]["delete_reason"]) == ("deleted", "failed")
    assert (by_id[interrupted]["state"], by_id[interrupted]["delete_reason"]) == ("deleted", "failed")
    assert by_id[outside]["state"] == "stopped"  # its disk stays; it starts again when needed
    assert by_id[fine]["state"] == "running"
    assert sum("slot_released" in line for line in world.logs) == 3
    assert any("cause=instance_missing" in line for line in world.logs)
    assert any("cause=start_interrupted" in line for line in world.logs)
    assert any("cause=not_running" in line for line in world.logs)


def test_the_slot_pass_keeps_a_vm_whose_start_ended_while_lima_listed(world: World) -> None:
    """The pass reads the rows, then lists every slot in a thread; a start that ended in between left the queue with
    its VM `running`. The row read before - `starting`, no start in flight any more - must not count as an interrupted
    start: that tore down fresh CI VMs whose job had begun (`vm_lost`, 2026-12-14)."""
    import psycopg  # noqa: PLC0415 - the hook runs in Lima's thread, outside the event loop

    add_session(world, SESSION, TASK, "idle")

    async def body(vms: WorkVms) -> tuple[str, list[str]]:
        ident = (await vms.request(session(), {"cpus": 4}))["workvm_id"]
        await records.update(vms.deps.db, ident, state="starting")  # as the pass reads it while the start runs

        def finished(found: World) -> None:  # the start ends while Lima lists: the row is `running` again
            found.on_list = None
            with psycopg.connect(found.dsn, autocommit=True) as conn:
                conn.execute("UPDATE runner.workvm SET state = 'running' WHERE id = %s", (ident,))

        world.on_list = finished
        return ident, await vms.slot_pass()

    ident, changed = world.run(body)
    assert changed == []
    assert [(row["id"], row["state"]) for row in rows(world)] == [(ident, "running")]
    assert not any("cause=start_interrupted" in line for line in world.logs)


def test_the_slot_pass_finishes_an_interrupted_stop_of_a_running_vm(world: World) -> None:
    add_session(world, SESSION, TASK, "idle")

    async def body(vms: WorkVms) -> list[str]:
        created = await vms.request(session(), {"cpus": 4})
        await records.update(vms.deps.db, created["workvm_id"], state="stopping")
        return await vms.slot_pass()

    assert len(world.run(body)) == 1
    assert [row["state"] for row in rows(world)] == ["running"]
    assert any("slot_settled" in line for line in world.logs)


def test_the_slot_pass_deletes_a_run_vm_that_no_longer_runs(world: World) -> None:
    async def body(vms: WorkVms) -> list[str]:
        run = await vms.obtain(session(), scope="run", cpus=4)
        world.instances[run.lima_name] = "Stopped"
        return await vms.slot_pass()

    assert len(world.run(body)) == 1
    assert [(row["state"], row["delete_reason"]) for row in rows(world)] == [("deleted", "failed")]
    assert states(world) == []  # a run VM is no work VM


def test_the_slot_pass_releases_vms_whose_sessions_all_ended(world: World) -> None:
    world.settings = dataclasses.replace(world.settings, slots=4)
    other = "0193000a-0000-7000-8000-0000000000b2"
    add_session(world, SESSION, TASK, "stopped")
    add_session(world, CHILD, TASK, "failed")
    add_session(world, other, TASK_B, "working")

    async def body(vms: WorkVms) -> tuple[list[str], list[str]]:
        task_vm = await vms.request(session(), {"cpus": 4})
        own = await vms.request(session(CHILD), {"cpus": 4, "scope": "session"})
        await vms.request(session(other, task_id=TASK_B), {"cpus": 4})
        await vms.obtain(session(), scope="run", cpus=4)  # its run ends it, not the slot pass
        return sorted(await vms.slot_pass()), sorted([task_vm["workvm_id"], own["workvm_id"]])

    changed, expected = world.run(body)
    assert changed == expected
    reasons = sorted(row["delete_reason"] for row in rows(world) if row["state"] == "deleted")
    assert reasons == ["session_ended", "session_ended"]
    assert sum("cause=sessions_ended" in line for line in world.logs) == 2


def reasons_of(world: World) -> list[tuple[str, str | None]]:
    return [(row["state"], row["delete_reason"]) for row in rows(world)]


async def task_vm_with_a_job(world: World, vms: WorkVms) -> tuple[str, str]:
    """The task VM with a job running in it: the IDs of both."""
    world.scripts["long"] = (b"", "running", None)
    created = await vms.request(session(), {"cpus": 4})
    job = await vms.call(None, session(), "workvm_exec", {"cpus": 4, "command": "long", "sync": "none"})
    return created["workvm_id"], job["job_id"]


def test_a_task_vm_with_a_job_stays_after_an_end_for_a_move_until_the_job_ended(world: World) -> None:
    """ADR-093 addendum PR-5503: nobody asked the task VM for a job before the end of the session, because another one
    of the task still seemed to keep it. Its row says why it goes, so the slot pass asks it also in a later daemon."""
    add_session(world, CHILD, TASK, "stopped")

    async def body(vms: WorkVms) -> None:
        ident, job = await task_vm_with_a_job(world, vms)
        vms.end_begins(TASK, {CHILD})
        assert await vms.slot_pass() == []  # its end was missed so far
        assert reasons_of(world) == [("running", "session_ended")]
        await vms.session_ended(session(CHILD))
        assert vms.ending == {}
        assert await vms.slot_pass() == []
        assert reasons_of(world) == [("running", "session_ended")]
        assert not any("slot_released" in line for line in world.logs)
        world.helper.jobs[job].state, world.helper.jobs[job].exit_code = "exited", 0
        assert await vms.slot_pass() == [ident]

    world.run(body)
    assert reasons_of(world) == [("deleted", "session_ended")]
    assert sum("runner.workvm kept_for_job" in line for line in world.logs) == 1
    assert sum("cause=sessions_ended" in line for line in world.logs) == 1


def test_a_call_that_begins_during_the_idle_end_leaves_the_hold_of_the_vm(world: World) -> None:
    """The VM is held for a job (`_held_for_jobs`): its live row says why it goes. The job ended and the VM stands idle,
    and a call begins before its deletion is marked, so it stays - with that reason, or the next slot pass would delete
    it with the job the call started."""
    add_session(world, CHILD, TASK, "stopped")

    async def body(vms: WorkVms) -> None:
        ident, job = await task_vm_with_a_job(world, vms)
        vms.end_begins(TASK, {CHILD})
        await vms.session_ended(session(CHILD))
        assert reasons_of(world) == [("running", "session_ended")]
        world.helper.jobs[job].state, world.helper.jobs[job].exit_code = "exited", 0
        world.now += timedelta(seconds=world.settings.idle_seconds)

        async def begins() -> None:
            vms.calls[ident] += 1

        undo = before_the_last_look(vms, begins)
        assert await vms.idle_pass() == []
        undo()
        assert reasons_of(world) == [("running", "session_ended")]
        world.helper.jobs[job].state, world.helper.jobs[job].exit_code = "running", None  # the call starts a job
        vms.calls[ident] -= 1
        assert await vms.slot_pass() == []
        world.helper.jobs[job].state, world.helper.jobs[job].exit_code = "exited", 0
        assert await vms.slot_pass() == [ident]

    world.run(body)
    assert reasons_of(world) == [("deleted", "session_ended")]


def test_a_new_session_of_the_task_takes_over_a_vm_held_for_a_job(world: World) -> None:
    """The mark goes with the need: the next end, which is none for a move, deletes the VM at once as before."""
    add_session(world, CHILD, TASK, "stopped")

    async def body(vms: WorkVms) -> None:
        await task_vm_with_a_job(world, vms)
        vms.end_begins(TASK, {CHILD})
        await vms.session_ended(session(CHILD))
        add_session(world, SESSION, TASK, "working")
        assert await vms.slot_pass() == []
        assert reasons_of(world) == [("running", None)]
        await vms.session_ended(session())

    world.run(body)
    assert reasons_of(world) == [("deleted", "session_ended")]


def set_session(world: World, session_id: str, state: str) -> None:
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        conn.execute("UPDATE runner.session SET state = %s WHERE id = %s", (state, session_id))


@pytest.mark.parametrize("row", ["stopped", "failed", None])
def test_a_session_that_ended_without_its_guest_holds_no_vm_at_a_later_end(world: World, row: str | None) -> None:
    """ADR-093 addendum PR-5608: no guest reports its end, so no teardown runs. The slot pass forgets it, and the
    ordinary end of the task's last session deletes the task VM at once as before."""
    if row is not None:
        add_session(world, CHILD, TASK, row)
    add_session(world, SESSION, TASK, "working")

    async def body(vms: WorkVms) -> None:
        await task_vm_with_a_job(world, vms)
        vms.end_begins(TASK, {CHILD})
        assert await vms.slot_pass() == []
        assert vms.ending == {}
        await vms.session_ended(session())

    world.run(body)
    assert reasons_of(world) == [("deleted", "session_ended")]
    assert not any("kept_for_job" in line for line in world.logs)


@pytest.mark.parametrize(("other", "held"), [("stopping", True), ("idle", False)])
def test_the_hold_of_a_session_that_ended_without_its_guest_outlasts_the_end_of_the_last_other_one(
    world: World, other: str, held: bool
) -> None:
    """The last other session is ending, so the task VM has no mark yet: the hold stays until that session's teardown
    asked for the job. One that is not ending takes the hold away, and its own later end deletes the VM at once."""
    add_session(world, CHILD, TASK, "stopped")
    add_session(world, SESSION, TASK, other)

    async def body(vms: WorkVms) -> None:
        ident, job = await task_vm_with_a_job(world, vms)
        vms.end_begins(TASK, {CHILD})
        assert await vms.slot_pass() == []
        assert vms.ending == ({CHILD: TASK} if held else {})
        assert reasons_of(world) == [("running", None)]
        set_session(world, SESSION, "stopped")
        await vms.session_ended(session())
        if not held:
            return
        assert reasons_of(world) == [("running", "session_ended")]
        assert await vms.slot_pass() == []
        assert vms.ending == {}  # the mark holds the VM from now on
        assert reasons_of(world) == [("running", "session_ended")]
        assert world.helper.jobs[job].state == "running"
        world.helper.jobs[job].state, world.helper.jobs[job].exit_code = "exited", 0
        assert await vms.slot_pass() == [ident]

    world.run(body)
    assert reasons_of(world) == [("deleted", "session_ended")]
    assert sum("runner.workvm kept_for_job" in line for line in world.logs) == int(held)


def test_the_hold_stays_for_a_task_vm_on_another_device_as_well(world: World) -> None:
    """The teardown of the last session ends that VM too, so the hold goes only with the VM."""
    add_session(world, CHILD, TASK, "stopped")
    add_session(world, SESSION, TASK, "stopping")

    async def body(vms: WorkVms) -> None:
        ident = (await vms.request(session(), {"cpus": 4}))["workvm_id"]
        elsewhere = {"remote_placement": TASK_B, "remote_target": TASK_C, "remote_ticket": "ticket"}
        await records.update(vms.deps.db, ident, slot=None, **elsewhere)
        vms.end_begins(TASK, {CHILD})
        await vms.slot_pass()
        assert vms.ending == {CHILD: TASK}
        await records.update(vms.deps.db, ident, state="deleted")
        await vms.slot_pass()
        assert vms.ending == {}

    world.run(body)


@pytest.mark.parametrize("case", ["still_ending", "turn_failed"])
def test_an_end_for_a_move_holds_the_vm_until_the_pass_settled_it(world: World, case: str) -> None:
    """The session is still `stopping`, or the turn of its VM in the pass failed, so the VM has no mark yet."""
    add_session(world, CHILD, TASK, "stopping" if case == "still_ending" else "stopped")

    async def body(vms: WorkVms) -> None:
        await task_vm_with_a_job(world, vms)
        vms.end_begins(TASK, {CHILD})
        delete = vms.delete

        async def broken(*_args: Any, **_kwargs: Any) -> bool:
            raise RuntimeError("store")

        vms.delete = broken  # type: ignore[method-assign]
        assert await vms.slot_pass() == []
        assert vms.ending == {CHILD: TASK}
        assert reasons_of(world) == [("running", None)]
        vms.delete = delete  # type: ignore[method-assign]
        set_session(world, CHILD, "stopped")
        assert await vms.slot_pass() == []
        assert vms.ending == {}

    world.run(body)
    assert reasons_of(world) == [("running", "session_ended")]


def test_a_teardown_beside_the_slot_pass_keeps_its_mark(world: World) -> None:
    """The pass sees the last session `stopping`, so the VM is needed. Before it goes on the session ends, and its
    teardown marks the VM for the job in it: the pass leaves that mark, and the next one leaves the job."""
    add_session(world, SESSION, TASK, "stopping")

    async def body(vms: WorkVms) -> None:
        _ident, job = await task_vm_with_a_job(world, vms)
        vms.end_begins(TASK, {SESSION})
        needed = vms._needed

        async def then_it_ends(vm: WorkVm) -> bool:
            found = await needed(vm)
            if found:
                set_session(world, SESSION, "stopped")
                await vms.session_ended(session())
            return found

        vms._needed = then_it_ends  # type: ignore[method-assign]
        for _ in range(2):
            assert await vms.slot_pass() == []
            assert reasons_of(world) == [("running", "session_ended")]
        assert world.helper.jobs[job].state == "running"

    world.run(body)


@pytest.mark.parametrize(
    ("scope", "own", "other", "cleared"),
    [
        ("task", "stopped", "idle", True),
        ("task", "stopped", "stopping", False),
        ("session", "suspended", "stopped", True),
        ("session", "stopped", "idle", False),  # another session of the task does not use it
    ],
)
def test_only_a_session_that_stays_and_may_use_the_vm_takes_its_mark(
    world: World, scope: str, own: str, other: str, cleared: bool
) -> None:
    add_session(world, CHILD, TASK, own)
    add_session(world, SESSION, TASK, other)

    async def body(vms: WorkVms) -> bool:
        ident = (await vms.request(session(CHILD), {"cpus": 4, "scope": scope}))["workvm_id"]
        vm = await records.update(vms.deps.db, ident, delete_reason="session_ended")
        assert vm is not None
        return await records.unmark(vms.deps.db, vm)

    assert world.run(body) is cleared
    assert reasons_of(world) == [("running", None if cleared else "session_ended")]


def test_an_end_under_way_is_waited_for_before_the_mark_goes(world: World) -> None:
    add_session(world, SESSION, TASK, "working")

    async def body(vms: WorkVms) -> bool:
        ident = (await vms.request(session(), {"cpus": 4}))["workvm_id"]
        vm = await records.update(vms.deps.db, ident, delete_reason="session_ended")
        assert vm is not None
        with psycopg.connect(world.dsn) as conn:
            conn.execute("UPDATE runner.session SET state = 'stopping' WHERE id = %s", (SESSION,))
            unmark = asyncio.ensure_future(records.unmark(vms.deps.db, vm))
            await asyncio.sleep(0.3)
            assert not unmark.done()
        return await unmark

    assert world.run(body) is False
    assert reasons_of(world) == [("running", "session_ended")]


async def while_held[T](world: World, session_id: str, state: str, asked: Coroutine[Any, Any, T]) -> T:
    """`asked` while another transaction holds the change of the session to `state` open: it waits for the commit."""
    with psycopg.connect(world.dsn) as conn:
        conn.execute("UPDATE runner.session SET state = %s WHERE id = %s", (state, session_id))
        answer = asyncio.ensure_future(asked)
        await asyncio.sleep(0.3)
        waited = not answer.done()
    found = await asyncio.wait_for(answer, 5)
    assert waited
    return found


def test_the_slot_pass_waits_for_an_end_under_way_before_it_drops_a_hold(world: World) -> None:
    """The last other session of the task becomes `stopping` in an open transaction. The hold of the child stays, and
    the teardown of that session leaves the VM with its job."""
    add_session(world, CHILD, TASK, "stopped")
    add_session(world, SESSION, TASK, "idle")

    async def body(vms: WorkVms) -> None:
        _ident, job = await task_vm_with_a_job(world, vms)
        vms.end_begins(TASK, {CHILD})
        await while_held(world, SESSION, "stopping", vms._forget_ended([CHILD]))
        assert vms.ending == {CHILD: TASK}
        set_session(world, SESSION, "stopped")
        await vms.session_ended(session())
        assert reasons_of(world) == [("running", "session_ended")]
        assert world.helper.jobs[job].state == "running"

    world.run(body)


def test_an_end_nobody_could_read_waits_for_the_end_under_way(world: World) -> None:
    """The child becomes `stopping` in an open transaction: the sessions that end with it stay in `ending`."""
    add_session(world, CHILD, TASK, "suspended")
    add_session(world, SESSION, TASK, "suspended")

    async def body(vms: WorkVms) -> None:
        vms.end_begins(TASK, {CHILD, SESSION})
        vms.end_unsure(CHILD, {CHILD, SESSION})
        await while_held(world, CHILD, "stopping", vms._settle_unsure())
        assert vms.ending == {CHILD: TASK, SESSION: TASK}
        assert vms.unsure == {}

    world.run(body)


def test_the_task_vm_is_asked_when_the_last_other_session_is_ending_under_way(world: World) -> None:
    add_session(world, CHILD, TASK, "suspended")
    add_session(world, SESSION, TASK, "idle")

    async def body(vms: WorkVms) -> None:
        ident = (await vms.request(session(), {"cpus": 4}))["workvm_id"]
        found = await while_held(world, SESSION, "stopping", vms.ending_with(session(CHILD)))
        assert [vm.id for vm in found] == [ident]

    world.run(body)


@pytest.mark.parametrize("scope", ["task", "session"])
def test_a_vm_whose_last_session_ends_under_way_is_needed_no_more(world: World, scope: str) -> None:
    add_session(world, CHILD, TASK, "stopping")

    async def body(vms: WorkVms) -> bool:
        ident = (await vms.request(session(CHILD), {"cpus": 4, "scope": scope}))["workvm_id"]
        vm = await records.get(vms.deps.db, ident)
        assert vm is not None
        assert await vms._needed(vm) is True
        return await while_held(world, CHILD, "stopped", vms._needed(vm))

    assert world.run(body) is False


def test_a_teardown_waits_for_the_end_of_the_last_other_session_under_way(world: World) -> None:
    """Both sessions of the task end at once: the teardown of the first sees the end of the other and is the last."""
    add_session(world, CHILD, TASK, "stopped")
    add_session(world, SESSION, TASK, "stopping")

    async def body(vms: WorkVms) -> None:
        await vms.request(session(), {"cpus": 4})
        await while_held(world, SESSION, "stopped", vms.session_ended(session(CHILD)))

    world.run(body)
    assert reasons_of(world) == [("deleted", "session_ended")]


@pytest.mark.parametrize(("state", "stays"), [("suspended", True), ("stopping", False), ("stopped", False)])
def test_the_slot_pass_settles_an_end_nobody_could_read(world: World, state: str, stays: bool) -> None:
    """By the row of the child the end was for; a session below it goes or stays with it."""
    add_session(world, CHILD, TASK, state)
    add_session(world, SESSION, TASK, "suspended")

    async def body(vms: WorkVms) -> None:
        vms.end_begins(TASK, {CHILD, SESSION})
        vms.end_unsure(CHILD, {CHILD, SESSION})
        await vms.slot_pass()
        below = {} if stays else {SESSION: TASK}
        assert vms.ending == ({CHILD: TASK} | below if state == "stopping" else below)
        assert vms.unsure == {}
        vms.end_unsure(CHILD, {CHILD, SESSION})
        vms.end_begins(TASK, {SESSION})  # a later end of its own decides for it
        assert vms.unsure == {CHILD: CHILD}

    world.run(body)


def test_a_job_from_before_the_daemon_counts_until_its_vm_says_it_ended(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_session(world, SESSION, TASK, "working")
    world.run(lambda vms: task_vm_with_a_job(world, vms))

    async def body(vms: WorkVms) -> None:  # the next daemon
        assert vms.job_sessions() == set()
        assert await vms.older_vms() is True
        assert vms.older_job(TASK_B, {SESSION}) is False  # a VM of another task
        assert vms.older_job(TASK, {SESSION}) is None
        await until(lambda: vms.older_job(TASK, {SESSION}) is not None, "the VM answered")
        assert vms.older_job(TASK, {SESSION}) is True
        for job in world.helper.jobs.values():
            job.state, job.exit_code = "exited", 0
        monkeypatch.setattr(manager, "OLDER_AGAIN_SECONDS", 0.0)
        await until(lambda: vms.older_job(TASK, {SESSION}) is False, "the VM answered again")
        assert await vms.older_vms() is False

    world.run(body)


def test_a_vm_from_before_the_daemon_nobody_asks_is_forgotten_once_it_is_gone(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A VM of no child placed here is never asked for its jobs, and the look for them ends with it all the same."""
    add_session(world, SESSION, TASK, "working")
    world.run(lambda vms: task_vm_with_a_job(world, vms))

    async def body(vms: WorkVms) -> None:  # the next daemon
        assert await vms.older_vms() is True
        monkeypatch.setattr(manager, "OLDER_AGAIN_SECONDS", 0.0)
        assert await vms.older_vms() is True  # it still runs
        await vms.session_ended(session())
        assert await vms.older_vms() is False

    world.run(body)
    assert reasons_of(world) == [("deleted", "session_ended")]


LISTED = 50


@pytest.mark.parametrize(
    ("known", "ended", "version", "found"),
    [
        (0, LISTED, jobs.LIST_HELPER, False),  # a full list of a helper that names every running job first
        (0, LISTED, jobs.LIST_HELPER - 1, True),  # an older one: a job before its newest may run
        (0, LISTED, None, True),  # no readable version
        (0, LISTED - 1, jobs.LIST_HELPER - 1, False),  # room left: nothing is left out
        (1, LISTED - 1, jobs.LIST_HELPER, False),
        (LISTED, 0, jobs.LIST_HELPER, True),  # full of running jobs of this daemon: a further one may run
    ],
)
def test_a_job_list_that_may_leave_a_running_job_out_counts_as_one(
    known: int, ended: int, version: int | None, found: bool
) -> None:
    """ADR-093 addendum PR-5764: only a list that names every running job says that none of an earlier daemon runs."""
    running = [{"job_id": f"known-{at}", "state": "running"} for at in range(known)]
    listed = [*running, *({"job_id": f"ended-{at}", "state": "exited"} for at in range(ended))]

    async def answer(_vm: Any) -> list[dict[str, Any]]:
        return listed

    async def shell(argv: Any, **_kwargs: Any) -> jobs.ShellResult:
        assert list(argv) == jobs.version_argv()
        return jobs.ShellResult(2, b"", False) if version is None else jobs.ShellResult(0, b"%d\n" % version, False)

    vms = bare(
        _jobs=answer,
        runs={job["job_id"]: run_of(SESSION, "wvm-own") for job in running},
        deps=SimpleNamespace(shell_for=lambda _vm: shell),
    )
    own: Any = SimpleNamespace(id="wvm-own", state="running", remote_placement=None)
    assert asyncio.run(vms._runs_unknown(own)) is found
    # the question before an end counts every running job, also one of this daemon, and such a list as one
    assert asyncio.run(vms.jobs_running([own])) is (found or known > 0)
    # the end after the idle time goes by the jobs the list names
    assert asyncio.run(vms._in_use(own, "idle")) is (known > 0)


@pytest.mark.parametrize("by", ["slot_pass", "teardown"])
def test_a_full_list_of_an_older_helper_keeps_the_vm_after_an_end_for_a_move(world: World, by: str) -> None:
    """ADR-093 addendum PR-5764: the guarded deletion leaves a VM whose list may leave a running job out. It goes once
    the list names every running job and none runs."""
    add_session(world, CHILD, TASK, "stopped")

    async def body(vms: WorkVms) -> None:
        ident = (await vms.request(session(), {"cpus": 4}))["workvm_id"]
        for at in range(LISTED):
            world.helper.jobs[f"j-{at:012x}"] = Job(command="true", state="exited", exit_code=0)
        world.helper_fail["version"] = jobs.ShellResult(0, b"%d\n" % (jobs.LIST_HELPER - 1), False)
        vms.end_begins(TASK, {CHILD})
        if by == "teardown":
            await vms.session_ended(session(CHILD))
        assert await vms.slot_pass() == []
        assert reasons_of(world) == [("running", "session_ended")]
        del world.helper_fail["version"]
        assert await vms.slot_pass() == [ident]

    world.run(body)
    assert reasons_of(world) == [("deleted", "session_ended")]


@pytest.mark.parametrize("scope", ["task", "session"])
@pytest.mark.parametrize("when", ["before the deletion", "before its last look"])
def test_a_deletion_that_backs_off_leaves_the_hold_of_an_end_under_way(world: World, when: str, scope: str) -> None:
    """An end for a move writes its hold before the session is stopped, so that session still seems to stay. A deletion
    that backs off meanwhile leaves the hold, also one written while it looked at the VM: a later daemon knows of the
    end by the row only. Once the end is withdrawn the slot pass takes it off."""
    add_session(world, SESSION, TASK, "idle")
    add_session(world, CHILD, TASK, "idle")

    async def body(vms: WorkVms) -> None:
        who = session(CHILD) if scope == "session" else session()
        ident = (await vms.request(who, {"cpus": 4, "scope": scope}))["workvm_id"]
        vm = await records.get(vms.deps.db, ident)
        assert vm is not None

        async def end() -> None:
            vms.end_begins(TASK, {CHILD})
            await vms.end_marks(TASK, {CHILD})

        async def begins() -> None:
            if when == "before its last look":
                await end()
            vms.calls[ident] += 1

        if when == "before the deletion":
            await end()
        undo = before_the_last_look(vms, begins)
        assert not await vms.retire(vm, reason="idle")
        undo()
        vms.calls.clear()
        assert reasons_of(world) == [("running", "session_ended")]
        vms.end_withdrawn({CHILD})
        assert await vms.slot_pass() == []

    world.run(body)
    assert reasons_of(world) == [("running", None)]


def test_a_full_list_of_an_older_helper_gives_no_room_and_the_idle_pass_ends_the_vm(world: World) -> None:
    """A VM of this device whose list may leave a running job out does not give way, also when the list became full
    after the look. The idle pass goes by the jobs the list names: else the VM would never end."""

    async def body(vms: WorkVms) -> None:
        await vms.request(of(TASK), {"cpus": 4})
        vm = await vm_of(vms, TASK)
        world.now += timedelta(seconds=world.settings.idle_seconds)
        for at in range(LISTED):
            world.helper.jobs[f"j-{at:012x}"] = Job(command="true", state="exited", exit_code=0)
        world.helper_fail["version"] = jobs.ShellResult(0, b"%d\n" % (jobs.LIST_HELPER - 1), False)
        assert await vms.give_way(8192) == 0
        assert not await vms.retire(vm, reason="idle", unless_busy=True)
        assert reasons_of(world) == [("running", None)]
        assert await vms.idle_pass() == [vm.id]

    world.run(body)
    assert reasons_of(world) == [("deleted", "idle")]


@pytest.mark.parametrize("by", ["slot_pass", "teardown"])
def test_the_hold_of_an_end_for_a_move_outlasts_a_restart_before_anything_was_asked(world: World, by: str) -> None:
    """ADR-093 addendum PR-5764: the daemon ends after the stop of the child, before a teardown or a pass marked the
    task VM. The next daemon knows no end for a move, and its slot pass or the teardown of the last session, which was
    `stopping` beside the child, leaves the VM until its job ended."""
    add_session(world, CHILD, TASK, "suspended")
    add_session(world, SESSION, TASK, "stopping")

    async def ends(vms: WorkVms) -> tuple[str, str]:
        found = await task_vm_with_a_job(world, vms)
        vms.end_begins(TASK, {CHILD})
        await vms.end_marks(TASK, {CHILD})
        return found

    ident, job = world.run(ends)
    for session_id in (CHILD, SESSION):
        set_session(world, session_id, "stopped")

    async def body(vms: WorkVms) -> None:  # the next daemon
        assert vms.ending == {}
        if by == "teardown":
            await vms.session_ended(session())
        assert await vms.slot_pass() == []
        assert reasons_of(world) == [("running", "session_ended")]
        assert world.helper.jobs[job].state == "running"
        world.helper.jobs[job].state, world.helper.jobs[job].exit_code = "exited", 0
        assert await vms.slot_pass() == [ident]

    world.run(body)
    assert reasons_of(world) == [("deleted", "session_ended")]


def test_an_end_for_a_move_marks_only_the_vms_it_concerns(world: World) -> None:
    world.settings = dataclasses.replace(world.settings, slots=4)
    add_session(world, CHILD, TASK, "suspended")
    add_session(world, SESSION, TASK, "idle")
    add_session(world, main_of(TASK_B), TASK_B, "idle")

    async def body(vms: WorkVms) -> dict[str, str | None]:
        owners = {
            "task": (session(), "task"),
            "child": (session(CHILD), "session"),
            "other": (session(), "session"),
            "apart": (of(TASK_B), "task"),
        }
        made = {
            name: (await vms.request(who, {"cpus": 4, "scope": scope}))["workvm_id"]
            for name, (who, scope) in owners.items()
        }
        await vms.end_marks(TASK, {CHILD})
        return {name: await records.delete_reason(vms.deps.db, ident) for name, ident in made.items()}

    marked = world.run(body)
    assert marked == {"child": "session_ended", "other": None, "task": "session_ended", "apart": None}


def test_the_mark_of_an_end_for_a_move_goes_only_once_the_end_is_over(world: World) -> None:
    add_session(world, CHILD, TASK, "suspended")
    add_session(world, SESSION, TASK, "idle")

    async def body(vms: WorkVms) -> None:
        await vms.request(session(), {"cpus": 4})
        vms.end_begins(TASK, {CHILD})
        await vms.end_marks(TASK, {CHILD})
        assert await vms.slot_pass() == []
        assert reasons_of(world) == [("running", "session_ended")]
        vms.end_withdrawn({CHILD})
        assert await vms.slot_pass() == []
        assert reasons_of(world) == [("running", None)]

    world.run(body)


def test_the_slot_pass_takes_no_mark_of_an_end_that_began_since_its_look(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pass is about to take off an older mark when the end of a child begins: its mark comes after that."""
    add_session(world, CHILD, TASK, "suspended")
    add_session(world, SESSION, TASK, "idle")
    unmark = records.unmark

    async def body(vms: WorkVms) -> None:
        await vms.request(session(), {"cpus": 4})
        await vms.end_marks(TASK, {CHILD})
        reached, go_on = asyncio.Event(), asyncio.Event()

        async def slowly(db: Any, vm: WorkVm) -> bool:
            reached.set()
            await go_on.wait()
            return await unmark(db, vm)

        monkeypatch.setattr(records, "unmark", slowly)
        look = asyncio.ensure_future(vms.slot_pass())
        await asyncio.wait_for(reached.wait(), 5)
        vms.end_begins(TASK, {CHILD})
        marks = asyncio.ensure_future(vms.end_marks(TASK, {CHILD}))
        await asyncio.sleep(0.1)
        go_on.set()
        await asyncio.gather(look, marks)
        assert reasons_of(world) == [("running", "session_ended")]

    world.run(body)


@pytest.mark.parametrize("unread_again", [False, True])
def test_another_end_that_takes_a_session_while_the_slot_pass_waits_keeps_its_hold(
    world: World, unread_again: bool
) -> None:
    """The pass waits for the row of the child whose end nobody could read. Meanwhile a session below it begins to end
    with another child, whose end may be unread as well: the child stays, and that session's newer hold survives."""
    other = "0193000a-0000-7000-8000-0000000000b2"
    for session_id in (CHILD, SESSION, other):
        add_session(world, session_id, TASK, "suspended")

    async def body(vms: WorkVms) -> None:
        vms.end_begins(TASK, {CHILD, SESSION})
        vms.end_unsure(CHILD, {CHILD, SESSION})
        with psycopg.connect(world.dsn) as conn:
            conn.execute("UPDATE runner.session SET state = 'suspended' WHERE id = %s", (CHILD,))
            settle = asyncio.ensure_future(vms._settle_unsure())
            await asyncio.sleep(0.3)
            assert not settle.done()
            vms.end_begins(TASK, {SESSION})
            if unread_again:
                vms.end_unsure(other, {SESSION})
        await asyncio.wait_for(settle, 5)
        assert vms.ending == {SESSION: TASK}
        assert vms.unsure == ({SESSION: other} if unread_again else {})

    world.run(body)


@pytest.mark.parametrize("owner", ["ended", "idle"])
def test_a_session_vm_keeps_the_hold_only_once_its_own_session_ended(world: World, owner: str) -> None:
    """The turn of the VM of the ended session failed in the pass, so the VM is neither gone nor marked: the hold stays,
    though another session of the task is idle. The session VM of that one needs no hold."""
    add_session(world, CHILD, TASK, "stopped")
    add_session(world, SESSION, TASK, "idle")
    who = session(CHILD) if owner == "ended" else session()

    async def body(vms: WorkVms) -> None:
        ident = (await vms.request(who, {"cpus": 4, "scope": "session"}))["workvm_id"]
        vms.end_begins(TASK, {CHILD})
        delete = vms.delete

        async def broken(*_args: Any, **_kwargs: Any) -> bool:
            raise RuntimeError("store")

        vms.delete = broken  # type: ignore[method-assign]
        assert await vms.slot_pass() == []
        assert reasons_of(world) == [("running", None)]
        assert vms.ending == ({CHILD: TASK} if owner == "ended" else {})
        vms.delete = delete  # type: ignore[method-assign]
        assert await vms.slot_pass() == ([ident] if owner == "ended" else [])
        assert vms.ending == {}

    world.run(body)


@pytest.mark.parametrize("case", ["no_job", "task_closed"])
def test_a_task_vm_goes_at_once_after_an_end_for_a_move(world: World, case: str) -> None:
    """Without a job in it, and with one when the task was closed."""
    add_session(world, CHILD, TASK, "stopped")
    reason = "task_closed" if case == "task_closed" else "session_ended"

    async def body(vms: WorkVms) -> None:
        if case == "no_job":
            await vms.request(session(), {"cpus": 4})
        else:
            await task_vm_with_a_job(world, vms)
        vms.end_begins(TASK, {CHILD})
        await vms.session_ended(session(CHILD), reason=reason)

    world.run(body)
    assert reasons_of(world) == [("deleted", reason)]
    assert not any("kept_for_job" in line for line in world.logs)


def test_no_call_starts_a_job_for_a_session_that_ends_for_a_move(world: World) -> None:
    """A call that may start a job counts from its first step on (`under_way`); once the end began it is refused, and
    when the session stays after all it may start jobs again."""
    add_session(world, SESSION, TASK, "working")
    arguments = {"cpus": 4, "command": "true", "sync": "none"}

    async def body(vms: WorkVms) -> None:
        vms.end_begins(TASK, {SESSION})
        with pytest.raises(CallFailed) as failed:
            await vms.call(None, session(), "workvm_exec", arguments)
        assert (failed.value.error, failed.value.message) == ("unavailable", SESSION_ENDING)
        assert world.started == []
        vms.end_withdrawn({SESSION, CHILD})
        call = asyncio.ensure_future(vms.call(None, session(), "workvm_exec", arguments))
        await asyncio.sleep(0)
        assert vms.under_way({SESSION}, []) is True
        await call
        assert not vms.job_calls

    world.run(body)
    assert len(world.started) == 1


def bare(**fields: Any) -> Any:
    """A `WorkVms` without a device: only what the look for jobs reads."""
    vms: Any = object.__new__(WorkVms)
    vms.runs, vms.starting, vms.queue, vms.hub_calls = {}, {}, [], {}
    vms.job_calls, vms.calls = Counter[str](), Counter[str]()
    for name, value in fields.items():
        setattr(vms, name, value)
    return vms


def run_of(session_id: str, workvm_id: str) -> Any:
    return SimpleNamespace(identity=SimpleNamespace(session_id=session_id), workvm_id=workvm_id)


@pytest.mark.parametrize(
    ("fields", "found"),
    [
        ({}, False),
        ({"runs": {"j": run_of(CHILD, "wvm-other")}}, True),  # a job of the session, wherever it runs
        ({"runs": {"j": run_of(SESSION, "wvm-own")}}, True),  # a job of another session in a VM that goes
        ({"runs": {"j": run_of(SESSION, "wvm-other")}}, False),
        ({"job_calls": Counter({CHILD: 1})}, True),
        ({"job_calls": Counter({SESSION: 1})}, False),
        ({"starting": {("session", CHILD): None}}, True),
        ({"starting": {("session", SESSION): None, ("task", TASK): None}}, False),
        ({"queue": [SimpleNamespace(session_id=CHILD)]}, True),
        ({"hub_calls": {"t": SimpleNamespace(session_id=CHILD)}}, True),
        ({"queue": [SimpleNamespace(session_id=SESSION)]}, False),
        ({"calls": Counter({"wvm-own": 1})}, True),
        ({"calls": Counter({"wvm-other": 1})}, False),
    ],
)
def test_what_counts_as_a_job_under_way(fields: dict[str, Any], found: bool) -> None:
    own: Any = SimpleNamespace(id="wvm-own")
    assert bare(**fields).under_way({CHILD}, [own]) is found


def test_all_vms_are_asked_for_their_jobs_at_once() -> None:
    """Each VM answers only once the other one was asked as well."""

    async def body() -> list[bool]:
        asked: dict[str, asyncio.Event] = {"a": asyncio.Event(), "b": asyncio.Event()}
        busy: set[str] = set()

        async def answer(vm: Any) -> bool:
            asked[vm.id].set()
            await asyncio.gather(*(event.wait() for event in asked.values()))
            return vm.id in busy

        vms = bare(_busy=answer)
        both = [SimpleNamespace(id="a"), SimpleNamespace(id="b")]
        found = [await asyncio.wait_for(vms.jobs_running(both), 5)]
        busy.add("b")
        found.append(await asyncio.wait_for(vms.jobs_running(both), 5))
        return [*found, await vms.jobs_running([])]

    assert asyncio.run(body()) == [False, True, False]


def test_the_slot_pass_leaves_vms_alone_that_are_busy_or_whose_slot_it_cannot_list(world: World) -> None:
    world.settings = dataclasses.replace(world.settings, slots=3)
    for task_id in (TASK, TASK_B, TASK_C):
        add_session(world, main_of(task_id), task_id, "working")

    class Unlisted(FakeLima):
        def list(self) -> list[Instance]:
            raise LimaError("lima_failed", "list", detail='level=fatal msg="no home"')

    async def body(vms: WorkVms) -> list[str]:
        for task_id in (TASK, TASK_B, TASK_C):
            await vms.request(of(task_id), {"cpus": 4})
        locked, starting, unlisted = [await vm_of(vms, task_id) for task_id in (TASK, TASK_B, TASK_C)]
        for vm in (locked, starting, unlisted):
            world.instances.pop(vm.lima_name)
        await records.update(vms.deps.db, starting.id, state="starting")
        vms.queue.append(Waiter("00000000000000cc", slot=starting.slot, workvm_id=starting.id))  # being started
        original = vms.deps.lima_for

        def lima_for(slot: int) -> Any:
            return Unlisted(world, slot) if slot == unlisted.slot else original(slot)

        vms.deps.lima_for = lima_for
        async with vms._lock(locked.id):  # being stopped or deleted
            return await vms.slot_pass()

    assert world.run(body) == []
    assert 'runner.workvm slot_check_failed slot=2 code=lima_failed lima="no home"' in world.logs


def test_a_stop_that_finished_meanwhile_is_not_stopped_again(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    add_session(world, SESSION, TASK, "working")

    async def body(vms: WorkVms) -> list[str]:
        created = await vms.request(session(), {"cpus": 4})
        world.instances[(await vm_of(vms, TASK)).lima_name] = "Stopped"

        async def settled(vm: WorkVm, *, ended: Ended | None) -> None:
            assert ended is not None  # the stop names why a running job ended
            await records.update(vms.deps.db, created["workvm_id"], state="stopped")  # the other stop was first

        monkeypatch.setattr(vms, "_settle_runs", settled)
        return await vms.slot_pass()

    assert world.run(body) == []
    assert states(world) == [("created", None)]
    assert not any("step_failed" in line for line in world.logs)


# -- admitted by the free resources, no fixed cap (extension of the task) --------------------------------------------


def test_new_vms_are_admitted_while_the_free_resources_last(world: World) -> None:
    """No fixed number (ADR-075 addendum 2): with 8 slot accounts, a VM is admitted while the RAM above the reserve
    holds it and the CPU load is below the bound; short of either, the request waits and goes when it is there."""
    world.settings = dataclasses.replace(world.settings, slots=8, queue_seconds=10)
    load = [0.2]

    async def body(vms: WorkVms) -> list[Any]:
        async def cpu() -> float:
            return load[0]

        vms.deps.admission.cpu_load = cpu
        vms.deps.admission.cpu_load_max = 0.85
        world.free_mib = 2 * 8400  # room for two work VMs
        found: list[Any] = []
        for task_id in (TASK, TASK_B):
            found.append((await vms.request(of(task_id), {"cpus": 4}))["created"])
            world.free_mib -= 8192  # the started VM holds its RAM
        with pytest.raises(OperationFailed) as short:
            await vms.request(of(TASK_C), {"cpus": 4})  # no RAM left: waits, then times out
        found.append(short.value.code)
        world.free_mib = 1_000_000
        load[0] = 0.9  # the CPU is busy: waits until the load is down again

        def calm(w: World) -> None:
            load[0] = 0.5

        world.on_sleep = calm
        # a busy CPU holds a work VM back only while another start boots (owner, 2026-12-03): none boots, it goes
        found.append((await vms.request(of(TASK_C), {"cpus": 4}))["created"])
        found.append(len(world.sleeps))
        return found

    assert world.run(body) == [True, True, "timeout", True, 5]  # 5 polls of the time-out, none for the CPU


def test_the_slot_accounts_follow_the_ram() -> None:
    """No setting of a number (ADR-075 addendum 2): the accounts are isolation units, as many as the RAM could hold."""
    from agent_runner.workvm import accounts  # noqa: PLC0415

    reserve = 32768
    # what the admission admits: work VMs of one core (2048 MiB and their host share of 208) in the RAM above the
    # reserve with the bounded overcommit (ADR-364), twice 16
    assert accounts.slot_count(reserve + 16 * 2256, reserve) == 32
    assert accounts.slot_count(reserve + 1000 * 8192, reserve) == accounts.MAX_SLOTS
    assert accounts.slot_count(16384, reserve) == 1  # a small machine still has one


def test_a_waiting_session_with_fewer_active_gets_the_room_first(world: World) -> None:
    """Fewest active first (05 section 3.8): a session refused for lack of capacity keeps its place while the hub
    retries it; with room for one VM only and fewer active sessions than work VMs, no new work VM takes that room. With
    room for both, or once the session started, the work VM goes."""
    from agent_runner.admission import SESSION  # noqa: PLC0415

    world.settings = dataclasses.replace(world.settings, queue_seconds=4, slots=4)
    world.free_mib = 8400  # room for one VM

    async def body(vms: WorkVms) -> list[Any]:
        sessions_active = 0

        async def sessions() -> int:
            return sessions_active

        vms.deps.admission.counters[SESSION] = sessions
        await vms.request(of(TASK_B), {"cpus": 4})  # one work VM is active now
        await vms.deps.admission.refused(SESSION, 8192)
        with pytest.raises(OperationFailed) as held:
            await vms.request(of(TASK), {"cpus": 4})
        world.free_mib = 2 * 8400
        both = (await vms.request(of(TASK), {"cpus": 4}))["created"]
        world.free_mib = 8400
        sessions_active = 5  # more sessions are active than work VMs: the work request goes first now
        third = (await vms.request(of(TASK_C), {"cpus": 4}))["created"]
        await vms.deps.admission.started(SESSION)
        return [held.value.code, both, third, await vms.deps.admission.waiting()]

    assert world.run(body) == ["timeout", True, True, {}]


def test_work_vms_give_way_to_workgroup_vms_only_when_idle(world: World) -> None:
    """Sessions rank first: asked for room, the pool goes first, then idle VMs (deleted `idle`), least recently used
    first. Running work is never ended: a busy VM keeps running; run VMs belong to their run."""
    world.settings = dataclasses.replace(world.settings, slots=5, pool_size=1)

    async def body(vms: WorkVms) -> list[Any]:
        assert await vms.pool_pass() == 1
        for task_id in (TASK, TASK_B, TASK_C):
            await vms.request(of(task_id), {"cpus": 4})  # the first takes the pool entry; two cold clones
        run = await vms.obtain(of(TASK_D), scope="run", cpus=4)
        assert await vms.pool_pass() == 1  # warm again
        world.now += timedelta(seconds=60)
        await vms.call(
            None, of(TASK_C), "workvm_exec", {"cpus": 4, "command": "true", "sync": "none"}
        )  # used later than B
        world.helper.jobs.clear()  # (the fake's job table is shared by all VMs)
        vms.calls[(await vm_of(vms, TASK)).id] += 1  # TASK is busy: a call in progress
        first = await vms.give_way(8192)  # the pool entry is enough
        second = await vms.give_way(8192)  # the idle VM of TASK_B (TASK_C was used later, TASK is busy)
        third = await vms.give_way(3 * 8192)  # TASK_C (idle); TASK is busy and keeps running
        left = await vms.give_way(8192)  # only the busy VM and the run VM are left: both stay
        return [first, second, third, left, (await records.get(vms.deps.db, run.id)).state]  # type: ignore[union-attr]

    assert world.run(body) == [8192, 8192, 8192, 0, "running"]
    found = {row["task_id"]: row["state"] for row in rows(world) if row["task_id"] in (TASK, TASK_B, TASK_C)}
    assert found == {TASK: "running", TASK_B: "deleted", TASK_C: "deleted"}
    assert [change for change in states(world) if change[0] != "created"] == [("deleted", "idle")] * 2  # B, then C
    assert any("gave_way need_mib=24576 released_mib=8192" in line for line in world.logs)


def released_into_the_room(world: World, vms: WorkVms) -> None:
    """What `give_way` ends gives its RAM back to the fake host (the real one measures it)."""
    give_way = vms.give_way

    async def counted(need_mib: int, *, pool: bool = True) -> int:
        released = await give_way(need_mib, pool=pool)
        world.free_mib += released
        return released

    vms.give_way = counted  # type: ignore[method-assign]


def test_an_idle_work_vm_gives_way_before_a_request_waits(world: World) -> None:
    """HOT-50 (ADR-364): nobody waits or is refused while an idle VM could give the room back. The RAM is short for a
    new VM; the idle VM of another task is deleted (`idle`) and the request starts at once. Before, the request waited
    in the queue until it timed out."""
    world.settings = dataclasses.replace(world.settings, slots=4, pool_size=0, queue_seconds=4)

    async def body(vms: WorkVms) -> list[Any]:
        released_into_the_room(world, vms)
        await vms.request(of(TASK_B), {"cpus": 4})
        world.now += timedelta(seconds=world.settings.idle_seconds)
        world.free_mib = 1024  # the host is short of a standard VM
        return [(await vms.request(of(TASK), {"cpus": 4}))["created"], list(by_task(world))]

    assert world.run(body) == [True, [TASK]]
    assert states(world) == [("created", None), ("deleted", "idle"), ("created", None)]
    assert any("gave_way need_mib=7376 released_mib=8192" in line for line in world.logs)


def test_an_idle_work_vm_gives_way_before_a_stopped_vm_waits_to_start_again(world: World) -> None:
    """HOT-50 (ADR-364), the same for a stopped VM that starts again with its disk: the RAM is short, the idle VM of
    another task gives way (deleted, `idle`) and the stopped VM starts at once in its own slot."""
    world.settings = dataclasses.replace(world.settings, slots=4, pool_size=0, queue_seconds=4)

    async def body(vms: WorkVms) -> list[Any]:
        released_into_the_room(world, vms)
        await vms.request(of(TASK), {"cpus": 4})
        assert await vms.stop(await vm_of(vms, TASK), reason="failed")  # left stopped with its disk
        await vms.request(of(TASK_B), {"cpus": 4})
        world.now += timedelta(seconds=world.settings.idle_seconds)
        world.free_mib = 1024  # the host is short of a standard VM
        again = await vms.request(of(TASK), {"cpus": 4})
        return [again["created"], {task_id: row["state"] for task_id, row in by_task(world).items()}]

    assert world.run(body) == [False, {TASK: "running"}]
    ended = [change for change in states(world) if change[0] != "created"]
    assert ended == [("stopped", "failed"), ("deleted", "idle")]
    assert any("gave_way need_mib=7376 released_mib=8192" in line for line in world.logs)


def test_the_pressure_pass_ends_idle_vms_while_the_host_is_short(world: World) -> None:
    """ADR-364: watched while running - when the host's really free memory falls below the reserve, idle work VMs give
    way (pool first, then least recently used); a VM whose job runs counts as idle in the capacity (no guest call) but
    is never ended, and nothing happens while the host has room."""
    world.settings = dataclasses.replace(world.settings, slots=4, pool_size=0)

    async def body(vms: WorkVms) -> list[Any]:
        for task_id in (TASK, TASK_B):
            await vms.request(of(task_id), {"cpus": 4})
        world.helper.jobs.clear()
        world.now += timedelta(seconds=world.settings.idle_seconds)
        calm = await vms.pressure_pass()
        world.helper.jobs["0193000c-0000-7000-8000-000000000002"] = Job(command="sleep 100")  # a job runs in both
        counted = len(await vms.idle(jobs=False))
        asked = len(await vms.idle())
        world.free_mib = -100  # the host is under its reserve
        busy = await vms.pressure_pass()
        world.helper.jobs.clear()
        short = await vms.pressure_pass()
        return [calm, counted, asked, busy, short]

    assert world.run(body) == [0, 2, 0, 0, 8192]
    assert any("pressure short_mib=100 released_mib=8192" in line for line in world.logs)
    assert [change for change in states(world) if change[0] != "created"] == [("deleted", "idle")]  # one was enough


def test_the_pressure_pass_ignores_vms_that_still_settle(world: World) -> None:
    """Review 2 of DFXswiss/agent#1313: the VMs still settling hold back new starts (`free_memory_mib`), but the
    pressure pass judges the memory really free (`real_free_memory_mib`): a room that is short only because of settling
    VMs ends no idle VM, a host really under its reserve still does."""
    world.settings = dataclasses.replace(world.settings, slots=4, pool_size=0)
    # the deps carry `real_free_memory_mib` only when it is set as `world.run` builds them (`World.deps`)
    world.real_free_mib = 12_000

    async def body(vms: WorkVms) -> list[int]:
        await vms.request(of(TASK), {"cpus": 4})
        world.helper.jobs.clear()
        world.now += timedelta(seconds=world.settings.idle_seconds)
        world.free_mib, world.real_free_mib = -4800, 12_000  # short only by the settling VMs
        settling_only = await vms.pressure_pass()
        world.real_free_mib = -100  # the host is really under its reserve
        really_short = await vms.pressure_pass()
        return [settling_only, really_short]

    assert world.run(body) == [0, 8192]
    assert any("pressure short_mib=100 released_mib=8192" in line for line in world.logs)


def test_a_vm_a_working_session_used_seconds_ago_does_not_give_way(world: World) -> None:
    """Review of HOT-32 ("laufende sessions nicht beenden"): a working session between two tool calls keeps its work
    VM - its services, containers and background processes live there. It gives way only once it was not used for
    `WORKVM_IDLE_SECONDS`, or once no working session may use it (here: the session is suspended)."""
    world.settings = dataclasses.replace(world.settings, slots=4, pool_size=0)
    for task_id in (TASK, TASK_B):
        add_session(world, main_of(task_id), task_id, "working")

    async def body(vms: WorkVms) -> list[Any]:
        for task_id in (TASK, TASK_B):
            await vms.request(of(task_id), {"cpus": 4})
        await vms.call(None, of(TASK), "workvm_exec", {"cpus": 4, "command": "true", "sync": "none"})
        world.helper.jobs.clear()  # the job ended: no job and no call in progress
        world.now += timedelta(seconds=5)
        kept = await vms.give_way(2 * 8192)  # both used seconds ago by a working session: none is ended
        with psycopg.connect(world.dsn, autocommit=True) as conn:
            conn.execute("UPDATE runner.session SET state = 'suspended' WHERE id = %s", (main_of(TASK_B),))
        suspended = await vms.give_way(2 * 8192)  # no working session may use TASK_B's VM any more
        world.now += timedelta(seconds=world.settings.idle_seconds)
        world.helper.jobs["0193000c-0000-7000-8000-000000000002"] = Job(command="sleep 100")
        busy = await vms.give_way(8192)  # not used for the idle time, but a job runs in it: it keeps running
        world.helper.jobs.clear()
        idle = await vms.give_way(8192)  # TASK's VM was not used for the idle time
        return [kept, suspended, busy, idle]

    assert world.run(body) == [0, 8192, 0, 8192]
    assert [change for change in states(world) if change[0] != "created"] == [("deleted", "idle")] * 2
    assert sorted(row["task_id"] for row in rows(world) if row["state"] == "deleted") == sorted([TASK, TASK_B])


@pytest.mark.parametrize(("end", "state"), [("retire", "deleted"), ("stop", "stopped")])
def test_an_idle_end_backs_off_from_work_begun_after_the_look(world: World, end: str, state: str) -> None:
    """Both ends of an idle VM: deleted (`retire`), or stopped where the hub keeps its disk (`stop`). The time between
    `give_way`'s look and the end: under the VM's lock the calls and the jobs are checked again and the end backs off,
    so a call or a job begun in between is never ended (its job would be recorded `lost`)."""
    world.settings = dataclasses.replace(world.settings, slots=2, pool_size=0)

    async def body(vms: WorkVms) -> list[Any]:
        await vms.request(of(TASK), {"cpus": 4})
        vm = await vm_of(vms, TASK)
        ends = getattr(vms, end)
        vms.calls[vm.id] += 1  # a call began after the look
        during_call = [await ends(vm, reason="idle", unless_busy=busy) for busy in (True, False)]
        vms.calls[vm.id] -= 1
        world.helper.jobs["0193000c-0000-7000-8000-000000000001"] = Job(command="sleep 100")  # a job began
        during_job = await ends(vm, reason="idle", unless_busy=True)
        assert reasons_of(world) == [("running", None)]
        world.helper.jobs.clear()
        after = await ends(vm, reason="idle", unless_busy=True)
        assert not await ends(vm, reason="idle", unless_busy=True)  # it does not run any more: nothing to end
        return [during_call, during_job, after, (await records.get(vms.deps.db, vm.id)).state]  # type: ignore[union-attr]

    assert world.run(body) == [[False, False], False, True, state]


@pytest.mark.parametrize("reason", ["idle", "session_paused"])
def test_a_vm_stopped_while_its_end_waits_for_the_lock_is_left_to_the_idle_pass(world: World, reason: str) -> None:
    """The boundary guard stops the VM under its lock while `retire` waits for it: `retire` ends only a VM that runs, so
    the stopped one stays while the boundary fails, and the idle pass deletes it once it holds again."""

    async def body(vms: WorkVms) -> list[Any]:
        await vms.request(of(TASK), {"cpus": 4})
        vm = await vm_of(vms, TASK)
        world.boundary = False
        lock = vms._lock(vm.id)
        async with lock:
            ending = asyncio.ensure_future(vms.retire(vm, reason=reason))
            await until(lambda: bool(lock._waiters), "the end waits for the lock")
            world.instances[vm.lima_name] = "Stopped"
            await records.update(vms.deps.db, vm.id, state="stopped", stopped_at=world.now)
        found: list[Any] = [await ending, (await vm_of(vms, TASK)).state, await vms.idle_pass()]
        world.boundary = True
        return [*found, await vms.idle_pass() == [vm.id]]

    assert world.run(body) == [False, "stopped", [], True]


def test_a_call_that_ended_between_the_look_and_the_end_keeps_the_vm(world: World) -> None:
    """`give_way` looks at every VM first and ends them one by one. A working session whose VM is further down the
    list makes a short call (it starts a background process) while an earlier VM is ended; when the call has ended
    nothing runs and no call is in progress, but the VM was used just now: the end backs off (`_unused` under the
    VM's lock)."""
    world.settings = dataclasses.replace(world.settings, slots=4, pool_size=0)
    for task_id in (TASK, TASK_B):
        add_session(world, main_of(task_id), task_id, "working")

    async def body(vms: WorkVms) -> list[Any]:
        for task_id in (TASK, TASK_B):
            await vms.request(of(task_id), {"cpus": 4})
            world.now += timedelta(seconds=1)  # TASK's VM was used first: it is ended first
        world.helper.jobs.clear()
        world.now += timedelta(seconds=world.settings.idle_seconds)  # both unused: both on the list
        retire = vms.retire

        async def ending(vm: Any, **how: Any) -> bool:
            if vm.task_id == TASK:  # while the first VM is ended, TASK_B's session makes a short call
                await vms.call(
                    None, of(TASK_B), "workvm_exec", {"cpus": 4, "command": "nohup sleep 100 &", "sync": "none"}
                )
                world.helper.jobs.clear()  # the call and its job ended: a background process is left
            return await retire(vm, **how)

        vms.retire = ending  # type: ignore[method-assign]
        released = await vms.give_way(2 * 8192)
        return [released, {task_id: row["state"] for task_id, row in by_task(world).items()}]

    assert world.run(body) == [8192, {TASK_B: "running"}]


@pytest.mark.parametrize("end", ["retire", "stop"])
def test_a_call_that_began_while_the_idle_end_looked_at_the_vm_keeps_it(
    world: World, monkeypatch: pytest.MonkeyPatch, end: str
) -> None:
    """A call counts before it reads the VM's state (`call`): one that began before the last look of a deletion, or
    while a stop wrote `stopping`, saw `running`, so the end backs off and the VM is `running` as before."""
    world.settings = dataclasses.replace(world.settings, slots=2, pool_size=0)

    async def body(vms: WorkVms) -> list[Any]:
        await vms.request(of(TASK), {"cpus": 4})
        vm = await vm_of(vms, TASK)
        world.helper.jobs.clear()

        async def begins() -> None:
            vms.calls[vm.id] += 1

        found: list[Any] = []
        for busy in (True, False):
            if end == "retire":
                undo = before_the_last_look(vms, begins)
            else:
                undo = while_written(monkeypatch, begins, "stopping")
            found.append(await getattr(vms, end)(vm, reason="idle", unless_busy=busy))
            undo()
            found.append(reasons_of(world))
            assert vms.calls[vm.id] == 1  # the race was met
            vms.calls[vm.id] = 0
        return found

    assert world.run(body) == [False, [("running", None)]] * 2
    assert states(world) == [("created", None)]
    assert not any(operation in ("delete", "stop") for operation, _ in world.calls)  # its instance runs on


async def starts_a_job(world: World, vms: WorkVms) -> None:
    """A short call of TASK's session: it starts a job that runs on and returns, so no call is in progress after it."""
    world.scripts["long"] = (b"", "running", None)
    await vms.call(None, of(TASK), "workvm_exec", {"cpus": 4, "command": "long", "sync": "none", "wait_seconds": 0})
    assert vms.calls.total() == 0


def before_the_lock(vms: WorkVms, event: Callable[[], Coroutine[Any, Any, None]]) -> Callable[[], None]:
    """`event` happens once, between the look of a pass and the deletion it asks for; the answer undoes the wrapping."""
    retire = vms.retire

    async def late(vm: WorkVm, **named: Any) -> bool:
        await event()
        return await retire(vm, **named)

    def undo() -> None:
        vms.retire = retire  # type: ignore[method-assign]

    vms.retire = late  # type: ignore[method-assign]
    return undo


def while_written(
    monkeypatch: pytest.MonkeyPatch, event: Callable[[], Coroutine[Any, Any, None]], state: str = "deleting"
) -> Callable[[], None]:
    """`event` happens while an end of the VM writes `state` to its row, before the store has it."""
    update = records.update

    async def racing(db: Any, workvm_id: str, **fields: Any) -> Any:
        if fields.get("state") == state:
            await event()
        return await update(db, workvm_id, **fields)

    monkeypatch.setattr(records, "update", racing)
    return lambda: monkeypatch.setattr(records, "update", update)


@pytest.mark.parametrize("when", ["before the lock", "before the last look"])
def test_a_call_that_starts_a_job_and_ends_during_the_idle_pass_keeps_the_vm(world: World, when: str) -> None:
    """Review 2 of #5782: the idle pass found no job, then a short call started one and returned. No call is in progress
    at the deletion, which asks for no jobs again: the call itself tells that the VM is used, and the job runs on."""

    async def body(vms: WorkVms) -> None:
        await vms.request(of(TASK), {"cpus": 4})
        vm = await vm_of(vms, TASK)
        world.now += timedelta(seconds=world.settings.idle_seconds)

        async def event() -> None:
            await starts_a_job(world, vms)

        undo = before_the_lock(vms, event) if when == "before the lock" else before_the_last_look(vms, event)
        assert await vms.idle_pass() == []
        undo()
        assert reasons_of(world) == [("running", None)]
        [job] = world.helper.jobs.values()
        assert (job.state, vms.lost_jobs) == ("running", {})
        job.state, job.exit_code = "exited", 0
        world.now += timedelta(seconds=world.settings.idle_seconds)
        assert await vms.idle_pass() == [vm.id]

    world.run(body)
    assert reasons_of(world) == [("deleted", "idle")]


@pytest.mark.parametrize("when", ["before the lock", "before the last look"])
@pytest.mark.parametrize("use", ["pack", "request"])
def test_a_pack_or_a_request_during_the_idle_pass_keeps_the_vm(
    world: World, tmp_path: Path, use: str, when: str
) -> None:
    """The files of a deployment may exist only in the VM (`pack_into`), and a request answers that the VM runs: both
    count as a tool call does, also when they began and ended between the first look of the pass and the deletion."""

    async def body(vms: WorkVms) -> None:
        await vms.request(of(TASK), {"cpus": 4})
        vm = await vm_of(vms, TASK)
        world.now += timedelta(seconds=world.settings.idle_seconds)
        world.helper.pack = pack_tar({"index.html": b"<html>"})

        async def event() -> None:
            if use == "pack":
                await vms.pack_into(of(TASK), "build", tmp_path / "dir.tar")
            else:
                assert (await vms.request(of(TASK), {"cpus": 4}))["created"] is False

        undo = before_the_lock(vms, event) if when == "before the lock" else before_the_last_look(vms, event)
        assert await vms.idle_pass() == []
        undo()
        assert (reasons_of(world), vms.calls.total()) == ([("running", None)], 0)
        assert await vms.idle_pass() == []  # used just now
        world.now += timedelta(seconds=world.settings.idle_seconds)
        assert await vms.idle_pass() == [vm.id]

    world.run(body)


@pytest.mark.parametrize("use", ["call", "pack", "request"])
def test_a_use_that_begins_while_a_confirmed_end_is_written_is_refused(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, use: str
) -> None:
    """Review 2 of #5782: after the last look nothing keeps the VM any more, so nothing may begin in it, although its
    row still says `running` until the store has the mark."""

    async def body(vms: WorkVms) -> None:
        await vms.request(of(TASK), {"cpus": 4})
        vm = await vm_of(vms, TASK)
        world.now += timedelta(seconds=world.settings.idle_seconds)
        refused: list[str] = []

        async def event() -> None:
            assert reasons_of(world) == [("running", None)]
            try:
                if use == "call":
                    await starts_a_job(world, vms)
                elif use == "pack":
                    await vms.pack_into(of(TASK), "build", tmp_path / "dir.tar")
                else:
                    await vms.request(of(TASK), {"cpus": 4})
            except CallFailed as failed:
                refused.append(failed.message)
            except WorkVmError as error:
                refused.append(error.code)

        undo = while_written(monkeypatch, event)
        assert await vms.idle_pass() == [vm.id]
        undo()
        expected = {"call": manager.NOT_RUNNING, "pack": "workvm_not_running", "request": "workvm_gone"}
        assert refused == [expected[use]]
        assert (world.helper.jobs, vms.refusing, vms.calls, vms.uses) == ({}, set(), Counter(), Counter())

    world.run(body)
    assert reasons_of(world) == [("deleted", "idle")]


@pytest.mark.parametrize("cut", ["before the last look", "at the mark"])
@pytest.mark.parametrize("how", ["store", "crash"])
@pytest.mark.parametrize("by", ["retire", "resize"])
def test_an_end_cut_off_before_it_was_confirmed_is_never_finished(
    world: World, monkeypatch: pytest.MonkeyPatch, by: str, how: str, cut: str
) -> None:
    """Review 2 of #5782: the row was marked `deleting` before the last look, and the sweep, the reconcile step and a
    restart delete such a row without a look of their own. Now a deletion the store or the end of the process cuts off
    leaves the row `running`: a job started meanwhile runs on, in this daemon and in the next one."""
    add_session(world, main_of(TASK), TASK, "working")

    async def body(vms: WorkVms) -> None:
        await vms.request(of(TASK), {"cpus": 4})
        vm = await vm_of(vms, TASK)
        error: type[BaseException] = psycopg.OperationalError if how == "store" else asyncio.CancelledError

        async def cut_off() -> None:
            if cut == "before the last look":
                await starts_a_job(world, vms)
            raise error

        if cut == "before the last look":
            undo = before_the_last_look(vms, cut_off)
        else:
            undo = while_written(monkeypatch, cut_off)
        if by == "retire":
            end = vms.retire(vm, reason="session_paused", unless_busy=True)
        else:
            end = vms.delete(vm, reason="resized", unless_busy=True)
        with pytest.raises(error):
            await end
        undo()
        assert (reasons_of(world), vms.refusing) == ([("running", None)], set())
        if cut == "at the mark":
            await starts_a_job(world, vms)  # the VM is used again at once
        [job] = world.helper.jobs.values()
        assert not await vms.sweep()
        fresh = WorkVms(vms.deps)
        await fresh.reconcile()
        assert not await fresh.sweep()
        assert (reasons_of(world), job.state, len(world.instances)) == ([("running", None)], "running", 1)
        assert (await fresh.ensure_running(vm)).id == vm.id

    world.run(body)
    assert not any(operation == "delete" for operation, _ in world.calls)


async def both_vms(world: World, vms: WorkVms) -> tuple[WorkVm, WorkVm]:
    """TASK's main session has the task VM and works in a VM of its own, which it used; a build lies in each."""
    await vms.request(of(TASK), {"cpus": 4})
    await vms.request(of(TASK), {"cpus": 4, "scope": "session"})
    world.now += timedelta(seconds=1)
    await starts_a_job(world, vms)
    world.helper.jobs.clear()
    world.helper.pack = pack_tar({"index.html": b"<html>"})
    own = await records.for_scope(vms.deps.db, task_id=TASK, session_id=main_of(TASK))
    assert own is not None
    return await vm_of(vms, TASK), own


@pytest.mark.parametrize("restarts", [False, True])
@pytest.mark.parametrize("reason", ["idle", "session_paused"])
def test_a_deployment_never_takes_the_task_vm_for_the_own_vm_that_ended(
    world: World, tmp_path: Path, reason: str, restarts: bool
) -> None:
    """Review 2 of #5782: the own VM of a main session ended by itself while the task VM ran on, and the deployment
    packed the files of the task VM, an older build. The session stays in its own scope, also in the next daemon: the
    deployment is refused, and the next command gets a new VM of its own."""
    world.settings = dataclasses.replace(world.settings, slots=4, pool_size=0)

    async def body(vms: WorkVms) -> None:
        out = tmp_path / "dir.tar"
        task_vm, own = await both_vms(world, vms)
        assert await vms.pack_into(of(TASK), "build", out) == own.id
        assert await vms.retire(own, reason=reason)
        if restarts:
            vms = WorkVms(vms.deps)
        with pytest.raises(WorkVmError) as refused:
            await vms.pack_into(of(TASK), "build", out)
        assert refused.value.code == "workvm_not_running"
        assert await vms.call(None, of(TASK), "workvm_status", {}) == {"workvm": None, "jobs": []}
        await starts_a_job(world, vms)  # the build is made anew
        again = await vms.pack_into(of(TASK), "build", out)
        assert again not in (own.id, task_vm.id)
        with pytest.raises(WorkVmError) as other:  # the second directory of a deployment whose first was in `own`
            await vms.pack_into(of(TASK), "functions", out, of=own.id)
        assert other.value.code == "workvm_not_running"
        assert await vms.pack_into(of(TASK), "functions", out, of=again) == again

    world.run(body)


@pytest.mark.parametrize("restarts", [False, True])
@pytest.mark.parametrize("choice", ["request", "release", "release while it runs", "no own vm"])
def test_a_session_that_chose_the_task_vm_deploys_from_it(
    world: World, tmp_path: Path, choice: str, restarts: bool
) -> None:
    """The other scope: the task VM the session asked for, or went back to by giving up its own, is packed as before;
    so is the only VM of a session that never had one of its own."""
    world.settings = dataclasses.replace(world.settings, slots=4, pool_size=0)

    async def body(vms: WorkVms) -> None:
        world.helper.pack = pack_tar({"index.html": b"<html>"})
        if choice == "no own vm":
            await vms.request(of(TASK), {"cpus": 4})
        else:
            _, own = await both_vms(world, vms)
            if choice != "release while it runs":
                assert await vms.retire(own, reason="idle")
            if choice == "request":
                assert (await vms.request(of(TASK), {"cpus": 4}))["created"] is False
            else:
                released = await vms.release(of(TASK), {"scope": "session"})
                assert released["released"] is (choice == "release while it runs")
        if restarts:
            vms = WorkVms(vms.deps)
        task_vm = await vm_of(vms, TASK)
        assert await vms.pack_into(of(TASK), "build", tmp_path / "dir.tar") == task_vm.id
        status = await vms.call(None, of(TASK), "workvm_status", {})
        assert status["workvm"]["workvm_id"] == task_vm.id

    world.run(body)


def test_a_pack_in_progress_keeps_the_vm(world: World, tmp_path: Path) -> None:
    """Neither the idle pass nor a VM that needs room nor the background pause ends the VM while its files are read."""
    add_session(world, main_of(TASK), TASK, "suspended")

    async def body(vms: WorkVms) -> None:
        await vms.request(of(TASK), {"cpus": 4})
        vm = await vm_of(vms, TASK)
        world.now += timedelta(seconds=world.settings.idle_seconds)
        world.helper.pack = pack_tar({"index.html": b"<html>"})
        shell_for = vms.deps.shell_for
        ended: list[Any] = []

        def watched(of_vm: WorkVm) -> Any:
            shell = shell_for(of_vm)

            async def run(argv: Any, **named: Any) -> Any:
                if "pack" in argv:
                    ended.append(await vms.idle_pass())
                    ended.append(await vms.give_way(8192, pool=False))
                    ended.append(await vms.pause(of(TASK), reason="session_paused", when_idle=True))
                    ended.append(await vms.retire(vm, reason="idle"))
                return await shell(argv, **named)

            return run

        vms.deps.shell_for = watched
        await vms.pack_into(of(TASK), "build", tmp_path / "dir.tar")
        assert ended == [[], 0, [], False]
        assert (reasons_of(world), vms.calls.total()) == ([("running", None)], 0)

    world.run(body)


def test_a_pack_whose_vm_ends_before_it_is_read_says_so(world: World, tmp_path: Path) -> None:
    async def body(vms: WorkVms) -> None:
        await vms.request(of(TASK), {"cpus": 4})
        scoped = vms._scoped_vm

        async def ended(session: LocalSession, scope: str | None = None) -> WorkVm | None:
            found = await scoped(session, scope)
            assert found is not None
            assert await vms.retire(found, reason="idle")
            return found

        vms._scoped_vm = ended  # type: ignore[method-assign]
        with pytest.raises(WorkVmError) as refused:
            await vms.pack_into(of(TASK), "build", tmp_path / "dir.tar")
        assert refused.value.code == "workvm_not_running"
        assert (vms.calls, vms.uses) == (Counter(), Counter())

    world.run(body)


def test_a_vm_whose_last_use_is_newer_than_the_look_of_the_idle_pass_stays(world: World) -> None:
    """The pass read the row, then the VM was stopped and started again: its row names the new use."""

    async def body(vms: WorkVms) -> None:
        await vms.request(of(TASK), {"cpus": 4})
        vm = await vm_of(vms, TASK)
        world.now += timedelta(seconds=world.settings.idle_seconds)

        async def event() -> None:
            await records.update(vms.deps.db, vm.id, last_used_at=world.now)

        undo = before_the_lock(vms, event)
        assert await vms.idle_pass() == []
        undo()

    world.run(body)
    assert reasons_of(world) == [("running", None)]


def test_a_use_that_outlives_its_vm_leaves_no_count(world: World) -> None:
    """A call or a mirror in the background may end after its VM went: nothing of it stays in `uses`."""

    async def body(vms: WorkVms) -> None:
        await vms.request(of(TASK), {"cpus": 4})
        vm = await vm_of(vms, TASK)
        with vms._using(vm.id):
            vms._use_begins(vm.id, within=True)
            assert (vms.calls[vm.id], vms.uses[vm.id]) == (2, 2)
            vms._use_ends(vm.id)
            assert (vms.calls[vm.id], vms.uses[vm.id]) == (1, 3)
            assert await vms.delete(vm, reason="released")
            vms._use_begins(vm.id, within=True)  # the mirror of a call that is still under way
            vms._use_ends(vm.id)
        assert (vms.calls, vms.uses) == (Counter(), Counter())
        with vms._using(vm.id), pytest.raises(WorkVmError):  # a call that found the VM before it went
            await vms.ensure_running(vm)
        assert (vms.calls, vms.uses) == (Counter(), Counter())

    world.run(body)


@pytest.mark.parametrize("when", ["during the look at the jobs", "before the last look"])
@pytest.mark.parametrize("by", ["give_way", "free_a_slot"])
def test_a_session_resumed_while_its_vm_gives_way_keeps_it(world: World, by: str, when: str) -> None:
    """A VM used just now gives way only because its session is suspended. The session is resumed after that was looked
    at, without a call yet: the VM stays."""
    main = main_of(TASK)
    add_session(world, main, TASK, "suspended")

    async def body(vms: WorkVms) -> None:
        await vms.request(of(TASK), {"cpus": 4})

        async def gives() -> bool:
            return await vms.give_way(8192, pool=False) > 0 if by == "give_way" else await vms._free_a_slot()

        async def resumed() -> None:
            set_session(world, main, "working")

        in_use = vms._in_use

        async def looked(vm: WorkVm, reason: str, *, listed: bool = True) -> bool:
            await resumed()
            return await in_use(vm, reason, listed=listed)

        if when == "before the last look":
            undo = before_the_last_look(vms, resumed)
            assert not await gives()
            undo()
        else:
            vms._in_use = looked  # type: ignore[method-assign]
            assert not await gives()
            vms._in_use = in_use  # type: ignore[method-assign]
        assert reasons_of(world) == [("running", None)]
        set_session(world, main, "suspended")
        assert await gives()

    world.run(body)
    assert reasons_of(world) == [("deleted", "idle")]


@pytest.mark.parametrize("when", ["before the lock", "before the last look"])
@pytest.mark.parametrize("event", ["call in progress", "short call", "resumed", "other session"])
def test_a_vm_used_again_during_the_background_pause_stays(world: World, event: str, when: str) -> None:
    """Review 2 of #5782: the background pause found no job and no working session. Before the VM goes a call begins, or
    one starts a job and returns, the session is resumed, or another session of the task begins: the VM stays."""
    main = main_of(TASK)
    add_session(world, main, TASK, "suspended")

    async def body(vms: WorkVms) -> None:
        await vms.request(of(TASK), {"cpus": 4})
        vm = await vm_of(vms, TASK)

        async def happens() -> None:
            if event == "call in progress":
                vms.calls[vm.id] += 1
            elif event == "short call":
                await starts_a_job(world, vms)
            elif event == "resumed":
                set_session(world, main, "working")
            else:
                add_session(world, CHILD, TASK, "working")

        undo = before_the_lock(vms, happens) if when == "before the lock" else before_the_last_look(vms, happens)
        assert await vms.pause(of(TASK), reason="session_paused", when_idle=True) == []
        undo()
        assert reasons_of(world) == [("running", None)]
        assert (len(world.instances), vms.lost_jobs) == (1, {})
        vms.calls.clear()
        world.helper.jobs.clear()
        set_session(world, main, "suspended")
        set_session(world, CHILD, "stopped")
        assert await vms.pause(of(TASK), reason="session_paused", when_idle=True) == [vm.id]

    world.run(body)
    assert reasons_of(world) == [("deleted", "session_paused")]


def test_the_background_pause_waits_for_the_suspension_under_way(world: World) -> None:
    """The observer of `suspended` begins the pause before its transaction is committed (`session_state`): the session
    still reads as it was, and that is no resume, so the VM goes."""
    main = main_of(TASK)
    add_session(world, main, TASK, "idle")

    async def body(vms: WorkVms) -> None:
        await vms.request(of(TASK), {"cpus": 4})
        vm = await vm_of(vms, TASK)
        pausing = vms.pause(of(TASK), reason="session_paused", when_idle=True)
        assert await while_held(world, main, "suspended", pausing) == [vm.id]

    world.run(body)
    assert reasons_of(world) == [("deleted", "session_paused")]


def test_an_explicit_pause_ends_the_vm_whatever_runs_in_it(world: World) -> None:
    """Without `when_idle` neither a call, a job nor the state of the session keeps the VM."""
    add_session(world, main_of(TASK), TASK, "working")

    async def body(vms: WorkVms) -> None:
        await vms.request(of(TASK), {"cpus": 4})
        vm = await vm_of(vms, TASK)
        await starts_a_job(world, vms)
        vms.calls[vm.id] += 1
        assert await vms.pause(of(TASK), reason="credit_exhausted") == [vm.id]

    world.run(body)
    assert reasons_of(world) == [("deleted", "credit_exhausted")]


def test_giving_way_takes_only_what_is_needed_and_passes_over_a_vm_that_stopped_meanwhile(world: World) -> None:
    world.settings = dataclasses.replace(world.settings, slots=4, pool_size=2)

    async def body(vms: WorkVms) -> list[Any]:
        filled = await vms.pool_pass() + await vms.pool_pass()  # one entry per pass
        dropped = await vms.give_way(8192)  # one of the two pool entries is enough: the other stays
        kept = len(await records.pool(vms.deps.db))
        await vms.request(of(TASK), {"cpus": 4})
        world.helper.jobs.clear()
        retire = vms.retire

        async def after_a_stop(vm: Any, **how: Any) -> bool:
            assert await vms.stop(vm, reason="failed")  # it stopped between the look and its turn
            return await retire(vm, **how)

        vms.retire = after_a_stop  # type: ignore[method-assign]
        return [filled, dropped, kept, await vms.give_way(8192)]

    assert world.run(body) == [2, 8192, 1, 0]
    assert [row["state"] for row in rows(world)] == ["stopped"]


# -- visible: metrics and status (Soll 5) ----------------------------------------------------------------------------


def test_the_slot_state_and_its_metrics(world: World) -> None:
    world.settings = dataclasses.replace(world.settings, slots=3)

    async def body(vms: WorkVms) -> tuple[SlotState, SlotState | None]:
        await vms.request(of(TASK), {"cpus": 4})
        await vms.request(of(TASK_B), {"cpus": 4})
        await vms.stop(await vm_of(vms, TASK), reason="idle")
        vms.queue.append(Waiter("00000000000000dd"))
        context = SimpleNamespace()
        service.install(context, vms)
        return await vms.slot_state(), await workvm_metrics.slots(context)

    state, measured = world.run(body)
    assert state == SlotState(
        total=3,
        held=1,
        free=2,
        stopped=1,
        waiting=1,
        memory_free_mib=1_000_000,
        cpu_load=0.0,
        disk_used_gib=120,  # two VMs of 4 cores, 15 GiB disk per core
        kinds={"session": (0, 0), "work": (1, 0), "ci": (0, 0)},
    )
    assert measured == state


def test_without_work_vms_there_is_no_slot_state() -> None:
    assert asyncio.run(workvm_metrics.slots(SimpleNamespace())) is None


def test_the_slot_metrics_are_rendered_only_with_work_vms() -> None:
    with_slots = textfile.render(textfile.metrics_of(sample.snapshot(1.0)))
    assert 'agent_runner_workvm_slots{state="held"} 2' in with_slots
    assert 'agent_runner_workvm_slots{state="free"} 2' in with_slots
    assert "agent_runner_workvm_requests_waiting 0" in with_slots
    assert "agent_runner_workvm_stopped 1" in with_slots
    assert f"agent_runner_workvm_memory_free_bytes {16384 * 1024 * 1024}" in with_slots
    assert "agent_runner_workvm_cpu_load_ratio 0.25" in with_slots
    assert f"agent_runner_workvm_disk_used_bytes {150 * 1024**3}" in with_slots
    # the device's admission: active instances and waiting requests per kind (05 section 3.8)
    assert 'agent_runner_admission_active{kind="work"} 2' in with_slots
    assert 'agent_runner_admission_waiting{kind="session"} 0' in with_slots
    without = textfile.render(textfile.metrics_of(dataclasses.replace(sample.snapshot(1.0), workvm_slots=None)))
    slot_metrics = ("agent_runner_workvm_slots", "agent_runner_workvm_requests_waiting", "agent_runner_workvm_stopped",
                    "agent_runner_workvm_memory_free_bytes", "agent_runner_workvm_cpu_load_ratio",
                    "agent_runner_workvm_disk_used_bytes", "agent_runner_admission_")  # fmt: skip
    # the slot metrics go; the start counters (13-work-vm.md section 7) are device counters and stay
    assert not [name for name in slot_metrics if name in without]


def test_a_failing_mirror_row_does_not_hold_the_queue(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(db: Any, ticket: str) -> None:
        raise psycopg.OperationalError("gone")

    monkeypatch.setattr(records, "wait_remove", broken)
    assert world.run(lambda vms: vms.request(of(TASK), {"cpus": 4}))["created"] is True
    assert waits(world) == 1  # the mirror is for display only; the next start of the daemon clears it
