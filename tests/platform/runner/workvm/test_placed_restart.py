"""A restart of the runner on the session's device throws no placed test run away (PR 3021;
docs/platform/spec/13-work-vm.md section 12): the next runner follows the attempt on the other device by the ticket the
one before it kept. Nor does a restart of the runner on the device the run was placed on: its next runner follows the
job in the VM. The scene, the devices and the hub in memory are those of `test_placed_run`."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import gc
import json
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextvars import ContextVar
from datetime import timedelta
from itertools import count
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_runner import bulkio, lifecycle, registry, sealfile
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.runplace import shutdown
from agent_runner.runplace import target as placed_target
from agent_runner.runplace.source import CANCEL, GONE, MAY_HAVE_RUN, WORK_START, Source
from agent_runner.runplace.target import CUT_OFF, Target
from agent_runner.runplace.wiring import TARGET_ATTRIBUTE
from agent_runner.sync.http import HubTransportError
from agent_runner.workvm import lifetime, resultfiles, runkeep, service, sync, tasks, testrun
from agent_runner.workvm.jobs import ShellResult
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


ATTEMPTS = "SELECT placement_id::text FROM runner.test_run ORDER BY placement_id"
"""The attempts the rows of the runs name."""


def restarted(
    devices: dict[str, Device],
    hub: FakeHub,
    *,
    at: str | None,
    named: bool = False,
    then: Callable[[Runs, Runs, Source], Awaitable[Any]],
) -> Any:
    """Stop A's runner once it asked and the attempt of its run is `at` (None: no attempt), with `named` only once the
    run's row names that attempt as well: the hub knows it a moment before. `then(old, new, source)` with the next
    runner over the same store and files, before it looked at the runs."""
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

            def reached() -> bool:
                there = bool(hub.tickets) and state_of(hub) == at
                return there and (not named or rows(a, ATTEMPTS) == [(*hub.attempts,)])

            await until(lambda: task.done() or reached())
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


def test_a_placed_run_the_hub_places_no_more_is_not_started_again_after_the_restart(scene: dict[str, Device]) -> None:
    """The switch went off while the runner restarted. Red before: the operation's next attempt ran the command a
    second time, on the session's own device."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)

    async def then(_old: Runs, new: Runs, _source: Source) -> dict[str, Any]:
        new.served = lambda _context: False
        await new.reconcile()
        return await new.execute(again())

    result = restarted(scene, hub, at="running", then=then)
    assert (result["state"], result["reason"], result["tail"]) == ("error", "vm_lost", MAY_HAVE_RUN)
    assert hub.cancels == ["operation_ended"]
    assert scene[DEVICE_A].world.started == []
    assert rows(scene[DEVICE_A], "SELECT state, result->>'reason' FROM runner.test_run") == [("error", "vm_lost")]


def test_a_placed_run_whose_record_cannot_be_read_ends_with_the_restart_and_its_attempt(
    scene: dict[str, Device],
) -> None:
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)

    async def then(_old: Runs, new: Runs, _source: Source) -> OperationFailed:
        assert new.keep is not None
        begun = await new.keep.get(runkeep.BEGUN, TASK, OP)
        assert begun is not None
        del begun["digest"]
        await new.keep.put(runkeep.BEGUN, TASK, OP, begun)
        await new.reconcile()
        with pytest.raises(OperationFailed) as failed:
            await new.execute(again())
        assert not new.active
        return failed.value

    failed = restarted(scene, hub, at="running", then=then)
    assert (failed.code, failed.retryable, failed.message) == ("workvm_unavailable", True, testrun.RESTARTED)
    assert hub.cancels == ["operation_ended"]
    assert rows(scene[DEVICE_A], "SELECT state, result->>'reason' FROM runner.test_run") == [("error", "restart")]


@pytest.mark.parametrize(("record", "lasted"), [("unreadable", 0), ("missing", 5000), ("never written", 0)])
def test_a_placed_run_that_ended_with_the_restart_never_starts_again_on_the_device_of_its_session(
    scene: dict[str, Device], monkeypatch: pytest.MonkeyPatch, record: str, lasted: int
) -> None:
    """The run ends `restart` for want of its record, and by the operation's next attempt the switch is off. Red before:
    that attempt ran the command a second time, on the session's own device; then its answer lost the resources and the
    duration the run's row has. Only the look at the runs of the runner before (`reconcile`) measures that duration
    (`lasted`); a run that ends without a result of its target has 0 there."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)
    write = runkeep._write

    def full(*_args: Any) -> None:
        raise OSError("full")

    if record == "never written":
        monkeypatch.setattr(runkeep, "_write", full)

    async def then(_old: Runs, new: Runs, _source: Source) -> dict[str, Any]:
        assert new.keep is not None
        monkeypatch.setattr(runkeep, "_write", write)
        if record == "unreadable":
            begun = await new.keep.get(runkeep.BEGUN, TASK, OP)
            assert begun is not None
            del begun["digest"]
            await new.keep.put(runkeep.BEGUN, TASK, OP, begun)
        elif record == "missing":
            new.keep.path(TASK, OP, runkeep.BEGUN).unlink()
        scene[DEVICE_A].world.now += timedelta(seconds=5)
        await new.reconcile()
        with pytest.raises(OperationFailed) as failed:
            await new.execute(again())
        assert (failed.value.retryable, failed.value.message) == (True, testrun.RESTARTED)
        new.served = lambda _context: False
        return await new.execute(again())

    result = restarted(scene, hub, at="running", then=then)
    assert (result["state"], result["reason"], result["tail"]) == ("error", "vm_lost", MAY_HAVE_RUN)
    assert scene[DEVICE_A].world.started == []
    ((run_id, stored, resources),) = rows(scene[DEVICE_A], "SELECT run_id, result, resources FROM runner.test_run")
    assert (run_id, stored["reason"], stored["duration_ms"]) == (result["run_id"], "restart", lasted)
    assert resources["cpus"] == PARAMS["cpus"]  # ADR-390 section 6: every run says its resources
    assert (result["resources"], result["duration_ms"]) == (resources, lasted)


def next_runner(devices: dict[str, Device], before: Runs) -> Runs:
    """One more runner of A over the same store and files."""
    a = devices[DEVICE_A]
    runs = runs_of(a, before.placed)
    runs.keep = runkeep.Folder(directory=a.world.tmp / "run-files", log=a.world.logs.append)
    runs.cancel_placement, runs.close_ticket = before.cancel_placement, before.close_ticket
    return runs


@pytest.mark.parametrize("places", [False, True])
@pytest.mark.parametrize("taken", [again, ctx], ids=["taken up", "tried again"])
def test_a_placed_run_that_ended_never_runs_again_when_its_result_could_not_be_kept(
    scene: dict[str, Device], monkeypatch: pytest.MonkeyPatch, taken: Callable[[], OperationContext], places: bool
) -> None:
    """The runner restarts between the record of the run's result and the end of its operation, and only the run's row
    has the result. Red before: with the switch off by then the command ran a second time, on the session's own device;
    with it on (`places`) the operation failed, although the result was there."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)
    write = runkeep._write

    def full(part: Any, *args: Any) -> None:
        if ".result" in part.name:
            raise OSError("full")
        write(part, *args)

    monkeypatch.setattr(runkeep, "_write", full)

    async def then(_old: Runs, new: Runs, _source: Source) -> dict[str, Any]:
        await new.reconcile()
        await ends(scene)
        assert (await new.execute(again()))["tail"] == PYTEST_PASS.decode()
        last = next_runner(scene, new)
        last.served = lambda _context: places
        assert await last.reconcile() == 0
        return await last.execute(taken())

    result = restarted(scene, hub, at="running", then=then)
    assert (result["state"], result["exit_code"], result["reason"]) == ("passed", 0, None)
    assert result["tail"] == testrun.OUTPUT_LOST
    assert (scene[DEVICE_A].world.started, len(scene[DEVICE_B].world.started)) == ([], 1)
    assert (len(hub.attempts), len(hub.tickets)) == (1, 1)
    assert rows(scene[DEVICE_A], "SELECT run_id, state FROM runner.test_run") == [(result["run_id"], "passed")]


