"""A restart of the runner on the session's device throws no placed test run away (PR 3021;
docs/platform/spec/13-work-vm.md section 12): the next runner follows the attempt on the other device by the ticket the
one before it kept. The scene, the devices and the hub in memory are those of `test_placed_run`."""

from __future__ import annotations

import asyncio
import dataclasses
import json
from collections.abc import Awaitable, Callable
from typing import Any

import psycopg
import pytest

from agent_runner import sealfile
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.runplace.source import CANCEL, GONE, Source
from agent_runner.workvm import runkeep, testrun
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

            def runner() -> Runs:
                runs = runs_of(a, lambda _context: source)
                runs.keep = runkeep.Folder(directory=a.world.tmp / "run-files", log=a.world.logs.append)
                runs.cancel_placement = cancel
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
    assert (len(hub.tickets), len(hub.attempts), hub.cancels) == (1, 1, [])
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


def test_a_placed_run_given_up_before_its_first_attempt_cancels_nothing(scene: dict[str, Device]) -> None:
    """The run still waited for a device when the runner stopped, and the next one cannot follow it."""
    hub = FakeHub(choose=lambda refused: None)

    async def then(_old: Runs, new: Runs, _source: Source) -> OperationFailed:
        new.served = lambda _context: False
        assert await new.reconcile() == 1
        with pytest.raises(OperationFailed) as failed:
            await new.execute(again())
        return failed.value

    assert restarted(scene, hub, at=None, then=then).message == testrun.RESTARTED
    assert (len(hub.tickets), hub.attempts, hub.cancels) == (1, {}, [])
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
