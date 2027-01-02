"""A restart of the runner throws no test run away (PR 3021; docs/platform/spec/13-work-vm.md section 12): the run goes
on in its VM, or the platform starts it again with the true reason and the log of the lost run."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import threading
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_runner import bulkio, sealfile
from agent_runner.errors import RunnerError
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.workvm import lifetime, resultfiles, runkeep, sync, testrun
from agent_runner.workvm.jobs import ShellResult
from agent_runner.workvm.manager import WorkVms
from agent_runner.workvm.testrun import TestRuns as Runs

from .kit import SESSION, START, TASK, WG, World, export_tar
from .test_testrun import OP, OP_B, PYTEST_FAIL, ctx, events, reports, run_rows, runs_for, vm_rows, world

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


@pytest.mark.parametrize("lost", [False, True])
def test_after_a_restart_the_hub_hears_whether_the_command_runs(world: World, lost: bool) -> None:
    """ADR-4759: a run that goes on says so once more; one that is started again waits for its new VM first."""
    said: list[tuple[str, str]] = []

    async def body(vms: WorkVms) -> None:
        await started(world, vms)
        new, runs = runner(world, vms.deps.db)
        runs.report = reports(said)
        if lost:
            for name in world.instances:
                world.instances[name] = "Stopped"
            world.scripts["pytest"] = (PASSED, "exited", 0)
        waiting = asyncio.ensure_future(runs.execute(again()))
        await runs.reconcile()
        if lost:
            with pytest.raises(OperationFailed):
                await waiting
            await runs.execute(again(attempt=2))
            return
        ends(world)
        await new.reconcile()
        await waiting

    world.run(body)
    assert said == [(OP, "waiting"), (OP, "running")][0 if lost else 1 :]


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


def test_a_run_whose_runner_dies_after_its_vm_went_is_answered_not_repeated(world: World) -> None:
    async def body(vms: WorkVms) -> dict[str, Any]:
        operation(world)
        world.scripts["pytest"] = (PASSED, "exited", 0)
        _, old = runner(world, vms.deps.db)
        await old.reconcile()

        async def dies(_run: testrun.Run) -> None:
            raise RuntimeError("the runner is gone")

        old._hand_over = dies  # type: ignore[method-assign, assignment]
        with pytest.raises(RuntimeError, match="the runner is gone"):
            await old.execute(ctx(COMMAND))
        assert [row["state"] for row in (*vm_rows(world), *run_rows(world))] == ["deleted", "running"]
        _, runs = runner(world, vms.deps.db)
        assert await runs.reconcile() == 1
        return await runs.execute(again())

    result = world.run(body)
    assert (result["state"], result["reason"], result["exit_code"]) == ("passed", None, 0)
    assert result["tail"] == PASSED.decode()
    assert result["summary"]["passed"] == 5
    assert len(world.started) == 1
    assert [row["state"] for row in run_rows(world)] == ["passed"]
    assert [event["state"] for event in events(world)] == ["running", "passed"]


def test_a_runner_cut_off_before_the_end_was_kept_leaves_the_vm_to_the_next_one(world: World) -> None:
    async def body(vms: WorkVms) -> dict[str, Any]:
        operation(world)
        world.scripts["pytest"] = (PASSED, "exited", 0)
        _, old = runner(world, vms.deps.db)
        await old.reconcile()

        async def cut(*_args: Any, **_kwargs: Any) -> None:
            raise asyncio.CancelledError

        old._keep_end = cut  # type: ignore[method-assign]
        with pytest.raises(asyncio.CancelledError):
            await old.execute(ctx(COMMAND))
        assert [row["state"] for row in (*vm_rows(world), *run_rows(world))] == ["running", "running"]
        _, runs = runner(world, vms.deps.db)
        assert await runs.reconcile() == 1
        return await runs.execute(again())

    result = world.run(body)
    assert (result["state"], result["exit_code"], result["tail"]) == ("passed", 0, PASSED.decode())
    assert len(world.started) == 1
    assert [row["state"] for row in vm_rows(world)] == ["deleted"]


def test_a_kept_end_vm_lost_stays_the_end_and_is_not_repeated(world: World) -> None:
    """A run without an answer since the restart ends `restart` and is started again; one whose end was kept is not."""

    async def body(vms: WorkVms) -> dict[str, Any]:
        await started(world, vms)
        _, runs = runner(world, vms.deps.db)
        assert runs.keep is not None
        begun = await runs.keep.get(runkeep.BEGUN, TASK, OP)
        assert begun is not None
        outcome = testrun.Outcome()
        outcome.end("error", reason="vm_lost")
        ended = {**begun, "ended": testrun._ended(outcome, "last lines", None)}
        assert await runs.keep.put(runkeep.BEGUN, TASK, OP, ended)
        assert await runs.reconcile() == 1
        return await runs.execute(again())

    result = world.run(body)
    assert (result["state"], result["reason"], result["tail"]) == ("error", "vm_lost", "last lines")
    assert (result["duration_ms"], len(world.started)) == (0, 1)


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
    assert (kept, left) == (4, [])  # the workspace, its digest, the record and the end of the output
    (row,) = run_rows(world)
    assert (row["state"], row["result"]["reason"]) == ("error", "restart")
    assert vm_rows(world)[0]["state"] == "deleted"


def test_what_is_kept_is_sealed(world: World) -> None:
    async def body(vms: WorkVms) -> list[bytes]:
        await started(world, vms)
        return [path.read_bytes() for path in (world.tmp / "run-files").iterdir()]

    found = world.run(body)
    assert len(found) == 4
    assert not any(word in data for data in found for word in (b"assert 1 + 1", b"job_id", b"digest", b"3 failed"))


# -- the end of the output -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("gone", ["vm", "answer"])
def test_a_lost_run_whose_vm_cannot_be_asked_still_tells_its_last_lines(world: World, gone: str) -> None:
    async def body(vms: WorkVms) -> dict[str, Any]:
        await started(world, vms)
        if gone == "vm":
            with psycopg.connect(world.dsn, autocommit=True) as conn:
                conn.execute("UPDATE runner.workvm SET state = 'deleted'")
        else:
            world.helper_fail["list"] = ShellResult(255, b"", False)
            world.instances.clear()
        _, runs = runner(world, vms.deps.db)
        await runs.reconcile()
        return await runs.execute(again(attempt=4, last=True))

    result = world.run(body)
    assert (result["state"], result["reason"], result["tail"]) == ("error", "restart", PYTEST_FAIL.decode())
    assert result["log"] == {"bytes": len(PYTEST_FAIL), "kept": "nowhere"}
    assert run_rows(world)[0]["result"]["log"] == result["log"]


def test_a_run_that_goes_on_in_a_silent_vm_ends_with_the_output_from_before_the_restart(world: World) -> None:
    async def body(vms: WorkVms) -> dict[str, Any]:
        await started(world, vms)
        world.now += timedelta(seconds=testrun.DEFAULT_TIMEOUT)
        world.helper_fail["wait"] = ShellResult(255, b"", False)
        _, runs = runner(world, vms.deps.db)
        await runs.reconcile()
        return await runs.execute(again())

    result = world.run(body)
    assert (result["state"], result["tail"]) == ("timed_out", PYTEST_FAIL.decode())


def test_the_end_of_the_output_is_kept_twice_a_minute_and_when_the_runner_stops(world: World) -> None:
    async def body(vms: WorkVms) -> list[str | None]:
        _, runs = runner(world, vms.deps.db)
        run: Any = SimpleNamespace(
            run_id="tr-a", begun={}, attempt=None, identity=SimpleNamespace(task_id=TASK), operation_id=OP
        )
        now = [0.0]
        runs.clock = lambda: now[0]
        spool = testrun.Spool(world.tmp / "output", 1024)
        outcome = testrun.Outcome(spool=spool)

        async def kept(after: float, output: bytes, *, stopping: bool = False) -> str | None:
            now[0] += after
            spool.add(spool.end, output)
            await runs._checkpoint(run, outcome, stopping=stopping)
            found = await runs._saved(run)
            return None if found is None else found.tail

        found = [await kept(0, b""), await kept(0, b"a"), await kept(29, b"b"), await kept(1, b"c")]
        found.append(await kept(1, b"d", stopping=True))

        def unreadable(_size: int) -> Any:
            raise OSError("gone")

        spool.view = unreadable  # type: ignore[method-assign, assignment]
        found.append(await kept(60, b"e"))
        run.run_id = "tr-b"  # the end of the output of another run is not this one's
        found.append(await kept(0, b""))
        assert runs.keep is not None
        await runs.keep.put(runkeep.TAIL, TASK, OP, {"run_id": "tr-b"})
        found.append(await kept(0, b""))
        return found

    assert world.run(body) == [None, "a", "a", "abc", "abcd", "abcd", None, None]
    assert any("checkpoint_failed run_id=tr-a error=OSError" in line for line in world.logs)
    assert any("record_unreadable run_id=tr-b error=KeyError" in line for line in world.logs)


def test_a_job_that_ended_is_never_timed_out_by_the_write_of_its_output(world: World) -> None:
    """The life of the VM ends while the end of the output is written: the result of the job is known by then."""
    real = world.deps

    def deps(db: Any) -> Any:
        found = real(db)
        found.run_lifetime = lambda: lifetime.Policy(5400, 60, 60)
        return found

    world.deps = deps  # type: ignore[method-assign]
    world.scripts["pytest"] = (PASSED, "exited", 0)
    late = [0.0]

    async def body(vms: WorkVms) -> dict[str, Any]:
        operation(world)
        _, runs = runner(world, vms.deps.db)
        await runs.reconcile()
        runs.clock = lambda: time.monotonic() + late[0]
        assert runs.keep is not None
        put = runs.keep.put

        async def slow(kind: str, *rest: Any) -> bool:
            if kind == runkeep.TAIL:
                late[0] = 6000.0
                await asyncio.sleep(3)
            return await put(kind, *rest)

        runs.keep.put = slow  # type: ignore[method-assign, assignment]
        return await runs.execute(ctx(COMMAND))

    result = world.run(body)
    assert (result["state"], result["exit_code"]) == ("passed", 0)


def test_a_job_that_ends_while_the_end_of_the_output_is_written_is_never_timed_out(world: World) -> None:
    """The write goes on past the time limit; the poll after it still learns that the job had ended by then."""
    world.scripts["pytest"] = (PYTEST_FAIL, "running", None)
    late = [0.0]

    async def body(vms: WorkVms) -> dict[str, Any]:
        operation(world)
        _, runs = runner(world, vms.deps.db)
        await runs.reconcile()
        runs.clock = lambda: time.monotonic() + late[0]
        assert runs.keep is not None
        put = runs.keep.put

        async def slow(kind: str, *rest: Any) -> bool:
            if kind == runkeep.TAIL and not late[0]:
                ends(world)
                late[0] = testrun.DEFAULT_TIMEOUT
                await asyncio.sleep(0.2)
            return await put(kind, *rest)

        runs.keep.put = slow  # type: ignore[method-assign, assignment]
        return await runs.execute(ctx(COMMAND))

    result = world.run(body)
    assert (result["state"], result["exit_code"]) == ("passed", 0)
    assert result["tail"] == (PYTEST_FAIL + PASSED).decode()


@pytest.mark.parametrize("bound", [False, True])
def test_a_runner_that_stops_never_writes_the_end_of_the_output_twice_at_once(
    world: World, monkeypatch: pytest.MonkeyPatch, bound: bool
) -> None:
    if bound:
        real = world.deps

        def deps(db: Any) -> Any:
            found = real(db)
            found.run_lifetime = lambda: lifetime.Policy(5400, 60, 60)
            return found

        world.deps = deps  # type: ignore[method-assign]
    write = runkeep._write
    writing: list[bool] = []
    beside: list[bool] = []

    def slow(target: Path, task_id: str, data: bytes) -> None:
        if not target.name.endswith(runkeep.TAIL + runkeep.PART):
            write(target, task_id, data)
            return
        beside.append(bool(writing))
        writing.append(True)
        time.sleep(0.3)
        write(target, task_id, data)
        writing.pop()

    monkeypatch.setattr(runkeep, "_write", slow)
    world.scripts["pytest"] = (PYTEST_FAIL, "running", None)

    async def body(vms: WorkVms) -> str:
        operation(world)
        _, old = runner(world, vms.deps.db)
        spools: list[testrun.Spool] = []
        add = testrun.Spool.add

        def noted(spool: testrun.Spool, start: int, body: bytes) -> None:
            spools.append(spool)
            add(spool, start, body)

        monkeypatch.setattr(testrun.Spool, "add", noted)

        def more() -> bool:
            """The runner stops with more output than the write that still goes holds."""
            if not beside:
                return False
            (job,) = world.helper.jobs.values()
            job.output = PYTEST_FAIL + b"more\n"
            return spools[-1].end == len(job.output)

        await stopped(old, more)
        (survivor,) = old.survivors.values()
        saved = await old._saved(survivor.run)
        assert saved is not None
        return saved.tail

    assert world.run(body) == PYTEST_FAIL.decode() + "more\n"
    assert beside == [False, False]


@pytest.mark.parametrize("ended", ["operation", "record"])
def test_a_run_nobody_goes_on_with_still_tells_its_last_lines_when_its_vm_does_not_answer(
    world: World, ended: str
) -> None:
    async def body(vms: WorkVms) -> None:
        await started(world, vms)
        _, runs = runner(world, vms.deps.db)
        await runs.reconcile()
        world.helper_fail["wait"] = world.helper_fail["list"] = ShellResult(255, b"", False)
        if ended == "operation":
            operation(world, state="expired")
            await runs.files_pass()
            return
        (survivor,) = runs.survivors.values()
        begun = {key: value for key, value in survivor.begun.items() if key != "job_id"}
        runs.survivors[OP] = dataclasses.replace(survivor, begun=begun)
        with pytest.raises(OperationFailed):
            await runs.execute(again())

    world.run(body)
    (row,) = run_rows(world)
    assert (row["state"], row["result"]["reason"]) == ("error", "restart")
    assert row["result"]["log"] == {"bytes": len(PYTEST_FAIL), "kept": "nowhere"}


def test_the_end_of_the_output_is_never_read_from_a_file_on_the_event_loop(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(testrun, "SPOOL_PIECE", 4)
    readers: list[int] = []
    read = testrun._read_piece

    def reading(piece: Path, offset: int) -> bytes:
        readers.append(threading.get_ident())
        return read(piece, offset)

    monkeypatch.setattr(testrun, "_read_piece", reading)

    async def body(vms: WorkVms) -> tuple[int, str | None, str]:
        _, runs = runner(world, vms.deps.db)
        run: Any = SimpleNamespace(
            run_id="tr-a", begun={}, attempt=None, identity=SimpleNamespace(task_id=TASK), operation_id=OP
        )
        spool = testrun.Spool(world.tmp / "output", 1024)
        outcome = testrun.Outcome(spool=spool)
        spool.add(0, b"abcd")
        assert (len(spool.stored), bytes(spool.tail)) == (1, b"")  # all of it lies in a piece file
        await runs._checkpoint(run, outcome)
        found = await runs._saved(run)
        tail, _log = await runs._mirrored(outcome)
        return threading.get_ident(), None if found is None else found.tail, tail

    loop, saved, tail = world.run(body)
    assert (saved, tail, len(readers)) == ("abcd", "abcd", 2)
    assert loop not in readers


# -- the workspace of a run started again ------------------------------------------------------------------------------


def test_a_run_started_again_gets_the_same_workspace_and_files_of_earlier_runs(world: World) -> None:
    """The kept workspace holds the files of the earlier runs (`files_from`), whose archives may go meanwhile, and is
    used again only while its digest is the kept one."""
    given = [{"run_id": "tr-0123456789ab", "present": True}]
    merges: list[int] = []

    async def body(vms: WorkVms) -> None:
        _, runs = runner(world, vms.deps.db)
        assert runs.keep is not None
        folder = runs.keep

        async def earlier(_session: Any, _runs: Any, exported: Path) -> list[dict[str, Any]]:
            merges.append(len(world.exports))
            held = sealfile.read_bytes(exported)
            exported.unlink()
            files = {**world.workspace, ".test-runs/out": b"earlier"} if held else {}
            sealfile.write_bytes(exported, export_tar(files))
            return given

        runs._with_earlier = earlier  # type: ignore[method-assign, assignment]

        async def workspace() -> tuple[str, Any, bytes]:
            async with bulkio.scratch_dir(world.tmp, TASK) as scratch:
                digest, found = await runs._workspace(ctx(COMMAND), scratch / "export.tar")
                return digest, found, sealfile.read_bytes(scratch / "export.tar")

        first = await workspace()
        assert b"earlier" in first[2]
        world.workspace["repos/o/r/later.py"] = b"changed since\n"
        assert await workspace() == first
        assert (len(world.exports), merges) == (1, [1])
        folder.path(TASK, OP, runkeep.SNAPSHOT).unlink()  # of a runner before the record: only its merge is missing
        assert (await workspace())[1] == given
        assert (len(world.exports), merges) == (1, [1, 1])
        await folder.put(runkeep.SNAPSHOT, TASK, OP, {"digest": "0" * 64, "given": given})
        assert b"changed since" in (await workspace())[2]
        assert (len(world.exports), merges) == (2, [1, 1, 2])
        folder.path(TASK, OP, runkeep.WORKSPACE).write_bytes(b"broken")
        await workspace()
        assert len(world.exports) == 3

    world.run(body)
    assert sum("snapshot_mismatch" in line for line in world.logs) == 2


@pytest.mark.parametrize("missing", ["workspace", "both"])
@pytest.mark.parametrize("changed", [False, True])
def test_a_run_started_again_without_its_workspace_says_so_when_it_runs_on_another_state(
    world: World, missing: str, changed: bool
) -> None:
    async def body(vms: WorkVms) -> list[dict[str, Any]]:
        await started(world, vms)
        world.instances.clear()
        world.scripts["pytest"] = (PASSED, "exited", 0)
        _, runs = runner(world, vms.deps.db)
        assert runs.keep is not None
        runs.keep.path(TASK, OP, runkeep.WORKSPACE).unlink()
        if missing == "both":
            runs.keep.path(TASK, OP, runkeep.SNAPSHOT).unlink()
        if changed:
            world.workspace["repos/o/r/later.py"] = b"changed since\n"
        await runs.reconcile()
        with pytest.raises(OperationFailed):
            await runs.execute(again())
        return [await runs.execute(again(attempt=2)) for _ in range(2)]

    first, answered = world.run(body)
    assert first["state"] == "passed"
    assert (testrun.ANEW in first["tail"]) == changed  # without the record the lost run's row names the digest
    assert first["tail"].startswith("[platform] Run tr-")
    assert first["tail"].endswith(PASSED.decode())
    assert answered["state"] == "passed"


def test_a_run_started_again_keeps_the_files_of_earlier_runs_also_without_the_record_of_its_workspace(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: the kept workspace was merged again, and an archive that had expired meanwhile left the run without
    the files the lost one had, which nothing said. So did a list that could not be read for a moment."""
    run_id = "tr-0123456789ab"
    params = {**COMMAND, "files_from": [run_id]}
    archives: list[Path] = []

    async def take(_task: str, _run: str, target: Path) -> Path | None:
        for archive in archives:
            sealfile.write_bytes(target, archive.read_bytes())
            return target
        return None

    async def body(vms: WorkVms) -> None:
        _, runs = runner(world, vms.deps.db)
        assert runs.keep is not None
        files: Any = SimpleNamespace(take=take)
        runs.files = files
        plain = world.tmp / "plain.tar"
        async with bulkio.scratch_dir(world.tmp, TASK) as scratch:
            made = scratch / "files.tar"
            ask = resultfiles.Ask(("out",), 10, 1000)
            resultfiles.build(made, ask, state="passed", exit_code=0, packed=scratch / "none", reason="not_collected")
            plain.write_bytes(sealfile.read_bytes(made))
        archives.append(plain)

        async def workspace() -> tuple[str, Any]:
            async with bulkio.scratch_dir(world.tmp, TASK) as scratch:
                return await runs._workspace(ctx(params), scratch / "export.tar")

        digest, given = await workspace()
        assert (given or [])[0]["present"] is True
        with psycopg.connect(world.dsn, autocommit=True) as conn:
            conn.execute(
                "INSERT INTO runner.test_run (run_id, operation_id, session_id, task_id, org_id, wg_id, kind, command,"
                " cwd, cpus, timeout_seconds, digest, state, started_at) VALUES ('tr-aaaaaaaaaaaa', %s, %s, %s, %s, %s,"
                " 'unit', 'pytest', '/workspace', 4, 60, %s, 'error', %s)",
                (OP, SESSION, TASK, WG, WG, digest, START),
            )
        archives.clear()  # its time passed
        runs.keep.path(TASK, OP, runkeep.SNAPSHOT).unlink()
        listed, failures = sync.read_files, [OSError("away")]

        def fails(*args: Any) -> dict[str, bytes]:
            if failures:
                raise failures.pop()
            return listed(*args)

        monkeypatch.setattr(sync, "read_files", fails)
        assert await workspace() == (digest, given)
        assert failures == []
        assert (await runs.keep.get(runkeep.SNAPSHOT, TASK, OP) or {})["anew"] is False
        for kind in (runkeep.SNAPSHOT, runkeep.WORKSPACE):  # and without the workspace the files are really gone
            runs.keep.path(TASK, OP, kind).unlink()
        changed, given = await workspace()
        assert (changed != digest, (given or [])[0]["present"]) == (True, False)
        assert (await runs.keep.get(runkeep.SNAPSHOT, TASK, OP) or {})["anew"] is True

    world.run(body)