def test_a_kept_result_is_the_end_of_a_placed_run_whose_row_does_not_know_it_yet(scene: dict[str, Device]) -> None:
    """The runner died between the two writes, and the switch is off by the next start. Red before: the result was
    replaced by `vm_lost`."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)

    async def then(_old: Runs, new: Runs, _source: Source) -> dict[str, Any]:
        await new.reconcile()
        await ends(scene)
        await new.execute(again())
        async with new.store.db.connection() as conn:
            await conn.execute("UPDATE runner.test_run SET state = 'running', ended_at = NULL, result = NULL")
        last = next_runner(scene, new)
        last.served = lambda _context: False
        assert await last.reconcile() == 1
        return await last.execute(again())

    result = restarted(scene, hub, at="running", then=then)
    assert (result["state"], result["tail"]) == ("passed", PYTEST_PASS.decode())
    assert (scene[DEVICE_A].world.started, hub.cancels) == ([], [])
    assert rows(scene[DEVICE_A], "SELECT state, result->>'state' FROM runner.test_run") == [("passed", "passed")]


ATTEMPT = "0193000a-0000-7000-8000-0000000000c1"
SIZED = {"declared": None, "cpus": 2, "reason": "requested", "message": "No resource declaration - 2 CPU / 4 GiB."}


def after(
    device: Device,
    *earlier: tuple[str | None, dict[str, Any] | None],
    apart: int = 1,
    lost: int | None = None,
    states: str = "",
    snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The operation's answer on a device whose runs the hub places no more, after its `earlier` runs: the attempt the
    hub had named and the result of the row. The clock reads `apart` seconds more at each one. The runner kept the
    result of the run `lost`, which a restart ended, and with it the record `snapshot` of the workspace. `states` has a
    digit per run, whose repetition is the digest of its workspace; without it all runs had the same one."""
    operation(device)
    with psycopg.connect(device.world.dsn, autocommit=True) as conn:
        for index, (placement, result) in enumerate(earlier):
            at = START + timedelta(seconds=index * apart)
            conn.execute(
                "INSERT INTO runner.test_run (run_id, operation_id, session_id, task_id, org_id, wg_id, kind, command,"
                " cwd, cpus, timeout_seconds, digest, state, started_at, ended_at, result, placement_id, resources)"
                " VALUES (%s, %s, %s, %s, %s, %s, 'unit', 'pytest -q', '/workspace', 2, 60, %s, 'error', %s, %s,"
                " %s::jsonb, %s, %s::jsonb)",
                (
                    f"tr-{index:012x}",
                    *(OP, SESSION, TASK, WG, WG, (states[index] if states else "0") * 64, at, at),
                    None if result is None else json.dumps({"run_id": f"tr-{index:012x}", "state": "error", **result}),
                    placement,
                    json.dumps(SIZED),
                ),
            )

    async def main() -> dict[str, Any]:
        async with stores({DEVICE_A: device}):
            runs = runs_of(device, lambda _context: None)
            runs.served = lambda _context: False
            if lost is not None:
                runs.keep = runkeep.Folder(directory=device.world.tmp / "run-files", log=device.world.logs.append)
                ended = {"run_id": f"tr-{lost:012x}", "reason": "restart", "tail": "collected 3 items"}
                assert await runs.keep.put(runkeep.LOST, TASK, OP, ended)
                if snapshot is not None:
                    assert await runs.keep.put(runkeep.SNAPSHOT, TASK, OP, snapshot)
                runs.settled.set()
            return await runs.execute(ctx())

    return asyncio.run(main())


@pytest.mark.parametrize(
    "earlier",
    [
        [(ATTEMPT, {"reason": "start_failed", "unstarted": True})],
        [(None, {"reason": "restart"})],
        [(ATTEMPT, {"reason": "restart", "unstarted": True}), (OP, {"reason": "start_failed", "unstarted": True})],
    ],
    ids=["proven", "never placed", "every one proven"],
)
def test_an_operation_whose_command_cannot_have_started_elsewhere_still_runs_on_the_device_of_its_session(
    scene: dict[str, Device], earlier: list[tuple[str | None, dict[str, Any] | None]]
) -> None:
    """Each earlier run is proven never to have started, or ended with a restart before the hub named an attempt."""
    assert after(scene[DEVICE_A], *earlier)["state"] == "passed"
    assert len(scene[DEVICE_A].world.started) == 1


PROVEN = (OP, {"reason": "start_failed", "unstarted": True})
PASSED = {"state": "passed", "exit_code": 0, "reason": None}


@pytest.mark.parametrize("apart", [1, 0, -1], ids=["clock set back", "equal times", "in order"])
@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        (PASSED, ("passed", 0, None, testrun.OUTPUT_LOST)),
        ({"reason": "restart"}, ("error", None, "vm_lost", MAY_HAVE_RUN)),
    ],
    ids=["ended", "may have started"],
)
def test_no_time_of_a_run_hides_an_earlier_one_that_may_have_started(
    scene: dict[str, Device], stored: dict[str, Any], expected: tuple[Any, ...], apart: int
) -> None:
    """One run may have started and one is proven unstarted. The clock may have been set back between them, so neither
    the times nor the random run IDs say which was the later one. Red before for the first two orders: the proven one
    counted alone, and the command ran a second time, on the session's own device."""
    result = after(scene[DEVICE_A], (ATTEMPT, stored), PROVEN, apart=apart)
    assert (result["state"], result["exit_code"], result["reason"], result["tail"]) == expected
    assert result["run_id"] == "tr-000000000000"
    assert scene[DEVICE_A].world.started == []


def test_several_results_of_an_operation_answer_nothing(scene: dict[str, Device]) -> None:
    """The hub gives one start per operation, so two results contradict it: neither is told as the operation's."""
    result = after(scene[DEVICE_A], (ATTEMPT, PASSED), (OP, PASSED))
    assert (result["state"], result["exit_code"], result["reason"]) == ("error", None, "vm_lost")
    assert result["tail"] == MAY_HAVE_RUN
    assert scene[DEVICE_A].world.started == []


@pytest.mark.parametrize(
    ("other", "expected"),
    [((OP, {"reason": "restart", "duration_ms": 9}), (0, 0, None)), (PROVEN, (7, 3, SIZED))],
    ids=["may have started as well", "proven unstarted"],
)
def test_an_answer_for_a_run_that_may_have_started_keeps_its_figures_and_claims_no_order(
    scene: dict[str, Device], other: tuple[str, dict[str, Any]], expected: tuple[Any, ...]
) -> None:
    """The row of the only run that may have started gives the figures; of several, none speaks for the operation. The
    clock may have been set back, so nothing says that the named run followed the one the restart ended. Red before:
    the figures were 0 and missing, and the answer said that the platform started the ended run again as the other."""
    figures = {"duration_ms": 7, "ready_ms": 3}
    result = after(scene[DEVICE_A], (ATTEMPT, {"reason": "restart", **figures}), other, lost=1)
    assert (result["run_id"], result["reason"], result["exit_code"]) == ("tr-000000000000", "vm_lost", None)
    assert (result["duration_ms"], result["ready_ms"], result.get("resources")) == expected
    head, tail = result["tail"].split("\n", 1)
    assert head.endswith("Run tr-000000000001 of this operation was ended by a restart of the runner (reason restart).")
    assert "collected 3 items" in tail
    assert "new run" not in tail
    assert tail.endswith(MAY_HAVE_RUN)
    assert scene[DEVICE_A].world.started == []


UNPROVEN = (ATTEMPT, {"reason": "restart"})


@pytest.mark.parametrize("apart", [1, -1], ids=["in order", "clock set back"])
@pytest.mark.parametrize(
    ("other", "states", "snapshot", "note"),
    [
        (UNPROVEN, "01", None, testrun.UNSURE),
        (UNPROVEN, "01", {"digest": "1" * 64, "anew": True, "requested": "0" * 64}, testrun.UNSURE),
        (UNPROVEN, "10", {"digest": "1" * 64, "anew": True, "requested": "0" * 64}, testrun.UNSURE),
        (UNPROVEN, "01", {"digest": "1" * 64, "anew": True, "requested": None}, testrun.UNSURE),
        (UNPROVEN, "11", {"digest": "1" * 64, "anew": True, "requested": None}, testrun.UNCHECKED),
        (PROVEN, "11", {"digest": "1" * 64, "anew": True, "requested": None}, testrun.UNCHECKED),
        # the record of a later attempt, which exported once more and ended before it had a row
        (UNPROVEN, "11", {"digest": "2" * 64, "anew": True, "requested": None}, testrun.UNCHECKED),
        (UNPROVEN, "11", {"digest": "1" * 64, "anew": True}, testrun.UNCHECKED),  # of a runner before `requested`
        (UNPROVEN, "11", {"digest": "2" * 64, "anew": True}, None),
        (UNPROVEN, "00", {"digest": "1" * 64, "anew": True, "requested": "0" * 64}, None),
        (UNPROVEN, "00", None, None),
        (PROVEN, "10", {"digest": "0" * 64, "anew": False, "requested": "0" * 64}, testrun.UNSURE),
        (PROVEN, "01", {"digest": "1" * 64, "anew": True, "requested": "0" * 64}, None),
    ],
)
def test_an_answer_for_runs_that_may_have_started_says_of_none_on_which_workspace_it_ran(
    scene: dict[str, Device],
    *,
    other: tuple[str, dict[str, Any]],
    states: str,
    snapshot: dict[str, Any] | None,
    note: str | None,
    apart: int,
) -> None:
    """The named run is only the one with the smallest random ID, and nothing says that its command started. Red before:
    where its digest was another one than the requested, or than the one of the run with the earliest time, the answer
    said that it ran on the session's workspace; where only the other run's was, it said nothing. Red before as well:
    where nobody knew the requested workspace, it said that the runs did not all have it."""
    result = after(scene[DEVICE_A], UNPROVEN, other, apart=apart, lost=1, states=states, snapshot=snapshot)
    assert (result["run_id"], result["reason"]) == ("tr-000000000000", "vm_lost")
    said = [text for text in (testrun.ANEW, testrun.UNSURE, testrun.UNCHECKED) if text in result["tail"]]
    assert said == ([] if note is None else [note])
    assert result["tail"].endswith(MAY_HAVE_RUN)
    assert scene[DEVICE_A].world.started == []


