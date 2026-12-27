"""A restart of the runner on the session's device throws no placed test run away (PR 3021;
docs/platform/spec/13-work-vm.md section 12): the next runner follows the attempt on the other device by the ticket the
one before it kept. Nor does a restart of the runner on the device the run was placed on: its next runner follows the
job in the VM. The scene, the devices and the hub in memory are those of `test_placed_run`."""

from __future__ import annotations

import asyncio
import dataclasses
import json
from collections.abc import Awaitable, Callable, Mapping
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_runner import sealfile
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.runplace.source import CANCEL, GONE, WORK_START, Source
from agent_runner.runplace.target import CUT_OFF, Target
from agent_runner.workvm import lifetime, runkeep, testrun
from agent_runner.workvm.manager import WorkVms
from agent_runner.workvm.testrun import TestRuns as Runs

from .kit import SESSION, START, TASK, WG, export_tar
from .test_placed_run import (
    DEVICE_A,
    DEVICE_B,
    OP,
    PARAMS,
    PYTEST_PASS,
    Device,
    FakeHub,
    ctx,
    placing,
    rows,
    runs_of,
    scene,
    stores,
    target_of,
)

__all__ = ["scene"]  # the fixture


def again() -> OperationContext:
    """The executor's context of the operation the new runner found `executing`."""
    return dataclasses.replace(ctx(), resumed=True)


def operation(device: Device, state: str = "executing") -> None:
    with psycopg.connect(device.world.dsn, autocommit=True) as conn:
        conn.execute("DELETE FROM runner.operation WHERE id = %s", (OP,))
        conn.execute(
            "INSERT INTO runner.operation (id, session_id, task_id, wg_id, type, state, params, created_at, updated_at)"
            " VALUES (%s, %s, %s, %s, 'test.run', %s, %s::jsonb, %s, %s)",
            (OP, SESSION, TASK, WG, state, json.dumps(PARAMS), START, START),
        )


def state_of(hub: FakeHub) -> str | None:
    return next((str(attempt["state"]) for attempt in hub.attempts.values()), None)


async def until(found: Callable[[], object]) -> None:
    async with asyncio.timeout(20):
        while not found():
            await asyncio.sleep(0)


def restarted(
    devices: dict[str, Device],
    hub: FakeHub,
    *,
    at: str | None,
    then: Callable[[Runs, Runs, Source], Awaitable[Any]],
) -> Any:
    """Stop A's runner once it asked and the attempt of its run is `at` (None: no attempt); `then(old, new, source)`
    with the next runner over the same store and files, before it looked at the runs."""
    a = devices[DEVICE_A]
    operation(a)

    async def main() -> Any:
        async with stores(devices), placing(devices, hub) as source:

            async def cancel(placement: str) -> None:
                await hub.post_for(DEVICE_A)(CANCEL, {"placement_id": placement, "reason": "operation_ended"})

            async def close(start: Mapping[str, Any]) -> None:
                await hub.post_for(DEVICE_A)(WORK_START, {**start, "action": "close"})

            def runner() -> Runs:
                runs = runs_of(a, lambda _context: source)
                runs.keep = runkeep.Folder(directory=a.world.tmp / "run-files", log=a.world.logs.append)
                runs.cancel_placement = cancel
                runs.close_ticket = close
                return runs

            old = runner()
            await old.reconcile()
            task = asyncio.ensure_future(old.execute(ctx()))
            await until(lambda: task.done() or (hub.tickets and state_of(hub) == at))
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            return await asyncio.wait_for(then(old, runner(), source), 60)

    return asyncio.run(main())


def runs_on(devices: dict[str, Device]) -> None:
    """The command keeps running on B until `ends`."""
    devices[DEVICE_B].world.scripts["pytest -q"] = (b"collected 3 items\n", "running", None)


async def ends(devices: dict[str, Device]) -> None:
    """The command ends; the hub knows the run as `running` a moment before its job is there."""
    await until(lambda: devices[DEVICE_B].world.helper.jobs)
    (job,) = devices[DEVICE_B].world.helper.jobs.values()
    job.output, job.state, job.exit_code = PYTEST_PASS, "exited", 0