def test_no_kept_file_goes_before_the_runs_before_the_restart_were_judged(world: World) -> None:
    """Red before: while the volume of the slot homes was away, the sweep took the end of the output of a run whose
    operation had ended, and the run ended without its last lines."""

    async def body(vms: WorkVms) -> None:
        await started(world, vms)
        operation(world, state="expired")
        _, runs = runner(world, vms.deps.db)
        assert runs.keep is not None
        real = runs.workvms.volume_away

        async def away() -> bool:
            return True

        runs.workvms.volume_away = away  # type: ignore[method-assign]
        assert await runs.reconcile() is None
        kept = await runs.keep.names()
        await runs.files_pass()
        assert await runs.keep.names() == kept
        runs.workvms.volume_away = real  # type: ignore[method-assign]
        world.instances.clear()
        world.helper_fail["wait"] = world.helper_fail["list"] = ShellResult(255, b"", False)
        await runs.reconcile()
        await runs.files_pass()
        assert await runs.keep.names() == []

    world.run(body)
    assert run_rows(world)[0]["result"]["log"] == {"bytes": len(PYTEST_FAIL), "kept": "nowhere"}


@pytest.mark.parametrize("began", [True, False])
def test_a_lost_run_that_is_the_answer_says_that_it_ran_on_another_state(world: World, began: bool) -> None:
    """Red before: with no attempt left the sentence was missing. `began` False: the attempt on the other state never
    started a run, so the answer is the run before it, which had the requested one."""

    async def body(vms: WorkVms) -> dict[str, Any]:
        await started(world, vms)
        _, runs = runner(world, vms.deps.db)
        world.instances.clear()
        await runs.reconcile()
        assert runs.keep is not None
        ((digest,),) = [(row["digest"],) for row in run_rows(world)]
        kept = {"digest": digest if began else "0" * 64, "given": None, "anew": True}
        await runs.keep.put(runkeep.SNAPSHOT, TASK, OP, kept)
        return await runs.execute(again(attempt=4, last=True))

    result = world.run(body)
    assert result["reason"] == "restart"
    assert result["tail"].startswith(testrun.ANEW) == began
    assert result["tail"].endswith(PYTEST_FAIL.decode())