def test_the_only_run_that_may_have_started_is_given_its_workspace_without_a_word_that_it_ran(
    scene: dict[str, Device],
) -> None:
    """Its row says `vm_lost`, so the answer knows the run and its workspace, but not whether its command started. Red
    before: the answer said that it ran on the session's workspace."""
    snapshot = {"digest": "1" * 64, "anew": True, "requested": "0" * 64}
    lost_vm = (ATTEMPT, {"reason": "vm_lost"})
    result = after(scene[DEVICE_A], lost_vm, PROVEN, lost=1, states="10", snapshot=snapshot)
    assert (result["run_id"], result["reason"]) == ("tr-000000000000", "vm_lost")
    assert testrun.ANEW in result["tail"]
    assert " ran " not in result["tail"]
    assert result["tail"].endswith(MAY_HAVE_RUN)
    assert scene[DEVICE_A].world.started == []


@pytest.mark.parametrize("places", [False, True])
def test_an_operation_tried_again_answers_with_the_kept_result_of_its_placed_run(
    scene: dict[str, Device], places: bool
) -> None:
    """Its row says that it ended, its sealed result is there, and the attempt is no resumed one."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)

    async def then(_old: Runs, new: Runs, _source: Source) -> tuple[dict[str, Any], dict[str, Any]]:
        await new.reconcile()
        await ends(scene)
        first = await new.execute(again())
        last = next_runner(scene, new)
        last.served = lambda _context: places
        assert await last.reconcile() == 0
        return first, await last.execute(ctx())

    first, second = restarted(scene, hub, at="running", then=then)
    assert (second["state"], second["tail"]) == ("passed", PYTEST_PASS.decode())
    assert second["run_id"] == first["run_id"]
    assert (scene[DEVICE_A].world.started, len(scene[DEVICE_B].world.started)) == ([], 1)
    assert (len(hub.attempts), len(hub.tickets)) == (1, 1)
    assert rows(scene[DEVICE_A], "SELECT run_id, state FROM runner.test_run") == [(first["run_id"], "passed")]


def test_an_operation_with_an_unproven_run_is_still_placed_again_by_the_hub(scene: dict[str, Device]) -> None:
    """The usual case with the switch on: the first run lost its record before its command started, the hub places the
    operation again, and the later run's result is the one answer. The runner stops once B has the first run's VM and
    A's row names the attempt. Stopped as soon as the hub knew the attempt, the row did not name it: nobody ended it,
    and its start on B still stood in B's queue before the one of the later run, whose bound there ran out on B's
    clock, which only moves when somebody waits. B refused the later attempt then, and the hub made a third one."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)

    async def then(_old: Runs, new: Runs, _source: Source) -> tuple[dict[str, Any], dict[str, Any]]:
        assert new.keep is not None
        new.keep.path(TASK, OP, runkeep.BEGUN).unlink()
        await new.reconcile()
        assert (state_of(hub), hub.cancels) == ("cancelled", ["operation_ended"])
        with pytest.raises(OperationFailed):
            await new.execute(again())
        hub.by_operation.clear()  # as the hub: an attempt that ended before its start stands in no new one's way
        first = await new.execute(ctx())
        last = next_runner(scene, new)
        await last.reconcile()
        assert last.keep is not None
        last.keep.path(TASK, OP, runkeep.RESULT).unlink()
        return first, await last.execute(ctx())

    first, second = restarted(scene, hub, at="accepted", named=True, then=then)
    assert (first["state"], second["state"], second["run_id"]) == ("passed", "passed", first["run_id"])
    assert second["tail"].endswith(testrun.OUTPUT_LOST)  # after the note about the run the restart ended
    assert [attempt["state"] for attempt in hub.attempts.values()] == ["cancelled", "ended"]
    assert rows(scene[DEVICE_A], ATTEMPTS) == [(attempt,) for attempt in sorted(hub.attempts)]
    assert scene[DEVICE_A].world.started == []
    assert len(scene[DEVICE_B].world.started) == 1
    assert sorted(rows(scene[DEVICE_A], "SELECT result->>'reason' FROM runner.test_run"), key=str) == [
        ("restart",),
        (None,),
    ]


@pytest.mark.parametrize(
    ("stored", "reason", "tail"),
    [
        (None, "vm_lost", MAY_HAVE_RUN),
        ({"reason": "restart"}, "vm_lost", MAY_HAVE_RUN),
        ({"reason": "start_failed"}, "vm_lost", MAY_HAVE_RUN),
        ({"reason": "vm_lost"}, "vm_lost", MAY_HAVE_RUN),
        ({"reason": "transfer_failed"}, "transfer_failed", testrun.OUTPUT_LOST),
        ({"reason": "of a later runner"}, "of a later runner", testrun.OUTPUT_LOST),
    ],
    ids=["no result", "restart", "start_failed", "vm_lost", "transfer_failed", "unknown"],
)
def test_an_operation_whose_command_may_have_started_elsewhere_never_runs_on_the_device_of_its_session(
    scene: dict[str, Device], stored: dict[str, Any] | None, reason: str, tail: str
) -> None:
    """Whatever its earlier run ended with: only a proof that the command never started lets it run. Red before for
    every reason but `restart` and `vm_lost`."""
    result = after(scene[DEVICE_A], (ATTEMPT, stored))
    assert (result["run_id"], result["state"]) == ("tr-000000000000", "error")
    assert (result["reason"], result["tail"]) == (reason, tail)
    assert scene[DEVICE_A].world.started == []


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


@pytest.mark.parametrize("answers", [True, False])
def test_the_daemon_closes_a_ticket_at_the_hub_and_ends_the_run_also_when_the_hub_is_away(
    scene: dict[str, Device], monkeypatch: pytest.MonkeyPatch, answers: bool
) -> None:
    hub = FakeHub(choose=lambda refused: None)
    asked: list[tuple[str, dict[str, Any]]] = []

    class Link:
        def __init__(self, _context: Any) -> None:
            pass

        async def post(self, path: str, body: Mapping[str, Any]) -> Any:
            asked.append((path, dict(body)))
            if not answers:
                raise HubTransportError("away")
            return await hub.post_for(DEVICE_A)(path, body)

    monkeypatch.setattr(service, "HubLink", Link)

    async def then(_old: Runs, new: Runs, _source: Source) -> None:
        new.close_ticket = service._ticket_close(SimpleNamespace())
        new.served = lambda _context: False
        assert await new.reconcile() == 1
        with pytest.raises(OperationFailed) as failed:
            await new.execute(again())
        assert failed.value.message == testrun.RESTARTED

    restarted(scene, hub, at=None, then=then)
    ((path, body),) = asked
    (ticket,) = hub.tickets
    assert (path, body["action"], body["ticket"]) == (WORK_START, "close", ticket)
    assert (body["operation_id"], body["session_id"], body["cpus"]) == (OP, SESSION, PARAMS["cpus"])
    assert hub.closes == ([ticket] if answers else [])
    failed = [line for line in scene[DEVICE_A].world.logs if "ticket_close_failed" in line]
    assert [line.endswith("error=HubTransportError") for line in failed] == ([] if answers else [True])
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