@pytest.mark.parametrize("case", ["placed", "running", "ended meanwhile"])
def test_a_placed_run_goes_on_after_a_restart_of_the_device_of_its_session(scene: dict[str, Device], case: str) -> None:
    """Red before: the stopping runner cancelled the attempt, and the operation's next attempt asked with a fresh
    ticket, which the hub answers `duplicate` for a command that had started, so the operation failed for good."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    if case != "placed":
        runs_on(scene)

    async def then(_old: Runs, new: Runs, _source: Source) -> dict[str, Any]:
        left = rows(scene[DEVICE_A], "SELECT state FROM runner.test_run")
        assert left == [("running",)]
        if case == "ended meanwhile":
            await ends(scene)
            await until(lambda: state_of(hub) == "ended")
        waiting = asyncio.ensure_future(new.execute(again()))
        await asyncio.sleep(0.05)
        assert not waiting.done()  # it waits for the look at the runs of the runner before
        assert await new.reconcile() == 1
        if case == "running":
            await ends(scene)
        return await waiting

    result = restarted(scene, hub, at="placed" if case == "placed" else "running", then=then)
    assert (result["state"], result["exit_code"], result["reason"]) == ("passed", 0, None)
    assert result["tail"] == PYTEST_PASS.decode()  # one run, so no note about a lost one
    assert (len(hub.tickets), len(hub.attempts), hub.cancels, hub.closes) == (1, 1, [], [])
    assert len(scene[DEVICE_B].world.started) == 1
    assert rows(scene[DEVICE_A], "SELECT run_id, state FROM runner.test_run") == [(result["run_id"], "passed")]
    states = [body["state"] for _identity, kind, body in scene[DEVICE_A].world.events if kind == "test.run"]
    assert states == ["running", "passed"]


def test_a_placed_run_waits_until_the_new_runner_knows_the_hub(scene: dict[str, Device]) -> None:
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)

    async def then(_old: Runs, new: Runs, source: Source) -> dict[str, Any]:
        asked: list[None] = []

        def placed(_context: Any) -> Source | None:
            asked.append(None)
            return source if len(asked) > 3 else None

        new.placed = placed
        await new.reconcile()
        await ends(scene)
        return await new.execute(again())

    assert restarted(scene, hub, at="running", then=then)["state"] == "passed"
    assert hub.cancels == []


def test_a_runner_that_stops_while_it_records_the_result_still_sends_the_final_event(scene: dict[str, Device]) -> None:
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)

    async def then(_old: Runs, new: Runs, _source: Source) -> None:
        emit = new.store.emit
        writing = asyncio.Event()

        async def slow(identity: Any, kind: str, body: Any) -> None:
            if kind == "test.run" and body["state"] == "passed":
                writing.set()
                await asyncio.sleep(0.1)
            await emit(identity, kind, body)

        new.store.emit = slow
        await new.reconcile()
        task = asyncio.ensure_future(new.execute(again()))
        await ends(scene)
        await asyncio.wait_for(writing.wait(), 20)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    restarted(scene, hub, at="running", then=then)
    assert rows(scene[DEVICE_A], "SELECT state FROM runner.test_run") == [("passed",)]
    states = [body["state"] for _identity, kind, body in scene[DEVICE_A].world.events if kind == "test.run"]
    assert states == ["running", "passed"]


def test_a_placed_run_whose_session_ended_over_the_restart_is_cancelled(scene: dict[str, Device]) -> None:
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)

    async def then(_old: Runs, new: Runs, _source: Source) -> dict[str, Any]:
        new.placed = lambda _context: None  # and the hub is not known yet
        await new.reconcile()
        assert len(new.cancel(reason="session_ended", session_id=SESSION)) == 1
        return await new.execute(again())

    result = restarted(scene, hub, at="running", then=then)
    assert (result["state"], result["reason"]) == ("cancelled", "cancelled")
    assert hub.cancels == ["operation_ended"]


@pytest.mark.parametrize("case", ["record", "unplaced"])
def test_a_placed_run_nobody_can_follow_ends_with_the_restart_and_its_attempt(
    scene: dict[str, Device], case: str
) -> None:
    """A record this runner cannot read, or a hub that places no run of this device any more."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)

    async def then(_old: Runs, new: Runs, _source: Source) -> OperationFailed:
        assert new.keep is not None
        if case == "record":
            begun = await new.keep.get(runkeep.BEGUN, TASK, OP)
            assert begun is not None
            del begun["digest"]
            await new.keep.put(runkeep.BEGUN, TASK, OP, begun)
        else:
            new.served = lambda _context: False
        await new.reconcile()
        with pytest.raises(OperationFailed) as failed:
            await new.execute(again())
        assert not new.active
        return failed.value

    failed = restarted(scene, hub, at="running", then=then)
    assert (failed.code, failed.retryable, failed.message) == ("workvm_unavailable", True, testrun.RESTARTED)
    assert hub.cancels == ["operation_ended"]
    assert rows(scene[DEVICE_A], "SELECT state, result->>'reason' FROM runner.test_run") == [("error", "restart")]