ASKED, OTHER_STATE = "a" * 64, "b" * 64


@pytest.mark.parametrize(
    ("own", "snapshot", "anew"),
    [
        (2, {"digest": OTHER_STATE, "anew": True, "requested": ASKED}, True),
        (1, {"digest": OTHER_STATE, "anew": True, "requested": ASKED}, False),
        (2, None, True),  # its record was never written, or went
        (1, None, False),
        (1, {"digest": ASKED, "anew": True, "requested": None}, True),  # nobody knows the requested state
        (3, {"digest": OTHER_STATE, "anew": True, "requested": ASKED}, True),  # it joined another operation's run
        (3, None, True),  # the same without its record
        (4, None, False),
        (0, {"digest": OTHER_STATE, "anew": True, "requested": ASKED}, True),  # a run without a row
        (0, None, False),
    ],
)
def test_the_answer_says_on_which_state_its_own_run_ran(
    world: World, own: int, snapshot: dict[str, Any] | None, anew: bool
) -> None:
    """Red before: only the record of the kept workspace spoke, so a result on another state said nothing once that
    record was gone or had never been written."""

    async def body(vms: WorkVms) -> bool:
        _, runs = runner(world, vms.deps.db)
        assert runs.keep is not None
        with psycopg.connect(world.dsn, autocommit=True) as conn:
            ran = ((OP, ASKED), (OP, OTHER_STATE), (OP_B, OTHER_STATE), (OP_B, ASKED))
            for number, (operation_id, digest) in enumerate(ran, 1):
                conn.execute(
                    "INSERT INTO runner.test_run (run_id, operation_id, session_id, task_id, org_id, wg_id, kind,"
                    " command, cwd, cpus, timeout_seconds, digest, state, started_at) VALUES (%s, %s, %s, %s, %s, %s,"
                    " 'unit', 'pytest', '/workspace', 4, 60, %s, 'error', %s)",
                    (
                        f"tr-{number:012}",
                        operation_id,
                        SESSION,
                        TASK,
                        WG,
                        WG,
                        digest,
                        START + timedelta(seconds=number),
                    ),
                )
        if snapshot is not None:
            await runs.keep.put(runkeep.SNAPSHOT, TASK, OP, snapshot)
        return await runs._ran_anew(again(), {"run_id": f"tr-{own:012}"})

    assert world.run(body) == anew


