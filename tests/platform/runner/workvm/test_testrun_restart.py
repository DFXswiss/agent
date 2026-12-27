"""A restart of the runner throws no test run away (PR 3021; docs/platform/spec/13-work-vm.md section 12): the run goes
on in its VM, or the platform starts it again with the true reason and the log of the lost run."""

from __future__ import annotations

import asyncio
import dataclasses
import json
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.workvm import lifetime, runkeep, testrun
from agent_runner.workvm.manager import WorkVms
from agent_runner.workvm.testrun import TestRuns as Runs

from .kit import SESSION, START, TASK, WG, World
from .test_testrun import OP, OP_B, PYTEST_FAIL, ctx, events, run_rows, runs_for, vm_rows, world

__all__ = ["world"]  # the fixture

COMMAND = {"cpus": 4, "kind": "unit", "command": "pytest"}
PASSED = b"==== 5 passed in 1.20s ====\n"


def runner(world: World, db: Any) -> tuple[WorkVms, Runs]:
    """A runner process: its own memory over the same store, disk and VMs."""
    vms = WorkVms(world.deps(db))
    runs = runs_for(vms)
    runs.keep = runkeep.Folder(directory=world.tmp / "run-files", log=world.logs.append)
    return vms, runs


def again(operation: str = OP, *, attempt: int = 1, last: bool = False) -> OperationContext:
    """The executor's context of an operation the new runner found `executing`."""
    return dataclasses.replace(ctx(COMMAND, operation), attempt=attempt, resumed=True, last=last)


def operation(
    world: World, operation_id: str = OP, state: str = "executing", *, params: dict[str, Any] = COMMAND
) -> None:
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        conn.execute("DELETE FROM runner.operation WHERE id = %s", (operation_id,))
        conn.execute(
            "INSERT INTO runner.operation (id, session_id, task_id, wg_id, type, state, params, created_at, updated_at)"
            " VALUES (%s, %s, %s, %s, 'test.run', %s, %s::jsonb, %s, %s)",
            (operation_id, SESSION, TASK, WG, state, json.dumps(params), START, START),
        )


async def stopped(runs: Runs, until: Callable[[], object]) -> None:
    """Execute the run and stop the runner once `until` holds, as a rollout does."""
    await runs.reconcile()
    task = asyncio.ensure_future(runs.execute(ctx(COMMAND)))
    while not until():
        assert not task.done()
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def started(world: World, vms: WorkVms) -> None:
    """A runner whose test run's job goes when it stops."""
    operation(world)
    world.scripts["pytest"] = (PYTEST_FAIL, "running", None)
    _, old = runner(world, vms.deps.db)
    await stopped(old, lambda: any(command == "wait" for _vm, command in world.shell_calls))


def ends(world: World, output: bytes = PASSED) -> None:
    (job,) = world.helper.jobs.values()
    job.output, job.state, job.exit_code = PYTEST_FAIL + output, "exited", 0


@pytest.mark.parametrize("bound", [False, True])
def test_a_run_goes_on_in_its_vm_after_a_restart_of_the_runner(world: World, bound: bool) -> None:
    """The cause of the runs lost together: before, the stopping runner deleted the VM and the new one failed the
    operation with `timeout`."""

    async def body(vms: WorkVms) -> tuple[dict[str, Any], list[str]]:
        if bound:
            real = world.deps

            def deps(db: Any) -> Any:
                found = real(db)
                found.run_lifetime = lambda: lifetime.Policy(5400, 60, 60)
                return found

            world.deps = deps  # type: ignore[method-assign]
        await started(world, vms)
        left = [row["state"] for row in (*vm_rows(world), *run_rows(world))]
        new, runs = runner(world, vms.deps.db)
        waiting = asyncio.ensure_future(runs.execute(again()))
        await asyncio.sleep(0.05)
        assert not waiting.done()  # it waits for the look at the runs of the runner before
        assert await runs.reconcile() == 1
        ends(world)
        await new.reconcile()
        return await waiting, left

    result, left = world.run(body)
    assert left == ["running", "running"]
    assert (result["state"], result["reason"], result["exit_code"]) == ("passed", None, 0)
    assert result["tail"] == (PYTEST_FAIL + PASSED).decode()  # the whole output, also from before the restart
    assert len(world.started) == 1
    (row,) = run_rows(world)
    assert (row["run_id"], row["state"]) == (result["run_id"], "passed")
    (vm,) = vm_rows(world)
    assert (vm["state"], vm["delete_reason"]) == ("deleted", "run_ended")
    assert [event["state"] for event in events(world)] == ["running", "passed"]
    assert ("lifetime" in row["result"]) == bound  # the scene's guest is one before the field