@pytest.mark.parametrize("meanwhile", [False, True])
def test_a_placed_run_given_up_before_its_first_new_ask_closes_its_ticket(
    scene: dict[str, Device], meanwhile: bool
) -> None:
    """The run still waited for a device when the runner stopped, and the next one cannot follow it. Red before: its
    ticket stayed open, so an attempt the hub had placed `meanwhile` kept its target until a lease ended it."""
    hub = FakeHub(choose=lambda refused: None)

    async def then(_old: Runs, new: Runs, _source: Source) -> OperationFailed:
        new.served = lambda _context: False
        assert hub.closes == []  # a runner that only stops closes nothing
        if meanwhile:
            hub.choose = lambda refused: "0193000a-0000-7000-8000-0000000000c1"
            (ticket,) = hub.tickets
            hub._poll(DEVICE_A, {"operation_id": OP, "session_id": SESSION, "ticket": ticket, "cpus": 2})
        assert await new.reconcile() == 1
        with pytest.raises(OperationFailed) as failed:
            await new.execute(again())
        return failed.value

    assert restarted(scene, hub, at=None, then=then).message == testrun.RESTARTED
    assert (hub.closes, hub.cancels) == ([*hub.tickets], [])
    assert (len(hub.closes), state_of(hub)) == (1, "cancelled" if meanwhile else None)
    assert rows(scene[DEVICE_A], "SELECT state, result->>'reason' FROM runner.test_run") == [("error", "restart")]


@pytest.mark.parametrize("kept", ["another state", "broken"])
@pytest.mark.parametrize("sent", [False, True])
def test_a_placed_run_is_never_sent_another_workspace_after_the_restart(
    scene: dict[str, Device], sent: bool, kept: str
) -> None:
    """Red before: a kept workspace that is not the one of the run's digest was sent as if it were. A run whose target
    already has the right one goes on and its result is taken."""
    hub = FakeHub(choose=lambda refused: DEVICE_B if sent else None)
    if sent:
        runs_on(scene)

    async def then(_old: Runs, new: Runs, _source: Source) -> dict[str, Any] | OperationFailed:
        assert new.keep is not None
        path = new.keep.path(TASK, OP, runkeep.WORKSPACE)
        path.unlink()  # the kept file is a hard link: the first run's own stays as it was
        if kept == "broken":
            path.write_bytes(b"broken")
        else:
            other = export_tar({"repos/o/r/test_calc.py": b"assert False\n"})
            sealfile.write_bytes(path, other, sealfile.task_seal(TASK))
        hub.choose = lambda refused: DEVICE_B
        await new.reconcile()
        if sent:
            await ends(scene)
            return await new.execute(again())
        with pytest.raises(OperationFailed) as failed:
            await new.execute(again())
        return failed.value

    found = restarted(scene, hub, at="running" if sent else None, then=then)
    if sent:
        assert isinstance(found, dict)
        assert (found["state"], found["tail"]) == ("passed", PYTEST_PASS.decode())
    else:
        assert isinstance(found, OperationFailed)
        assert (found.retryable, found.message) == (True, GONE)
        assert scene[DEVICE_B].world.started == []
    assert any(f"snapshot_mismatch operation_id={OP}" in line for line in scene[DEVICE_A].world.logs)


def test_a_placed_run_of_an_operation_that_ended_over_the_restart_goes_with_its_attempt(
    scene: dict[str, Device],
) -> None:
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)

    async def then(_old: Runs, new: Runs, _source: Source) -> list[str]:
        assert new.keep is not None
        await new.reconcile()
        operation(scene[DEVICE_A], state="expired")
        await new.files_pass()
        await new.files_pass()
        assert not new.active
        assert not new.survivors
        return await new.keep.names()

    assert restarted(scene, hub, at="running", then=then) == []
    assert hub.cancels == ["operation_ended"]
    assert rows(scene[DEVICE_A], "SELECT state, result->>'reason' FROM runner.test_run") == [("error", "restart")]


def test_a_placed_run_whose_ticket_could_not_be_kept_ends_with_the_restart(
    scene: dict[str, Device], monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)

    def full(*_args: Any) -> None:
        raise OSError("full")

    monkeypatch.setattr(runkeep, "_write", full)

    async def then(_old: Runs, new: Runs, _source: Source) -> int | None:
        return await new.reconcile()

    assert restarted(scene, hub, at="running", then=then) == 0
    assert hub.cancels == ["operation_ended"]
    assert rows(scene[DEVICE_A], "SELECT state, result->>'reason' FROM runner.test_run") == [("error", "restart")]
    assert any("keep_failed kind=begun" in line for line in scene[DEVICE_A].world.logs)