@pytest.mark.parametrize("changed", [False, True])
def test_a_workspace_nobody_can_compare_with_the_requested_one_is_not_called_another_one(
    world: World, changed: bool
) -> None:
    """The first attempt began no run, its record is lost and the kept workspace cannot be read, so the next one exports
    the workspace anew. Whether the session changed it since is unknown. Red before: the answer said that the runs did
    not all have the requested workspace, also when it was the same."""

    async def body(vms: WorkVms) -> str:
        _, runs = runner(world, vms.deps.db)
        assert runs.keep is not None

        async def workspace() -> str:
            async with bulkio.scratch_dir(world.tmp, TASK) as scratch:
                return (await runs._workspace(ctx(COMMAND), scratch / "export.tar"))[0]

        first = await workspace()
        runs.keep.path(TASK, OP, runkeep.SNAPSHOT).unlink()
        runs.keep.path(TASK, OP, runkeep.WORKSPACE).write_bytes(b"broken")
        if changed:
            world.workspace["repos/o/r/later.py"] = b"changed since\n"
        digest = await workspace()
        assert (digest != first) == changed
        record = await runs.keep.get(runkeep.SNAPSHOT, TASK, OP) or {}
        assert (record["digest"], record["anew"], record["requested"]) == (digest, True, None)
        with psycopg.connect(world.dsn, autocommit=True) as conn:
            conn.execute(
                "INSERT INTO runner.test_run (run_id, operation_id, session_id, task_id, org_id, wg_id, kind, command,"
                " cwd, cpus, timeout_seconds, digest, state, started_at) VALUES ('tr-aaaaaaaaaaaa', %s, %s, %s, %s, %s,"
                " 'unit', 'pytest', '/workspace', 4, 60, %s, 'error', %s)",
                (OP, SESSION, TASK, WG, WG, digest, START),
            )
        return await runs._doubt(again(), frozenset({"tr-aaaaaaaaaaaa"}))

    assert world.run(body) == testrun.UNCHECKED