def test_the_time_limit_counts_from_the_start_of_the_job_not_from_the_restart(world: World) -> None:
    async def body(vms: WorkVms) -> dict[str, Any]:
        await started(world, vms)
        world.now += timedelta(seconds=testrun.DEFAULT_TIMEOUT)
        _, runs = runner(world, vms.deps.db)
        await runs.reconcile()
        return await runs.execute(again())

    result = world.run(body)
    assert (result["state"], result["reason"]) == ("timed_out", None)
    assert result["tail"] == PYTEST_FAIL.decode()


def test_a_lost_run_names_the_restart_keeps_its_log_and_is_started_again_on_the_same_state(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[OperationFailed, dict[str, Any]]:
        await started(world, vms)
        for name in world.instances:
            world.instances[name] = "Stopped"  # the VM did not outlive the restart (a reboot of the device)
        world.workspace["repos/o/r/later.py"] = b"changed since\n"
        world.scripts["pytest"] = (PASSED, "exited", 0)
        _, runs = runner(world, vms.deps.db)
        assert await runs.reconcile() == 1
        with pytest.raises(OperationFailed) as lost:
            await runs.execute(again())
        return lost.value, await runs.execute(again(attempt=2))

    lost, result = world.run(body)
    assert (lost.code, lost.retryable, lost.message) == ("workvm_unavailable", True, testrun.RESTARTED)
    first, second = run_rows(world)
    assert (first["state"], first["result"]["reason"]) == ("error", "restart")
    assert (second["state"], second["run_id"]) == ("passed", result["run_id"])
    assert first["digest"] == second["digest"]
    assert result["summary"]["passed"] == 5  # the counts are the new run's alone
    assert "reason restart" in result["tail"]
    assert first["run_id"] in result["tail"]
    assert "3 failed, 12 passed" in result["tail"]
    assert result["tail"].endswith(PASSED.decode())


def test_a_run_whose_job_had_not_started_ends_with_the_restart(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        operation(world)
        _, old = runner(world, vms.deps.db)
        gate = asyncio.Event()
        push = old.workvms.push_export

        async def slow(*args: Any) -> Any:
            await gate.wait()
            return await push(*args)

        old.workvms.push_export = slow  # type: ignore[method-assign, assignment]
        await stopped(old, lambda: run_rows(world))

    world.run(body)
    (row,) = run_rows(world)
    assert (row["state"], row["result"]["reason"]) == ("error", "restart")
    assert vm_rows(world)[0]["state"] == "deleted"


def test_a_job_the_vm_no_longer_knows_after_the_restart_is_started_again(world: World) -> None:
    async def body(vms: WorkVms) -> dict[str, Any]:
        await started(world, vms)
        world.helper.jobs.clear()
        world.scripts["pytest"] = (PASSED, "exited", 0)
        _, runs = runner(world, vms.deps.db)
        await runs.reconcile()
        with pytest.raises(OperationFailed, match="workvm_unavailable"):
            await runs.execute(again())
        return await runs.execute(again(attempt=2))

    assert world.run(body)["state"] == "passed"
    assert [row["result"]["reason"] for row in run_rows(world)] == ["restart", None]


def test_a_run_that_had_ended_before_the_restart_is_answered_not_repeated(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[dict[str, Any], dict[str, Any]]:
        operation(world)
        world.scripts["pytest"] = (PASSED, "exited", 0)
        _, old = runner(world, vms.deps.db)
        await old.reconcile()
        before = await old.execute(ctx(COMMAND))  # the runner stops before the operation's end is written
        _, runs = runner(world, vms.deps.db)
        await runs.reconcile()
        return before, await runs.execute(again())

    before, after = world.run(body)
    assert after == before
    assert len(world.started) == 1


def test_without_an_attempt_left_the_lost_run_is_the_answer(world: World) -> None:
    async def body(vms: WorkVms) -> dict[str, Any]:
        await started(world, vms)
        world.instances.clear()
        _, runs = runner(world, vms.deps.db)
        await runs.reconcile()
        return await runs.execute(again(attempt=4, last=True))

    result = world.run(body)
    assert (result["state"], result["reason"]) == ("error", "restart")
    assert result["tail"] == PYTEST_FAIL.decode()
    assert len(world.started) == 1


def test_an_identical_run_joins_the_one_that_goes_on(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[dict[str, Any], dict[str, Any]]:
        await started(world, vms)
        _, runs = runner(world, vms.deps.db)
        await runs.reconcile()
        joined = asyncio.ensure_future(runs.execute(ctx(COMMAND, OP_B)))
        while not any("joined" in line for line in world.logs):
            await asyncio.sleep(0.01)
        ends(world)
        return await runs.execute(again()), await joined

    first, second = world.run(body)
    assert first == second


def test_a_new_heavy_run_waits_for_the_look_at_the_runs_before_and_never_runs_next_to_one_that_goes_on(
    world: World,
) -> None:
    async def body(vms: WorkVms) -> tuple[OperationFailed, dict[str, Any]]:
        await started(world, vms)
        _, runs = runner(world, vms.deps.db)
        other = ctx({**COMMAND, "command": "pytest tests/other.py"}, OP_B)
        fresh = asyncio.ensure_future(runs.execute(other))  # accepted before the restart, never executed
        await asyncio.sleep(0.05)
        assert not fresh.done()
        assert not runs.active
        await runs.reconcile()
        with pytest.raises(OperationFailed) as refused:
            await fresh
        ends(world)
        return refused.value, await runs.execute(again())

    refused, result = world.run(body)
    assert (refused.code, refused.message) == ("limit_exceeded", testrun.second_heavy(result["run_id"]))
    assert result["state"] == "passed"
    assert len(world.started) == 1


def test_a_finished_run_is_answered_as_often_as_the_end_of_its_operation_is_not_stored(world: World) -> None:
    async def body(vms: WorkVms) -> list[dict[str, Any]]:
        await started(world, vms)
        _, runs = runner(world, vms.deps.db)
        await runs.reconcile()
        ends(world)
        return [await runs.execute(again()) for _ in range(3)]  # the pipeline finds it `executing` again

    first, *later = world.run(body)
    assert first["state"] == "passed"
    assert later == [first, first]
    assert len(world.started) == 1


OTHER = {**COMMAND, "command": "pytest tests/other.py"}


def test_a_lost_run_keeps_its_turn_until_it_ran_again(world: World) -> None:
    """A heavy run requested meanwhile took its place, and the platform's second attempt was refused for good."""

    async def body(vms: WorkVms) -> tuple[list[OperationFailed], list[dict[str, Any]]]:
        await started(world, vms)
        world.instances.clear()
        world.scripts["pytest"] = (PASSED, "exited", 0)
        world.scripts["pytest tests/other.py"] = (PASSED, "exited", 0)
        operation(world, OP_B)  # `executing` when the runner looks, but not interrupted
        _, runs = runner(world, vms.deps.db)
        refused = []
        fresh = asyncio.ensure_future(runs.execute(ctx(OTHER, OP_B)))
        await runs.reconcile()
        for attempt in (fresh, runs.execute(again()), runs.execute(ctx(OTHER, OP_B))):
            with pytest.raises(OperationFailed) as failed:
                await attempt
            refused.append(failed.value)
        return refused, [await runs.execute(again(attempt=2)), await runs.execute(ctx(OTHER, OP_B))]

    (early, lost, late), results = world.run(body)
    assert lost.message == testrun.RESTARTED
    for refused in (early, late):
        assert (refused.code, refused.retryable) == ("limit_exceeded", True)
        assert refused.message == testrun.INTERRUPTED
    assert [result["state"] for result in results] == ["passed", "passed"]


def test_an_identical_interrupted_run_that_comes_first_is_not_refused_for_good(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[OperationFailed, dict[str, Any]]:
        await started(world, vms)
        world.instances.clear()
        world.scripts["pytest"] = (PASSED, "exited", 0)
        operation(world, OP_B)  # it had joined the lost run
        _, runs = runner(world, vms.deps.db)
        await runs.reconcile()
        for lost in (OP, OP_B):
            with pytest.raises(OperationFailed, match="workvm_unavailable"):
                await runs.execute(again(lost))
        with pytest.raises(OperationFailed) as refused:
            await runs.execute(again(OP_B, attempt=2))
        assert OP_B in runs.owed
        await runs.execute(again(attempt=2))
        return refused.value, await runs.execute(again(OP_B, attempt=3))

    refused, result = world.run(body)
    assert (refused.retryable, refused.message) == (True, testrun.INTERRUPTED)
    assert result["state"] == "passed"


@pytest.mark.parametrize(
    ("error", "kept"),
    [
        (OperationFailed("timeout", retryable=True), [OP]),
        (OperationFailed("timeout", retryable=True, retry_after=61), []),  # a full queue: the pipeline ends it
        (OperationFailed("workvm_unavailable"), []),
        (RuntimeError(), []),
        (asyncio.CancelledError(), [OP]),
    ],
)
def test_the_turn_ends_when_no_attempt_follows(world: World, error: BaseException, kept: list[str]) -> None:
    async def body(vms: WorkVms) -> None:
        operation(world)
        _, runs = runner(world, vms.deps.db)
        await runs.reconcile()
        with pytest.raises(OperationFailed):
            await runs.execute(again())

        async def refuse(*_args: Any, **_kwargs: Any) -> Any:
            raise error

        runs.workvms.obtain = refuse  # type: ignore[method-assign]
        with pytest.raises(type(error)):
            await runs.execute(again(attempt=2))
        assert list(runs.owed) == kept

    world.run(body)


def test_an_interrupted_light_check_keeps_no_turn(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        operation(world, params={"cpus": 1, "kind": "lint", "command": "ruff check src"})
        _, runs = runner(world, vms.deps.db)
        await runs.reconcile()
        assert not runs.owed

    world.run(body)


@pytest.mark.parametrize("last", [True, False])
def test_the_turn_of_an_interrupted_run_ends_with_its_operation(world: World, last: bool) -> None:
    async def body(vms: WorkVms) -> dict[str, Any]:
        operation(world)  # interrupted before it had a run
        _, runs = runner(world, vms.deps.db)
        await runs.reconcile()
        assert list(runs.owed) == [OP]
        if last:
            with pytest.raises(OperationFailed):
                await runs.execute(again(attempt=4, last=True))
        else:  # its session went, so no executor is called
            operation(world, state="failed")
            await runs.files_pass()
        assert not runs.owed
        world.scripts["pytest tests/other.py"] = (PASSED, "exited", 0)
        return await runs.execute(ctx(OTHER, OP_B))

    assert world.run(body)["state"] == "passed"


def test_interrupted_runs_go_in_one_order_and_never_block_each_other(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        await started(world, vms)
        world.instances.clear()
        operation(world, OP_B)
        with psycopg.connect(world.dsn, autocommit=True) as conn:  # older, but without a run
            conn.execute("UPDATE runner.operation SET created_at = %s WHERE id = %s", (START - timedelta(1), OP_B))
        _, runs = runner(world, vms.deps.db)
        await runs.reconcile()
        assert list(runs.owed) == [OP, OP_B]
        found = frozenset({"example-org/example-repo"})
        runs._check_alone(TASK, OP, found)
        runs._check_alone(TASK, OP_B, None)  # a light check
        runs._check_alone(WG, OP_B, found)  # another task
        with pytest.raises(OperationFailed, match="limit_exceeded"):
            runs._check_alone(TASK, OP_B, found)

    world.run(body)


def test_a_new_run_waits_for_the_look_at_the_runs_before_only_so_long(world: World) -> None:
    """The volume of the slot homes may be away for hours; the session gets an answer that says what is wrong."""

    async def body(vms: WorkVms) -> tuple[OperationFailed, dict[str, Any]]:
        world.scripts["pytest"] = (PASSED, "exited", 0)
        _, runs = runner(world, vms.deps.db)
        runs.settled_seconds = 0.01
        with pytest.raises(OperationFailed) as failed:
            await runs.execute(ctx(COMMAND))
        await runs.reconcile()
        return failed.value, await runs.execute(ctx(COMMAND))

    failed, result = world.run(body)
    assert (failed.code, failed.retryable, failed.message) == ("workvm_unavailable", True, testrun.UNSETTLED)
    assert result["state"] == "passed"


@pytest.mark.parametrize("gone", ["job_seconds", "policy", "job_id", "key"])
def test_a_record_the_new_runner_cannot_read_ends_the_run_with_its_vm(world: World, gone: str) -> None:
    async def body(vms: WorkVms) -> tuple[OperationFailed, list[str]]:
        await started(world, vms)
        _, runs = runner(world, vms.deps.db)
        assert runs.keep is not None
        begun = await runs.keep.get(runkeep.BEGUN, TASK, OP)
        assert begun is not None
        del begun[gone]
        await runs.keep.put(runkeep.BEGUN, TASK, OP, begun)
        await runs.reconcile()
        if gone == "key":  # only the join of an identical run needs it
            ends(world)
            assert (await runs.execute(again()))["state"] == "passed"
            return OperationFailed("workvm_unavailable", message=testrun.RESTARTED), list(runs.active)
        with pytest.raises(OperationFailed) as failed:
            await runs.execute(again())
        return failed.value, list(runs.active)

    failed, active = world.run(body)
    assert (failed.message, active) == (testrun.RESTARTED, [])
    assert vm_rows(world)[0]["state"] == "deleted"
    (row,) = run_rows(world)
    if gone != "key":
        assert (row["state"], row["result"]["reason"]) == ("error", "restart")
        assert row["result"]["log"]["bytes"] == len(PYTEST_FAIL)


def test_a_run_that_goes_on_for_an_operation_that_ended_is_removed_with_its_files(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[int, list[str]]:
        await started(world, vms)
        _, runs = runner(world, vms.deps.db)
        assert runs.keep is not None
        await runs.reconcile()
        await runs.files_pass()
        kept = len(await runs.keep.names())
        operation(world, state="expired")
        await runs.files_pass()
        await runs.files_pass()
        assert not runs.active
        return kept, await runs.keep.names()

    kept, left = world.run(body)
    assert (kept, left) == (2, [])  # the workspace and the record
    (row,) = run_rows(world)
    assert (row["state"], row["result"]["reason"]) == ("error", "restart")
    assert vm_rows(world)[0]["state"] == "deleted"


def test_what_is_kept_is_sealed(world: World) -> None:
    async def body(vms: WorkVms) -> list[bytes]:
        await started(world, vms)
        return [path.read_bytes() for path in (world.tmp / "run-files").iterdir()]

    found = world.run(body)
    assert len(found) == 2
    assert not any(b"assert 1 + 1" in data or b"job_id" in data for data in found)


@pytest.mark.parametrize(("old", "new"), [(0, 10), (10, 10), (8192, 10), (10, 8192), (8192, 8192)])
def test_the_result_of_a_run_started_again_holds_both_logs_within_the_limit(old: int, new: int) -> None:
    result = testrun._told({"run_id": "tr-b", "tail": "n" * new}, {"run_id": "tr-a", "tail": "o" * old})
    tail = result["tail"]
    assert len(tail) <= testrun.TAIL_CHARS
    assert tail.startswith("[platform] Run tr-a ")
    assert tail.endswith("n" * min(new, 1000))
    assert "o" * min(old, testrun.LOST_CHARS) in tail