# -- a restart of the device the run was placed on -----------------------------------------------------------------------


def carrier(devices: dict[str, Device], hub: FakeHub) -> Target:
    """A runner process of B: its own memory over the same store, disk and VMs."""
    b = devices[DEVICE_B]
    assert b.vms is not None
    deps = b.world.deps(b.vms.deps.db)
    deps.default_cpus, deps.run_lifetime = b.vms.deps.default_cpus, b.vms.deps.run_lifetime
    b.vms = WorkVms(deps)
    runs = runs_of(b)
    runs.keep = runkeep.Folder(directory=b.world.tmp / "run-files", log=b.world.logs.append)
    return target_of(devices, hub, DEVICE_B, runs)


async def judged(target: Target) -> None:
    """As the daemon task `workvm` does after a start: the runs first, then the VMs left over."""
    await target.runs.reconcile()
    await target.runs.workvms.reconcile()


async def stop(target: Target) -> None:
    """The daemon stops: every task of it is cancelled and waited for."""
    tasks = [task for task in (*target.tasks.values(), target.taking, target.resumed) if task is not None]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def carried(
    devices: dict[str, Device],
    hub: FakeHub,
    then: Callable[[Target, Callable[[], Target], asyncio.Task[dict[str, Any]]], Awaitable[Any]],
    *,
    prepare: Callable[[Target], None] = lambda _target: None,
    lifetimes: Mapping[str, Callable[[], Any]] | None = None,
) -> Any:
    """A run of A on B: `then(target, following, run)` with B's first runner, the way to the next one, which B's orders
    reach from then on, and the run at A."""

    async def main() -> Any:
        async with stores(devices, lifetimes):
            first = carrier(devices, hub)
            prepare(first)
            await judged(first)
            targets = {DEVICE_B: first}

            def following() -> Target:
                targets[DEVICE_B] = carrier(devices, hub)
                return targets[DEVICE_B]

            async with placing(devices, hub, targets=targets) as source:
                run = asyncio.create_task(runs_of(devices[DEVICE_A], lambda _context: source).execute(ctx()))
                try:
                    return await asyncio.wait_for(then(first, following, run), 60)
                finally:
                    run.cancel()

    return asyncio.run(main())


async def follows(devices: dict[str, Device]) -> None:
    """B's runner polls the job."""
    await until(lambda: any(command == "wait" for _vm, command in devices[DEVICE_B].world.shell_calls))


VMS = "SELECT state, delete_reason FROM runner.workvm"


@pytest.mark.parametrize("bound", [False, True])
def test_a_placed_run_goes_on_after_a_restart_of_the_device_it_runs_on(scene: dict[str, Device], bound: bool) -> None:
    """Red before: the stopping runner deleted the VM, and the run ended `vm_lost` once the hub's lease was over."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)

    async def then(first: Target, following: Callable[[], Target], run: asyncio.Task[dict[str, Any]]) -> dict[str, Any]:
        await follows(scene)
        await stop(first)
        assert rows(scene[DEVICE_B], VMS) == [("running", None)]
        second = following()
        await asyncio.sleep(0.05)
        assert not second.tasks  # it waits for the look at the runs of the runner before
        await judged(second)
        await until(lambda: second.tasks)
        await ends(scene)
        result = await run
        await until(lambda: all(task.done() for task in second.tasks.values()))
        assert second.runs.keep is not None
        assert await second.runs.keep.placed() == []
        return result

    policy = lifetime.Policy(limit=5400, finalize=60, teardown=60)
    result = carried(scene, hub, then, lifetimes={DEVICE_B: lambda: policy} if bound else None)
    assert (result["state"], result["exit_code"], result["reason"]) == ("passed", 0, None)
    assert result["tail"] == PYTEST_PASS.decode()
    assert (len(hub.attempts), len(scene[DEVICE_B].world.started), state_of(hub)) == (1, 1, "ended")
    assert rows(scene[DEVICE_B], VMS) == [("deleted", "run_ended")]
    ((stored,),) = rows(scene[DEVICE_A], "SELECT result FROM runner.test_run")
    assert ("lifetime" in stored) == bound


def test_a_target_that_stops_while_it_settles_a_run_offers_its_result_after_the_restart(
    scene: dict[str, Device],
) -> None:
    """Red before: the command had ended, and its result went with the runner."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    settling = asyncio.Event()

    def prepare(target: Target) -> None:
        conclude = target.runs.conclude

        async def slow(*args: Any) -> Any:
            settling.set()
            await asyncio.sleep(0.1)
            return await conclude(*args)

        target.runs.conclude = slow

    async def then(first: Target, following: Callable[[], Target], run: asyncio.Task[dict[str, Any]]) -> dict[str, Any]:
        await settling.wait()
        await stop(first)
        assert rows(scene[DEVICE_B], "SELECT outcome FROM runner.placed_result") == [("passed",)]
        await judged(following())
        return await run

    result = carried(scene, hub, then, prepare=prepare)
    assert (result["state"], result["tail"]) == ("passed", PYTEST_PASS.decode())
    assert len(scene[DEVICE_B].world.started) == 1