# -- a disk that keeps nothing -----------------------------------------------------------------------------------------


def test_a_folder_that_cannot_be_listed_holds_no_run_of_the_device(world: World) -> None:
    """Red before: the look for the attempts of other devices raised, and no run of this one was judged."""

    async def body(vms: WorkVms) -> int | None:
        await started(world, vms)
        _, runs = runner(world, vms.deps.db)
        blocked = world.tmp / "file"
        blocked.write_bytes(b"")
        runs.keep = runkeep.Folder(directory=blocked, log=world.logs.append)
        return await runs.reconcile()

    assert world.run(body) == 1
    assert [row["result"]["reason"] for row in run_rows(world)] == ["restart"]
    assert any("keep_failed kind=placed" in line for line in world.logs)


def test_a_folder_that_cannot_be_used_is_logged_and_never_an_error(world: World) -> None:
    async def body(_vms: WorkVms) -> None:
        blocked = world.tmp / "file"
        blocked.write_bytes(b"")
        folder = runkeep.Folder(directory=blocked, log=world.logs.append)
        assert not await folder.put(runkeep.RESULT, TASK, OP, {})
        assert await folder.get(runkeep.RESULT, TASK, OP) is None
        await folder.keep_workspace(TASK, OP, blocked)
        assert not await folder.take_workspace(TASK, OP, world.tmp / "export.tar")
        folder = runkeep.Folder(directory=world.tmp / "run-files", log=world.logs.append)
        assert await folder.put(runkeep.RESULT, TASK, OP, {"state": "passed"})
        assert await folder.get(runkeep.RESULT, TASK, OP) == {"state": "passed"}
        folder.path(TASK, OP, runkeep.RESULT).write_bytes(b"broken")
        assert await folder.get(runkeep.RESULT, TASK, OP) is None

    world.run(body)
    kinds = [line.split("kind=")[1].split(" ")[0] for line in world.logs if "keep_failed" in line]
    assert kinds == ["result", "result", "workspace", "workspace", "result"]