def test_a_placed_run_is_sent_its_kept_workspace_that_could_not_be_read_for_a_moment(
    scene: dict[str, Device], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: one read that failed took the workspace for another one, and the attempt failed for want of it."""
    hub = FakeHub(choose=lambda refused: None)
    read, failures = sync._read_exact, [OSError("away")]

    def away(_size: int) -> bytes:
        raise failures.pop()

    def fails(reader: Any, size: int, write: Callable[[bytes], object]) -> str:
        """The disk fails in the middle of the content: `sync` makes its own error from it."""
        given: Any = SimpleNamespace(read=away) if failures else reader
        return read(given, size, write)

    async def then(_old: Runs, new: Runs, _source: Source) -> dict[str, Any]:
        monkeypatch.setattr(sync, "_read_exact", fails)
        hub.choose = lambda refused: DEVICE_B
        await new.reconcile()
        return await new.execute(again())

    assert restarted(scene, hub, at=None, then=then)["state"] == "passed"
    assert failures == []
    assert not any("snapshot_mismatch" in line for line in scene[DEVICE_A].world.logs)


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


@pytest.mark.parametrize("known", [True, False])
def test_a_placed_run_of_an_operation_that_ended_before_the_new_runner_looked_goes_with_its_attempt_and_ticket(
    scene: dict[str, Device], known: bool
) -> None:
    """Red before: the ticket stayed open, and an attempt the runner before had not heard of (`known` False) kept its
    target busy until a lease ended it."""
    hub = FakeHub(choose=lambda refused: DEVICE_B if known else None)
    runs_on(scene)

    async def then(_old: Runs, new: Runs, _source: Source) -> None:
        if not known:
            hub.choose = lambda refused: "0193000a-0000-7000-8000-0000000000c1"
            (ticket,) = hub.tickets
            hub._poll(DEVICE_A, {"operation_id": OP, "session_id": SESSION, "ticket": ticket, "cpus": 2})
        operation(scene[DEVICE_A], state="expired")
        await new.reconcile()
        await new.files_pass()
        assert (new.active, new.survivors) == ({}, {})

    restarted(scene, hub, at="running" if known else None, then=then)
    assert (hub.closes, len(hub.cancels), state_of(hub)) == ([*hub.tickets], int(known), "cancelled")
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


# -- a restart of the device the run was placed on ---------------------------------------------------------------------


def carrier(devices: dict[str, Device], hub: FakeHub) -> Target:
    """A runner process of B: its own memory over the same store, disk and VMs."""
    b = devices[DEVICE_B]
    assert b.vms is not None
    deps = b.world.deps(b.vms.deps.db)
    deps.default_cpus, deps.run_lifetime = b.vms.deps.default_cpus, b.vms.deps.run_lifetime
    b.vms = WorkVms(deps)
    runs = runs_of(b)
    runs.keep = runkeep.Folder(directory=b.world.tmp / "run-files", log=b.world.logs.append)
    made = target_of(devices, hub, DEVICE_B, runs)
    follow = made.follow

    def owned(orders: Any) -> None:
        token = PROCESS.set(made)
        try:
            follow(orders)
        finally:
            PROCESS.reset(token)

    made.follow = owned  # type: ignore[method-assign]
    return made


PROCESS: ContextVar[Target | None] = ContextVar("PROCESS", default=None)
"""The runner process of B an asyncio task belongs to: whatever its target starts inherits it."""


class Others:
    """The tasks of the test's loop that are not of `target`'s process."""

    def __init__(self, target: Target) -> None:
        self.target = target

    def __contains__(self, task: asyncio.Task[Any]) -> bool:
        return task.get_context().get(PROCESS) is not self.target


async def judged(target: Target) -> None:
    """As the daemon task `workvm` does after a start: the runs first, then the VMs left over."""
    await target.runs.reconcile()
    await target.runs.workvms.reconcile()


async def stop(target: Target) -> None:
    """The daemon stops as the real one does: the shutdown hook, then the hub client is closed (`sync`), then every
    task that is left is cancelled at once and again (`lifecycle`)."""
    context = SimpleNamespace(**{TARGET_ATTRIBUTE: target})
    (hook,) = shutdown.HOOKS
    await hook.run(context)

    async def closed(_path: str, _body: Mapping[str, Any]) -> Mapping[str, Any]:
        raise RuntimeError("the hub client is closed")

    target.post = closed
    others: Any = Others(target)
    await lifecycle._finish_stray_tasks(lifecycle.STRAY_TASKS_S, others, teardown=lifecycle.TEARDOWN_S)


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


def test_the_attempts_end_before_the_hub_client_closes() -> None:
    """The hooks run in the order of the areas, and the one of `sync` closes the client the last sign needs."""
    names = [hook.name for hook in registry.shutdown_hooks()]
    assert names.index("placed-runs") < names.index("outbox-flush")


def test_a_daemon_without_a_target_stops_and_a_stopped_target_follows_nothing(scene: dict[str, Device]) -> None:
    hub = FakeHub(choose=lambda refused: DEVICE_B)

    async def main() -> None:
        await shutdown.leave(SimpleNamespace())
        async with stores(scene):
            target = carrier(scene, hub)
            await stop(target)
            target.follow([{"placement_id": OP, "state": "placed"}])
            assert (target.tasks, target.resumed, target.taking) == ({}, None, None)

    asyncio.run(main())


def test_a_target_that_stops_renews_the_lease_of_the_run_it_leaves(scene: dict[str, Device]) -> None:
    """Red before: the hub client was closed before the attempts were told to stop."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)
    events: list[str] = []

    def prepare(target: Target) -> None:
        target.report_seconds = 3600.0
        post = target.post

        async def noted(path: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
            answer = await post(path, body)
            events.append(str(body["event"]))
            return answer

        target.post = noted

    async def then(first: Target, following: Callable[[], Target], run: asyncio.Task[dict[str, Any]]) -> dict[str, Any]:
        await follows(scene)
        await stop(first)
        assert events == ["accepted", "started", "alive"]
        await judged(following())
        await ends(scene)
        return await run

    assert carried(scene, hub, then, prepare=prepare)["state"] == "passed"


@pytest.mark.parametrize("at", ["tail", "deletion"])
def test_a_run_whose_settling_the_stop_cuts_off_is_settled_by_the_next_runner(
    scene: dict[str, Device], monkeypatch: pytest.MonkeyPatch, at: str
) -> None:
    """Red before: its VM and its record went, and the finished run ended `vm_lost`."""
    monkeypatch.setattr(placed_target, "STOP_S", 0.05)
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    settling = asyncio.Event()

    async def hangs(*_args: Any, **_kwargs: Any) -> Any:
        settling.set()
        await asyncio.Event().wait()

    def prepare(target: Target) -> None:
        if at == "tail":
            target.runs._collect = hangs
        else:
            target.runs.workvms.delete = hangs

    async def then(first: Target, following: Callable[[], Target], run: asyncio.Task[dict[str, Any]]) -> dict[str, Any]:
        await settling.wait()
        await stop(first)
        second = following()
        assert len(await second.runs.keep.placed()) == 1
        if at == "deletion":  # the VM went after all, so only what was kept can answer
            scene[DEVICE_B].world.instances.clear()
        await judged(second)
        result = await run
        await until(lambda: all(task.done() for task in second.tasks.values()))
        assert await second.runs.keep.placed() == []
        return result

    result = carried(scene, hub, then, prepare=prepare)
    assert (result["state"], result["exit_code"], result["tail"]) == ("passed", 0, PYTEST_PASS.decode())
    assert len(scene[DEVICE_B].world.started) == 1
    assert rows(scene[DEVICE_B], VMS)[0][0] == "deleted"


def test_a_run_whose_record_was_kept_but_whose_job_never_began_says_so(scene: dict[str, Device]) -> None:
    """Red before: the next runner asked for a job the VM does not know, and the run ended `vm_lost`."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    kept = asyncio.Event()

    def prepare(target: Target) -> None:
        begin = target.runs._begin

        async def hangs(*args: Any) -> None:
            await begin(*args)
            kept.set()
            await asyncio.Event().wait()

        target.runs._begin = hangs

    async def then(first: Target, following: Callable[[], Target], run: asyncio.Task[dict[str, Any]]) -> dict[str, Any]:
        await kept.wait()
        await stop(first)
        await judged(following())
        return await run

    result = carried(scene, hub, then, prepare=prepare)
    assert (result["state"], result["reason"], result["tail"]) == ("error", "start_failed", CUT_OFF)
    assert scene[DEVICE_B].world.started == []
    assert rows(scene[DEVICE_B], VMS) == [("deleted", "run_ended")]


def test_a_run_whose_vm_is_silent_after_the_restart_still_tells_its_last_lines(scene: dict[str, Device]) -> None:
    """Red before: the mirror went with the runner before, and the run ended without any output."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)
    world = scene[DEVICE_B].world

    async def then(first: Target, following: Callable[[], Target], run: asyncio.Task[dict[str, Any]]) -> dict[str, Any]:
        await until(lambda: sum(command == "wait" for _vm, command in world.shell_calls) > 2)
        await stop(first)
        world.helper_fail["wait"] = ShellResult(255, b"", False)
        second = following()
        clock = count(0.0, 60.0)
        second.runs.clock = lambda: next(clock)
        await judged(second)
        return await run

    result = carried(scene, hub, then)
    assert (result["state"], result["reason"], result["tail"]) == ("error", "vm_lost", "collected 3 items\n")


@pytest.mark.parametrize("case", ["fails", "stops"])
def test_a_run_taken_up_that_nobody_follows_yet_leaves_no_vm_or_the_whole_run(
    scene: dict[str, Device], monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """Without a scratch directory the run cannot go on here, so its VM goes; a runner that stops at that moment leaves
    it to the next one. Red before: the VM stayed without a record in the first case, and went in the second."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)

    async def then(
        first: Target, following: Callable[[], Target], run: asyncio.Task[dict[str, Any]]
    ) -> dict[str, Any] | None:
        await follows(scene)
        await stop(first)
        second = following()
        reached = asyncio.Event()

        @contextlib.asynccontextmanager
        async def scratch(*_args: Any) -> AsyncIterator[Any]:
            reached.set()
            if case == "fails":
                raise OSError("full")
            await asyncio.Event().wait()
            yield

        with monkeypatch.context() as patched:
            patched.setattr(bulkio, "scratch_dir", scratch)
            await judged(second)
            await asyncio.wait_for(reached.wait(), 20)
            if case == "stops":
                await stop(second)
            else:
                await until(lambda: rows(scene[DEVICE_B], VMS) == [("deleted", "run_ended")])
                await until(lambda: all(task.done() for task in second.tasks.values()))
        assert len(await second.runs.keep.placed()) == int(case == "stops")
        if case == "fails":
            return None
        await judged(following())
        await ends(scene)
        return await run

    result = carried(scene, hub, then)
    if case == "stops":
        assert (result["state"], result["tail"]) == ("passed", PYTEST_PASS.decode())
    assert len(scene[DEVICE_B].world.started) == 1


@pytest.mark.parametrize("output", [b"collected 3 items\n", b""])
def test_a_run_whose_vm_did_not_outlive_the_restart_says_so_with_its_last_lines(
    scene: dict[str, Device], output: bytes
) -> None:
    """Red before: the output kept last was thrown away, and the run ended only once the hub's lease was over."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    scene[DEVICE_B].world.scripts["pytest -q"] = (output, "running", None)

    async def then(first: Target, following: Callable[[], Target], run: asyncio.Task[dict[str, Any]]) -> dict[str, Any]:
        await until(lambda: sum(command == "wait" for _vm, command in scene[DEVICE_B].world.shell_calls) > 2)
        await stop(first)
        scene[DEVICE_B].world.instances.clear()
        second = following()
        await judged(second)
        result = await run
        await until(lambda: all(task.done() for task in second.tasks.values()))
        assert await second.runs.keep.placed() == []
        return result

    result = carried(scene, hub, then)
    assert (result["state"], result["reason"], result["tail"]) == ("error", "vm_lost", output.decode())
    assert result["log"] == ({"bytes": len(output), "kept": "nowhere"} if output else None)
    assert (state_of(hub), len(scene[DEVICE_B].world.started)) == ("ended", 1)
    assert rows(scene[DEVICE_B], VMS)[0][0] == "deleted"


def test_a_run_goes_on_while_the_runs_of_the_device_itself_are_still_judged(scene: dict[str, Device]) -> None:
    """Red before: its lease was renewed only after that, which may take longer than the lease."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)

    async def then(first: Target, following: Callable[[], Target], run: asyncio.Task[dict[str, Any]]) -> dict[str, Any]:
        await follows(scene)
        await stop(first)
        second = following()
        others, last = asyncio.Event(), second.runs._owe

        async def slow() -> None:
            await others.wait()
            await last()

        second.runs._owe = slow
        judging = asyncio.create_task(judged(second))
        await until(lambda: second.tasks)
        await ends(scene)
        result = await run
        assert not second.runs.settled.is_set()
        others.set()
        await judging
        assert await second.runs.reconcile() == 0  # a repeated look finds nothing left over
        assert second.runs.placed_here == {}
        return result

    assert carried(scene, hub, then)["state"] == "passed"


@pytest.mark.parametrize("stalled", ["saved", "ended"])
def test_a_disk_that_does_not_answer_never_holds_the_vm_of_a_run_that_ended(
    scene: dict[str, Device], monkeypatch: pytest.MonkeyPatch, stalled: str
) -> None:
    """Red before: the VM stayed for as long as the write of the output's or the run's end took."""
    monkeypatch.setattr(testrun, "KEEP_END_SECONDS", 0.05)
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)
    writing = asyncio.Event()

    def prepare(target: Target) -> None:
        put = target.runs.keep.put

        async def slow(kind: str, task_id: str, name: str, record: Mapping[str, Any]) -> bool:
            if stalled in record:
                writing.set()
                await asyncio.Event().wait()
            return bool(await put(kind, task_id, name, record))

        target.runs.keep.put = slow

    async def then(_first: Target, _following: Any, run: asyncio.Task[dict[str, Any]]) -> dict[str, Any]:
        if stalled == "saved":
            await writing.wait()
        await ends(scene)
        return await run

    result = carried(scene, hub, then, prepare=prepare)
    assert (writing.is_set(), result["state"], result["tail"]) == (True, "passed", PYTEST_PASS.decode())
    assert rows(scene[DEVICE_B], VMS) == [("deleted", "run_ended")]
    assert any("end_not_kept" in line for line in scene[DEVICE_B].world.logs)


def unread(target: Target, *, times: int) -> None:
    """The store does not answer the first `times` reads of the kept results."""
    read, failures = target._kept_results, [OSError("away")] * times

    async def reads() -> list[Any]:
        if failures:
            raise failures.pop()
        return await read()

    target._kept_results, target.pause = reads, 0.01  # type: ignore[method-assign]


@pytest.mark.parametrize("looked", ["before", "after", "late", "files left", "unread"])
def test_a_result_the_runner_before_kept_is_never_settled_or_offered_again(
    scene: dict[str, Device], monkeypatch: pytest.MonkeyPatch, looked: str
) -> None:
    """The restart came between the sealed result and the removal of the run's record; the next runner looks at the runs
    before or after the source took the result, or the time to take it is over by then, or result files of another run
    cannot be removed, or the kept results cannot be read at first. Red before: it took the run up again and settled it
    a second time, and so did a runner after one more restart."""
    monkeypatch.setattr(placed_target, "STOP_S", 0.05)

    def left(*_args: Any) -> None:
        raise OSError("read-only")

    if looked == "files left":
        monkeypatch.setattr(placed_target, "_sweep_parts", left)
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    forgetting = asyncio.Event()

    def prepare(target: Target) -> None:
        async def hangs(*_args: Any) -> None:
            forgetting.set()
            await asyncio.Event().wait()

        target._forget = hangs  # type: ignore[method-assign, assignment]

    async def then(first: Target, following: Callable[[], Target], run: asyncio.Task[dict[str, Any]]) -> dict[str, Any]:
        await forgetting.wait()
        await stop(first)
        if looked == "late":
            async with first.runs.store.db.connection() as conn:
                await conn.execute("UPDATE runner.placed_result SET keep_until = %s", (START - timedelta(days=1),))
        second = following()
        offer, offers = second._offer, asyncio.Event()

        async def waits(*args: Any, **kwargs: Any) -> None:
            await offers.wait()
            await offer(*args, **kwargs)

        second._offer = waits  # type: ignore[method-assign]
        unread(second, times=int(looked == "unread"))
        assert len(await second.runs.keep.placed()) == 1
        await until(lambda: second.resumed is not None and second.resumed.done())
        if looked in ("before", "files left", "unread"):
            await judged(second)
            await until(lambda: second.taking is not None and second.taking.done())
        offers.set()
        result = None if looked == "late" else await run
        await until(lambda: second.before and not second.kept)
        if looked in ("after", "late"):
            assert await second.runs.keep.placed() == []  # so one more restart finds nothing to go on with
            await judged(second)
        assert second.taking is not None
        await second.taking
        assert await second.runs.keep.placed() == []
        assert all(task.done() for task in second.tasks.values())
        assert rows(scene[DEVICE_B], "SELECT count(*) FROM runner.placed_result") == [(0,)]
        return result or {}

    assert carried(scene, hub, then, prepare=prepare).get("state") == (None if looked == "late" else "passed")
    logs = scene[DEVICE_B].world.logs
    assert sum("runplace ran " in line for line in logs) == 1
    said = [any(f"runplace {event} " in line for line in logs) for event in ("files_left", "results_unread")]
    assert said == [looked == "files left", looked == "unread"]


def test_a_result_taken_while_the_record_of_its_run_is_judged_is_never_settled_or_offered_again(
    scene: dict[str, Device], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next runner has read the record when the source takes the result, so record, result and `kept` are gone by
    the time the target looks: only `before` still names the attempt."""
    monkeypatch.setattr(placed_target, "STOP_S", 0.05)
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    forgetting = asyncio.Event()
    offered: list[str] = []
    carried_on: list[str] = []

    def prepare(target: Target) -> None:
        async def hangs(*_args: Any) -> None:
            forgetting.set()
            await asyncio.Event().wait()

        target._forget = hangs  # type: ignore[method-assign, assignment]

    async def then(first: Target, following: Callable[[], Target], run: asyncio.Task[dict[str, Any]]) -> dict[str, Any]:
        await forgetting.wait()
        await stop(first)
        second = following()
        still, offer, go_on = second.runs._still_runs, second._offer, second._carry_on
        loaded, taken = asyncio.Event(), asyncio.Event()

        async def judges(workvm_id: str) -> Any:
            loaded.set()
            await taken.wait()
            return await still(workvm_id)

        async def offers(placement: str, *args: Any, **kwargs: Any) -> None:
            offered.append(placement)
            await loaded.wait()
            await offer(placement, *args, **kwargs)

        async def carries(placement: str, here: Any) -> None:
            carried_on.append(placement)
            await go_on(placement, here)

        second.runs._still_runs = judges
        second._offer, second._carry_on = offers, carries  # type: ignore[method-assign]
        judging = asyncio.create_task(judged(second))
        result = await run
        await until(lambda: second.before and not second.kept)
        taken.set()
        await judging
        assert second.taking is not None
        await second.taking
        await until(lambda: all(task.done() for task in second.tasks.values()))
        assert await second.runs.keep.placed() == []
        assert rows(scene[DEVICE_B], "SELECT count(*) FROM runner.placed_result") == [(0,)]
        return result

    assert carried(scene, hub, then, prepare=prepare)["state"] == "passed"
    assert (len(offered), carried_on) == (1, [])
    assert sum("runplace ran " in line for line in scene[DEVICE_B].world.logs) == 1


@pytest.mark.parametrize("fails", ["removal", "listing", "stalled"])
def test_a_result_whose_record_cannot_be_removed_goes_with_it_after_the_next_restart(
    scene: dict[str, Device], monkeypatch: pytest.MonkeyPatch, fails: str
) -> None:
    """Red before: the result went alone, and the runner after the next restart settled the run a second time; or, with
    a disk that does not answer, it offered the result again that the source had."""
    monkeypatch.setattr(placed_target, "STOP_S", 0.05)
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    forgetting = asyncio.Event()

    def prepare(target: Target) -> None:
        async def hangs(*_args: Any) -> None:
            forgetting.set()
            await asyncio.Event().wait()

        target._forget = hangs  # type: ignore[method-assign, assignment]

    def broken(*_args: Any) -> Any:
        raise OSError("read-only")

    retiring = asyncio.Event()

    async def stalled(_placement: str) -> bool:
        retiring.set()
        await asyncio.Event().wait()
        return True

    async def then(first: Target, following: Callable[[], Target], run: asyncio.Task[dict[str, Any]]) -> dict[str, Any]:
        await forgetting.wait()
        await stop(first)
        with monkeypatch.context() as patched:
            second = following()
            if fails == "stalled":
                second.runs.keep.retire = stalled
            else:
                patched.setattr(runkeep, "_remove" if fails == "removal" else "_names", broken)
            result = await run
            await until(lambda: retiring.is_set() or (second.before and not second.kept))
            await stop(second)
        assert len(await second.runs.keep.placed()) == 1
        ((keep_until,),) = rows(scene[DEVICE_B], "SELECT keep_until FROM runner.placed_result")
        assert keep_until <= second.runs.store.now()  # its time is over, so nobody offers it again
        third = following()
        await until(lambda: third.before and not third.kept)
        await judged(third)
        assert third.taking is not None
        await third.taking
        assert await third.runs.keep.placed() == []
        assert rows(scene[DEVICE_B], "SELECT count(*) FROM runner.placed_result") == [(0,)]
        return result

    assert carried(scene, hub, then, prepare=prepare)["state"] == "passed"
    logs = scene[DEVICE_B].world.logs
    assert sum("runplace ran " in line for line in logs) == 1
    assert any("record_left" in line for line in logs) == (fails != "stalled")


OLD = "0193002d-0000-7000-8000-0000000000f1"
"""An attempt from before that nobody goes on with."""


class Stalled:
    """A disk that does not answer while it removes what is left of `OLD`, until `goes`."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.removing, self.goes = threading.Event(), threading.Event()
        remove, sweep = runkeep._remove, placed_target._sweep_parts

        def slow(root: Any, names: Any) -> None:
            if any(OLD in name for name in names):
                self.wait()
            remove(root, names)

        def slow_sweep(root: Any, needed: Any) -> None:
            if list(root.glob(f"{OLD}.*.parts")):
                self.wait()
            sweep(root, needed)

        monkeypatch.setattr(runkeep, "_remove", slow)
        monkeypatch.setattr(placed_target, "_sweep_parts", slow_sweep)

    def wait(self) -> None:
        self.removing.set()
        assert self.goes.wait(30)


async def leave(first: Target, other: str) -> str:
    """Put `other` of the attempt `OLD` beside the one run of `first`; the attempt of that run."""
    keep = first.runs.keep
    assert keep is not None
    ((task, placement),) = await keep.placed()
    if other == "left files":
        root = resultfiles.directory(first.scratch)
        root.mkdir(parents=True, exist_ok=True)
        (root / f"{OLD}.{task}.parts").write_bytes(b"x")
        return str(placement)
    begun = await keep.get(runkeep.PLACED, task, placement)
    assert begun is not None
    assert await keep.put(runkeep.PLACED, task, OLD, begun if other == "old result" else {})
    if other == "old result":
        ended = START - timedelta(days=1)
        async with first.runs.store.db.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.placed_result (placement_id, operation_id, session_id, source, sealed, sig,"
                " outcome, kept_at, keep_until) VALUES (%s, %s, %s, %s, %s, %s, 'passed', %s, %s)",
                (OLD, OP, SESSION, DEVICE_A, bytes(48), "A" * 86, ended, ended),
            )
    return str(placement)


@pytest.mark.parametrize("other", ["old result", "lost record", "left files"])
def test_what_is_left_of_another_run_never_holds_the_lease_of_a_run_that_goes_on(
    scene: dict[str, Device], monkeypatch: pytest.MonkeyPatch, other: str
) -> None:
    """Red before: the run was taken up only once the record of an old result, one nobody can go on with or left result
    files were removed, however long that took."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)
    alive = asyncio.Event()

    async def then(first: Target, following: Callable[[], Target], run: asyncio.Task[dict[str, Any]]) -> dict[str, Any]:
        await follows(scene)
        await stop(first)
        placement = await leave(first, other)
        disk = Stalled(monkeypatch)
        second = following()
        post = second.post

        async def noted(path: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
            if body["event"] == "alive":
                assert body["placement_id"] == placement
                alive.set()
            return await post(path, body)

        second.post = noted
        try:
            await judged(second)
            await until(disk.removing.is_set)
            await asyncio.wait_for(alive.wait(), 20)
            await ends(scene)
            result = await run
        finally:
            disk.goes.set()
        await until(lambda: all(task.done() for task in (*second.tasks.values(), second.taking) if task))
        await until(lambda: second.sweeping is not None and second.sweeping.done() and not second.runs.forgetting)
        assert await second.runs.keep.placed() == []
        assert list(resultfiles.directory(second.scratch).glob("*.parts")) == []
        assert rows(scene[DEVICE_B], "SELECT count(*) FROM runner.placed_result") == [(0,)]
        return result

    assert carried(scene, hub, then)["state"] == "passed"
    lost = f"runner.testrun attempt_lost placement_id={OLD}"
    assert (lost in scene[DEVICE_B].world.logs) == (other == "lost record")


def test_a_late_write_never_brings_a_forgotten_record_back(
    scene: dict[str, Device], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: the write went on after its caller had given it up, and the next runner found the record, later only
    when the runner died before it removed the record again."""
    world = scene[DEVICE_B].world
    folder = runkeep.Folder(directory=world.tmp / "run-files", log=world.logs.append)
    write, writing, goes = runkeep._write, threading.Event(), threading.Event()
    remove = runkeep._remove
    named: list[bool] = []

    def slow(*args: Any) -> None:
        writing.set()
        assert goes.wait(20)
        write(*args)

    def removes(*args: Any) -> None:
        named.append(folder.path(TASK, OP, runkeep.PLACED).exists())
        remove(*args)

    async def main() -> None:
        assert await folder.put(runkeep.PLACED, TASK, OP, {})
        assert await folder.placed() == [(TASK, OP)]
        monkeypatch.setattr(runkeep, "_write", slow)
        late = asyncio.ensure_future(folder.put(runkeep.PLACED, TASK, OP, {}))
        await until(writing.is_set)
        await folder.forget(TASK, OP)
        monkeypatch.setattr(runkeep, "_remove", removes)
        goes.set()
        assert not await late
        assert named == [False]  # the record had no name again, not even until this removal
        assert not await folder.put(runkeep.PLACED, TASK, OP, {})  # nor does one that only begins now
        assert await folder.placed() == []

    asyncio.run(main())


def test_a_record_that_cannot_be_removed_is_logged_and_never_written_again(scene: dict[str, Device]) -> None:
    world = scene[DEVICE_B].world
    folder = runkeep.Folder(directory=world.tmp / "kept-runs", log=world.logs.append)

    async def main() -> None:
        folder.directory.write_bytes(b"")  # no directory, so the removal fails
        assert not await folder.forget(TASK, OP)
        folder.directory.unlink()
        assert not await folder.put(runkeep.PLACED, TASK, OP, {})
        assert await folder.placed() == []

    asyncio.run(main())
    assert any("keep_failed kind=placed" in line for line in world.logs)


@pytest.mark.parametrize("disk", ["hangs", "slow", "fails_once", "fails"])
def test_the_end_of_a_run_is_kept_when_the_tail_uses_up_its_window_and_never_holds_the_deletion(
    scene: dict[str, Device], disk: str
) -> None:
    """Red before: a tail that used up the window left the write no time, and a failed write was not noticed."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    puts: list[bool] = []
    late: list[float] = []

    async def main() -> None:
        async with stores(scene):
            runs = carrier(scene, hub).runs
            life = lifetime.Lifetime(lifetime.Policy(100, 10, 10), runs.clock() - 87, START)

            async def put(*_args: Any) -> bool:
                if disk == "hangs":
                    await asyncio.Event().wait()
                await asyncio.sleep(0.05)
                puts.append(disk == "slow" or (disk == "fails_once" and bool(puts)))
                return puts[-1]

            async def hangs(*_args: Any, **_kwargs: Any) -> Any:
                await asyncio.Event().wait()

            async def delete(*_args: Any, **_kwargs: Any) -> bool:
                late.append(runs.clock() - life.teardown_from)
                return True

            runs.keep.put, runs._collect, runs.workvms.delete = put, hangs, delete
            run = SimpleNamespace(
                run_id="tr-1",
                operation_id=OP,
                attempt=OP,
                begun={},
                identity=SimpleNamespace(task_id=TASK),
                files=SimpleNamespace(ask=None),
                ready_ms=0,
                resources=None,
            )
            outcome = testrun.Outcome(job_id="job")
            outcome.end("passed", exit_code=0)
            vm: Any = SimpleNamespace(id="vm")
            assert (await runs.conclude(vm, run, outcome, life))["state"] == "passed"

    asyncio.run(main())
    assert puts == {"hangs": [], "slow": [True], "fails_once": [False, True], "fails": [False, False]}[disk]
    lost = any("end_not_kept" in line for line in scene[DEVICE_B].world.logs)
    assert lost == (disk in ("hangs", "fails"))
    assert late[0] < (1.0 if disk == "hangs" else 0.0)  # a disk that hangs is given up when the deletion must begin


@pytest.mark.parametrize("case", ["record", "withdrawn"])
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
        if case == "record":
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


async def away() -> bool:
    """`WorkVms.volume_pass` while the volume of the slot homes is not in place."""
    return False


async def storeless(_vm: Any, *, reason: str) -> bool:
    """`WorkVms.delete` while the store does not answer."""
    raise OSError(reason)


async def look(runs: Any) -> None:
    """One round of `workvm_untaken` with the deletions it began."""
    await runs.untaken_pass()
    await until(lambda: not runs.removing)


@pytest.mark.parametrize("case", ["command", "lifetime", "record", "stalled"])
def test_a_run_no_target_takes_up_keeps_its_vm_only_as_long_as_its_command_may_run(
    scene: dict[str, Device], monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """The hub stopped placing runs on the device, so the reconcile step asks no target to follow any. A deletion that
    fails is tried again (red before: the VM stayed until the next restart). The record of another run that a disk does
    not let go of holds none of it."""
    policy = lifetime.Policy(limit=testrun.DEFAULT_TIMEOUT + 100, finalize=60, teardown=60)
    over = testrun.DEFAULT_TIMEOUT + testrun.LOST_SECONDS
    if case == "lifetime":
        over = policy.limit - policy.teardown
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)

    async def then(first: Target, _following: Callable[[], Target], _run: Any) -> None:
        await follows(scene)
        await stop(first)
        first.follow = lambda orders: None  # type: ignore[method-assign]
        if case == "stalled":
            await leave(first, "lost record")
        disk = Stalled(monkeypatch)
        runs = carrier(scene, hub).runs
        await runs.reconcile()
        await runs.workvms.reconcile()
        ((placement, here),) = runs.placed_here.items()
        await look(runs)
        assert rows(scene[DEVICE_B], VMS) == [("running", None)]
        if case != "record":
            scene[DEVICE_B].world.now += timedelta(seconds=over - 30)
            await look(runs)
            assert rows(scene[DEVICE_B], VMS) == [("running", None)]
            scene[DEVICE_B].world.now += timedelta(seconds=30)
        else:
            begun = {key: value for key, value in here.begun.items() if key != "job_started_at"}
            runs.placed_here[placement] = dataclasses.replace(here, begun=begun)
        looks, delete = runs.workvms.volume_pass, runs.workvms.delete
        runs.workvms.volume_pass = away
        await look(runs)  # the deletion would count as done while the VM's disk stays
        assert rows(scene[DEVICE_B], VMS) == [("running", None)]
        runs.workvms.volume_pass, runs.workvms.delete = looks, storeless
        await look(runs)
        assert rows(scene[DEVICE_B], VMS) == [("running", None)]
        runs.workvms.delete = delete
        await look(runs)
        assert rows(scene[DEVICE_B], VMS) == [("deleted", "restart")]
        assert disk.removing.is_set() == (case == "stalled")
        disk.goes.set()
        if case == "record":  # found just now: a target that comes later still finds it
            await look(runs)
            assert list(runs.placed_here) == [placement]
            scene[DEVICE_B].world.now += timedelta(seconds=testrun.LOST_SECONDS)
        await look(runs)
        await until(lambda: not runs.forgetting)
        assert (runs.placed_here, await runs.keep.placed()) == ({}, [])

    carried(scene, hub, then, lifetimes={DEVICE_B: lambda: policy} if case == "lifetime" else None)


@pytest.mark.parametrize("swept", [False, True])
def test_a_vm_lima_did_not_delete_is_tried_again_in_the_next_round(scene: dict[str, Device], swept: bool) -> None:
    """Red before: a deletion that fails in Lima raises nothing, so its VM counted as gone and only the sweep of
    another pass tried again. A VM that sweep deleted meanwhile counts as gone as well."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)

    async def then(first: Target, _following: Callable[[], Target], _run: Any) -> None:
        await follows(scene)
        await stop(first)
        first.follow = lambda orders: None  # type: ignore[method-assign]
        world = scene[DEVICE_B].world
        runs = carrier(scene, hub).runs
        await runs.reconcile()
        await runs.workvms.reconcile()
        ((placement, here),) = runs.placed_here.items()
        world.now += timedelta(seconds=testrun.DEFAULT_TIMEOUT + testrun.LOST_SECONDS)
        world.fail.add("delete")
        await look(runs)
        assert rows(scene[DEVICE_B], VMS) == [("deleting", "restart")]
        assert not runs.placed_here[placement].gone
        world.fail.discard("delete")
        if swept:
            assert await runs.workvms.delete(here.vm, reason="restart")
        await look(runs)
        assert rows(scene[DEVICE_B], VMS) == [("deleted", "restart")]
        assert runs.placed_here[placement].gone

    carried(scene, hub, then)


def test_the_kept_end_of_a_run_waits_for_its_target_also_when_its_vm_goes_before(scene: dict[str, Device]) -> None:
    """Red before: a look at the untaken VMs while the target still waited for the kept results dropped the attempt with
    its VM, and the target found nothing."""
    policy = lifetime.Policy(limit=5400, finalize=60, teardown=60)
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)

    async def then(first: Target, following: Callable[[], Target], run: asyncio.Task[dict[str, Any]]) -> dict[str, Any]:
        await follows(scene)
        await stop(first)
        kept = first.runs.keep
        assert kept is not None
        ((task, placement),) = await kept.placed()
        begun = await kept.get(runkeep.PLACED, task, placement)
        assert begun is not None
        outcome = testrun.Outcome()
        outcome.end("passed", exit_code=0)
        ended = {**begun, "ended": testrun._ended(outcome, PYTEST_PASS.decode(), None)}
        assert await kept.put(runkeep.PLACED, task, placement, ended)
        scene[DEVICE_B].world.now += timedelta(seconds=policy.limit - policy.teardown - 10)  # a restart that late
        second = following()
        resume, goes = second.resume, asyncio.Event()

        async def slow() -> None:
            await goes.wait()
            await resume()

        second.resume = slow  # type: ignore[method-assign]
        await judged(second)
        await until(lambda: second.taking)
        scene[DEVICE_B].world.now += timedelta(seconds=10)
        await look(second.runs)
        assert rows(scene[DEVICE_B], VMS) == [("deleted", "restart")]
        assert not second.tasks
        goes.set()
        return await run

    result = carried(scene, hub, then, lifetimes={DEVICE_B: lambda: policy})
    assert (result["state"], result["tail"]) == ("passed", PYTEST_PASS.decode())


def untaken(runs: Any, name: str) -> None:
    """Leave the attempt `name` with a record without a time: its VM is due."""
    vm: Any = SimpleNamespace(id=name)
    runs.placed_here[name] = testrun.PlacedHere(TASK, vm, {}, runs.store.now())


@pytest.mark.parametrize("deleting", [False, True])
def test_an_attempt_the_target_takes_up_beside_its_deletion_never_comes_back(
    scene: dict[str, Device], deleting: bool
) -> None:
    """Before its deletion begins it keeps its VM and its run goes on; while the deletion runs it is taken up with the
    end `vm_lost`, and the deletion that ends then never names it again."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)

    async def main() -> None:
        async with stores(scene):
            made = carrier(scene, hub)
            runs = made.runs
            looking, goes = asyncio.Event(), asyncio.Event()
            deleted: list[str] = []
            taken: list[Any] = []

            async def waits() -> None:
                looking.set()
                await goes.wait()

            async def volume() -> bool:
                if not deleting:
                    await waits()
                return True

            async def delete(vm: Any, *, reason: str) -> bool:
                deleted.append(vm.id)
                await waits()
                return True

            async def carries(_placement: str, here: Any) -> None:
                taken.append("ended" in here.begun)

            runs.workvms.volume_pass, runs.workvms.delete = volume, delete
            made._carry_on = carries  # type: ignore[method-assign, assignment]
            untaken(runs, OP)
            passing = asyncio.create_task(runs.untaken_pass())
            await looking.wait()
            resumed = asyncio.get_running_loop().create_future()  # no kept results in this scene
            resumed.set_result(None)
            runs.placed_known.set()
            runs.placed_news.set()
            await made._take_up(resumed)
            goes.set()
            await passing
            await until(lambda: not runs.removing)
            await asyncio.gather(*made.tasks.values())
            assert (deleted, taken) == ([OP] * deleting, [deleting])
            assert (len(runs.placed_here), len(runs.forgetting)) == (0, 0)

    asyncio.run(main())


def test_a_deletion_that_takes_long_holds_no_other_untaken_vm(scene: dict[str, Device]) -> None:
    """Red before: the VMs went one after the other, so a slow deletion kept the next VM beyond its lifetime."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)

    async def main() -> None:
        async with stores(scene):
            runs = carrier(scene, hub).runs
            goes = asyncio.Event()
            deleted: list[str] = []

            async def delete(vm: Any, *, reason: str) -> bool:
                deleted.append(vm.id)
                if vm.id == OP:
                    await goes.wait()
                return True

            runs.workvms.delete = delete
            untaken(runs, OP)
            untaken(runs, OLD)
            await asyncio.wait_for(runs.untaken_pass(), 20)
            await until(lambda: runs.placed_here[OLD].gone)
            untaken(runs, SESSION)  # due only now, while the first deletion still runs
            await asyncio.wait_for(runs.untaken_pass(), 20)
            await until(lambda: runs.placed_here[SESSION].gone)
            assert (deleted, runs.placed_here[OP].gone) == ([OP, OLD, SESSION], False)
            goes.set()
            await until(lambda: not runs.removing)
            assert runs.placed_here[OP].gone

    asyncio.run(main())


@pytest.mark.parametrize("caught", [False, True])
def test_a_deletion_that_keeps_failing_beside_the_pass_raises_its_alarm_once(
    scene: dict[str, Device], caught: bool
) -> None:
    """The deletion ends after the pass that began it, so its failure counts in the rounds after it, also one that
    `WorkVms` caught itself. The alarm ends once the VM is gone: no sooner for a next try that fails in Lima, which
    notes nothing, or that is slow, and no later when the deletion that succeeds noted a failure on its way."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)

    async def main() -> None:
        async with stores(scene):
            runs = carrier(scene, hub).runs
            workvms, goes = runs.workvms, asyncio.Event()

            def alarms() -> list[str]:
                lines = [line for line in scene[DEVICE_B].world.logs if "runner.alert pass_" in line]
                return [line.split(" error=")[0] for line in lines]

            async def rounds(number: int) -> None:
                for _ in range(number):
                    await tasks._round(workvms, "untaken_pass", runs.untaken_pass())
                    await asyncio.sleep(0.01)

            async def fails(_vm: Any, *, reason: str) -> bool:
                if not caught:
                    raise OSError(reason)
                workvms._unexpected(OSError(reason))
                return False

            async def slow(_vm: Any, *, reason: str) -> bool:
                await goes.wait()
                if caught:
                    workvms._unexpected(OSError(reason))
                return True

            async def stays(_vm: Any, *, reason: str) -> bool:
                return False

            async def there(_workvm_id: str) -> bool:
                return False

            workvms.delete, workvms.gone = fails, there
            untaken(runs, OP)
            await rounds(5)
            failing = "runner.alert pass_failing area=workvm pass=untaken_pass"
            assert alarms() == [failing]
            workvms.delete = stays
            await rounds(5)
            assert alarms() == [failing]
            workvms.delete = slow
            await rounds(5)
            assert (alarms(), list(runs.removing)) == ([failing], [OP])
            goes.set()
            await until(lambda: not runs.removing)
            await rounds(3)
            assert alarms() == [failing, "runner.alert pass_recovered area=workvm pass=untaken_pass"]

    asyncio.run(main())


@pytest.mark.parametrize("fails", [False, True])
def test_a_record_that_is_slow_to_read_never_holds_the_lease_of_another_run(
    scene: dict[str, Device], fails: bool
) -> None:
    """Red before: the target took up no run until the record of every run was read; or, when the first look at a run
    failed, it was looked at again only once the slow record was read."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)

    async def then(first: Target, following: Callable[[], Target], run: asyncio.Task[dict[str, Any]]) -> dict[str, Any]:
        await follows(scene)
        await stop(first)
        placement = await leave(first, "lost record")
        second = following()
        keep, post = second.runs.keep, second.post
        get, alive, goes = keep.get, asyncio.Event(), asyncio.Event()

        reads: list[str] = []

        async def slow(kind: str, task_id: str, name: str) -> Any:
            reads.append(name)
            if name == OLD:
                await goes.wait()
            elif fails and reads.count(name) == 1:
                raise MemoryError
            return await get(kind, task_id, name)

        async def noted(path: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
            if (body["event"], body["placement_id"]) == ("alive", placement):
                alive.set()
            return await post(path, body)

        keep.get, second.post = slow, noted
        if fails:
            with pytest.raises(MemoryError):
                await asyncio.wait_for(second.runs.reconcile(), 20)
        judging = asyncio.create_task(judged(second))
        await asyncio.wait_for(alive.wait(), 20)
        await ends(scene)
        result = await run
        assert not second.runs.placed_known.is_set()
        goes.set()
        await judging
        assert reads.count(OLD) == 1  # the look that still goes on is no second time begun
        assert second.taking is not None
        await second.taking
        await until(lambda: not second.runs.forgetting and all(task.done() for task in second.tasks.values()))
        assert await keep.placed() == []
        return result

    assert carried(scene, hub, then)["state"] == "passed"


@pytest.mark.parametrize("ends_as", ["cancelled", "cancelled with its pass", "failed"])
def test_a_look_no_pass_waits_for_ends_quietly_and_leaves_the_attempts_unknown(
    scene: dict[str, Device], ends_as: str
) -> None:
    """The look at one attempt failed, the one at another still goes on: the shutdown cancels it, alone or with the
    next pass that waits for it, or it fails as well."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)

    async def main() -> None:
        async with stores(scene):
            runs = carrier(scene, hub).runs
            goes = asyncio.Event()
            unread: list[Any] = []
            asyncio.get_running_loop().set_exception_handler(lambda _loop, context: unread.append(context))

            async def listed() -> list[tuple[str, str]]:
                return [(TASK, OP), (TASK, OLD)]

            async def looks(_task_id: str, placement: str) -> None:
                if placement == OLD:
                    await goes.wait()
                raise MemoryError

            runs.keep.placed, runs._placed_goes_on = listed, looks
            with pytest.raises(MemoryError):
                await runs._placed_go_on()
            assert list(runs.looking) == [OLD]
            if ends_as == "cancelled with its pass":
                untaken(runs, OP)  # found by now, so the next pass waits for the other alone
                passing = asyncio.create_task(runs._placed_go_on())
                await asyncio.sleep(0.01)
                passing.cancel()
                await asyncio.wait({passing})
                assert passing.cancelled()
            if ends_as == "failed":
                goes.set()
            else:
                runs.looking[OLD].cancel()
            await until(lambda: not runs.looking)
            gc.collect()
            assert (unread, runs.placed_known.is_set()) == ([], False)

    asyncio.run(main())


@pytest.mark.parametrize("failing", ["_names", "_read"])
def test_a_kept_file_that_cannot_be_read_for_a_moment_loses_no_run(
    scene: dict[str, Device], monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    """Red before: a directory that could not be read had no record, and a record that could not be read was removed."""
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)
    read, failures = getattr(runkeep, failing), [OSError("busy"), OSError("busy")]

    def busy(*args: Any) -> Any:
        if failures:
            raise failures.pop()
        return read(*args)

    async def then(first: Target, following: Callable[[], Target], run: asyncio.Task[dict[str, Any]]) -> dict[str, Any]:
        await follows(scene)
        await stop(first)
        monkeypatch.setattr(runkeep, failing, busy)
        await judged(following())
        assert not failures
        await ends(scene)
        return await run

    assert carried(scene, hub, then)["state"] == "passed"
    assert not any("keep_failed" in line for line in scene[DEVICE_B].world.logs)


def test_an_attempt_that_cannot_be_looked_at_holds_no_other_and_is_looked_at_again(scene: dict[str, Device]) -> None:
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    runs_on(scene)

    async def then(first: Target, following: Callable[[], Target], run: asyncio.Task[dict[str, Any]]) -> dict[str, Any]:
        await follows(scene)
        await stop(first)
        await leave(first, "lost record")
        second = following()
        keep = second.runs.keep
        get = keep.get

        async def fails(kind: str, task_id: str, name: str) -> Any:
            if name == OLD:
                raise MemoryError
            return await get(kind, task_id, name)

        keep.get = fails
        with pytest.raises(MemoryError):
            await second.runs.reconcile()
        await ends(scene)
        result = await run
        keep.get = get
        await judged(second)
        await until(lambda: not second.runs.forgetting)
        assert second.runs.placed_known.is_set()
        assert await keep.placed() == []
        return result

    assert carried(scene, hub, then)["state"] == "passed"