def test_a_run_the_restart_cut_off_before_its_job_says_so(scene: dict[str, Device]) -> None:
    """Red before: it ended `vm_lost` only once the hub's lease was over, without a word why."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)

    def prepare(target: Target) -> None:
        async def hangs(*_args: Any) -> Any:
            await asyncio.Event().wait()

        target.runs.workvms.push_export = hangs

    async def then(first: Target, following: Callable[[], Target], run: asyncio.Task[dict[str, Any]]) -> dict[str, Any]:
        await until(lambda: state_of(hub) == "running")
        await asyncio.sleep(0.05)
        await stop(first)
        await judged(following())
        return await run

    result = carried(scene, hub, then, prepare=prepare)
    assert (result["state"], result["reason"], result["tail"]) == ("error", "start_failed", CUT_OFF)
    assert scene[DEVICE_B].world.started == []
    assert rows(scene[DEVICE_B], VMS) == [("deleted", "run_ended")]


@pytest.mark.parametrize("case", ["vm", "record", "withdrawn"])
def test_a_placed_run_its_device_cannot_go_on_with_leaves_nothing_there(scene: dict[str, Device], case: str) -> None:
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)

    async def then(first: Target, following: Callable[[], Target], run: asyncio.Task[dict[str, Any]]) -> dict[str, Any]:
        await follows(scene)
        await stop(first)
        (attempt,) = hub.attempts.values()
        second = following()
        keep = second.runs.keep
        assert keep is not None
        ((task, placement),) = await keep.placed()
        if case == "vm":
            scene[DEVICE_B].world.instances.clear()
        elif case == "record":
            begun = await keep.get(runkeep.PLACED, task, placement)
            assert begun is not None
            del begun["order"]
            await keep.put(runkeep.PLACED, task, placement, begun)
        else:
            attempt["state"] = "cancelled"
        await judged(second)
        await until(lambda: rows(scene[DEVICE_B], VMS)[0][0] == "deleted")
        await until(lambda: all(task.done() for task in second.tasks.values()))
        assert await keep.placed() == []
        if case != "withdrawn":
            assert attempt["state"] == "running"  # the hub's lease ends it
            attempt["state"] = "lost"
        return await run

    result = carried(scene, hub, then)
    reason = ("cancelled", "cancelled") if case == "withdrawn" else ("error", "vm_lost")
    assert (result["state"], result["reason"]) == reason
    assert len(scene[DEVICE_B].world.started) == 1
    assert rows(scene[DEVICE_B], "SELECT count(*) FROM runner.placed_result") == [(0,)]


@pytest.mark.parametrize("readable", [True, False])
def test_a_run_no_target_takes_up_keeps_its_vm_only_as_long_as_its_command_may_run(
    scene: dict[str, Device], readable: bool
) -> None:
    """The hub stopped placing runs on the device, so the reconcile step asks no target to follow any."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)

    async def then(first: Target, _following: Callable[[], Target], _run: Any) -> None:
        await follows(scene)
        await stop(first)
        first.follow = lambda _orders: None  # type: ignore[method-assign]
        runs = carrier(scene, hub).runs
        await runs.reconcile()
        await runs.workvms.reconcile()
        ((placement, here),) = runs.placed_here.items()
        await runs.files_pass()
        assert rows(scene[DEVICE_B], VMS) == [("running", None)]
        if readable:
            scene[DEVICE_B].world.now += timedelta(seconds=testrun.DEFAULT_TIMEOUT + testrun.LOST_SECONDS)
        else:
            begun = {key: value for key, value in here.begun.items() if key != "job_started_at"}
            runs.placed_here[placement] = dataclasses.replace(here, begun=begun)
        await runs.files_pass()
        assert (runs.placed_here, await runs.keep.placed()) == ({}, [])

    carried(scene, hub, then)
    assert rows(scene[DEVICE_B], VMS) == [("deleted", "restart")]