@pytest.mark.parametrize("disk", [False, True])
def test_only_a_failing_disk_is_read_again_and_not_a_file_of_another_form(
    world: World, monkeypatch: pytest.MonkeyPatch, disk: bool
) -> None:
    """A kept file whose content is wrong is wrong at every read, so it costs no pause and breaks no later read."""
    monkeypatch.setattr(runkeep, "AGAIN_SECONDS", (0.0, 0.0, 0.0))
    tries: list[bool] = []

    def refused() -> None:
        tries.append(disk)
        try:
            if disk:
                raise OSError("away")
        except OSError:
            raise RunnerError("archive_invalid") from None
        raise RunnerError("archive_invalid")

    async def body(_vms: WorkVms) -> bool:
        folder = runkeep.Folder(directory=world.tmp / "kept-runs", log=world.logs.append)
        with pytest.raises(RunnerError):
            await folder.again(refused)
        return folder.broken

    assert world.run(body) == disk
    assert len(tries) == (4 if disk else 1)


def test_a_disk_that_stays_broken_is_waited_for_once_and_not_for_every_run(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: every file that could not be read had its own two seconds, and so did every run of the device, also
    when the disk still gave some files in between."""
    monkeypatch.setattr(runkeep, "AGAIN_SECONDS", (0.0, 0.0, 0.0))
    read = runkeep._read
    tries: list[str] = []

    def broken(source: Path, task_id: str) -> bytes | None:
        tries.append(source.suffix)
        if source.suffix == f".{runkeep.BEGUN}":
            raise OSError("broken")
        return read(source, task_id)

    monkeypatch.setattr(runkeep, "_read", broken)

    async def body(_vms: WorkVms) -> None:
        folder = runkeep.Folder(directory=world.tmp / "kept-runs", log=world.logs.append)
        assert await folder.put(runkeep.TAIL, TASK, OP, {"tail": "x"})
        for operation_id in (OP, OP_B):
            assert await folder.get(runkeep.BEGUN, TASK, operation_id) is None
            assert await folder.get(runkeep.TAIL, TASK, OP) == {"tail": "x"}

    world.run(body)
    assert tries == [".begun"] * 4 + [".tail", ".begun", ".tail"]
    assert sum("keep_failed kind=begun" in line for line in world.logs) == 2


@pytest.mark.parametrize("failing", ["link", "content"])
@pytest.mark.parametrize("times", [2, 4])
def test_a_kept_workspace_that_cannot_be_read_for_a_moment_is_used_all_the_same(
    world: World, monkeypatch: pytest.MonkeyPatch, failing: str, times: int
) -> None:
    """Red before: it was linked and read once, so a passing failure exported the workspace of now, and the run that was
    started again ran on another state. One that stays unreadable is still exported anew."""
    monkeypatch.setattr(runkeep, "AGAIN_SECONDS", (0.0, 0.0, 0.0))
    owner, name = (runkeep, "_link_kept") if failing == "link" else (sync, "_read_exact")
    real, failures = getattr(owner, name), [OSError("away")] * times

    def away(*_args: Any) -> Any:
        raise failures.pop()

    def fails(*args: Any) -> Any:
        if failures and failing == "link":
            away()
        # the disk fails in the middle of the content: `sync` makes its own error from it
        return real(SimpleNamespace(read=away), *args[1:]) if failures else real(*args)

    async def body(vms: WorkVms) -> bool:
        _, runs = runner(world, vms.deps.db)

        async def workspace() -> str:
            async with bulkio.scratch_dir(world.tmp, TASK) as scratch:
                return (await runs._workspace(ctx(COMMAND), scratch / "export.tar"))[0]

        first = await workspace()
        world.workspace["repos/o/r/later.py"] = b"changed since\n"
        monkeypatch.setattr(owner, name, fails)
        return await workspace() == first

    assert world.run(body) == (times == 2)
    assert (len(world.exports), failures) == (1 if times == 2 else 2, [])


def test_a_run_on_a_disk_that_keeps_nothing_runs_and_ends_with_a_restart(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_args: Any) -> None:
        raise OSError("full")

    monkeypatch.setattr(runkeep, "_write", full)
    monkeypatch.setattr(runkeep, "_link", full)
    world.scripts["pytest tests/other.py"] = (PASSED, "exited", 0)

    async def body(vms: WorkVms) -> dict[str, Any]:
        await started(world, vms)
        _, runs = runner(world, vms.deps.db)
        assert await runs.reconcile() == 0
        runs.owed.clear()
        return await runs.execute(ctx(OTHER, OP_B))

    assert world.run(body)["state"] == "passed"
    assert [row["result"]["reason"] for row in run_rows(world)] == ["restart", None]
    assert run_rows(world)[0]["result"]["log"]["bytes"] == len(PYTEST_FAIL)


def test_a_run_on_another_state_says_so_also_without_a_lost_run() -> None:
    result = {"run_id": "tr-b", "tail": "new"}
    assert testrun._told(result, None) == result
    told = testrun._told(result, None, note=testrun.ANEW)["tail"]
    assert told == f"{testrun.ANEW}\n[platform] The output of the new run:\nnew"


@pytest.mark.parametrize(("old", "new"), [(0, 10), (10, 10), (8192, 10), (10, 8192), (8192, 8192)])
def test_the_result_of_a_run_started_again_holds_both_logs_within_the_limit(old: int, new: int) -> None:
    result = testrun._told({"run_id": "tr-b", "tail": "n" * new}, {"run_id": "tr-a", "tail": "o" * old})
    tail = result["tail"]
    assert len(tail) <= testrun.TAIL_CHARS
    assert tail.startswith("[platform] Run tr-a ")
    assert tail.endswith("n" * min(new, 1000))
    assert "o" * min(old, testrun.LOST_CHARS) in tail
