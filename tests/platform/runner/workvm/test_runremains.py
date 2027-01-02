"""An ended test run leaves nothing on its device (KONZEPT E-112 point 1, ADR-5898 step 2; `agent_runner.workvm`
`runremains`): after every way a run can end the look finds nothing, what an earlier step could not remove it removes
itself, and what still stays is its reading."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_runner import bulkio
from agent_runner.runplace.target import Target
from agent_runner.workvm import resultfiles, runkeep, runremains
from agent_runner.workvm.manager import WorkVms
from agent_runner.workvm.runremains import Held, Reading
from agent_runner.workvm.testrun import TestRuns as Runs

from . import test_placed_restart as restart
from .kit import SESSION, START, TASK, World, session
from .test_placed_run import DEVICE_B, Device, FakeHub, rows, scene
from .test_testrun import OP, PYTEST_FAIL, ctx, events, run_rows, runs_for, vm_rows, world
from .test_testrun_restart import COMMAND, PASSED, again, ends, operation, runner, started, stopped

__all__ = ["scene", "world"]  # the fixtures

NOTHING = Reading(0, 0)
PLACEMENT = "0193000a-0000-7000-8000-0000000000c1"
RUN = "tr-0123456789ab"


def left(world: World) -> list[str]:
    """Everything of a test run that is on the device: kept files, scratch, VMs, instances and the runs' rows."""
    return [
        *(path.name for path in sorted(world.tmp.glob("run-files/*"))),
        *(name for name in sorted(os.listdir(world.tmp)) if name.startswith(runremains.PREFIX)),
        *(str(row["id"]) for row in vm_rows(world) if row["state"] != "deleted"),
        *(str(row["run_id"]) for row in run_rows(world)),
        *world.instances,
    ]


async def closed(world: World, runs: Runs, state: str = "succeeded") -> Reading | None:
    """The operation is over; the look of the next round."""
    operation(world, state=state)
    return await runs.remains_pass()


async def polled(world: World, task: asyncio.Task[Any]) -> None:
    """The run's job goes: its runner asked for it."""
    asked = len(world.shell_calls)
    while not any(command == "wait" for _vm, command in world.shell_calls[asked:]):
        assert not task.done()
        await asyncio.sleep(0.01)


async def broken(*_args: Any, **_kwargs: Any) -> Any:
    raise OSError("does not answer")


# -- the ways a run ends ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("script", "state"),
    [
        ((PASSED, "exited", 0), "passed"),
        ((PYTEST_FAIL, "exited", 1), "failed"),
        ((b"x", "timed_out", None), "timed_out"),
        ((b"x", "killed", 137), "cancelled"),
    ],
)
def test_a_run_that_ended_leaves_nothing(world: World, script: tuple[bytes, str, int | None], state: str) -> None:
    world.scripts["pytest"] = script

    async def body(vms: WorkVms) -> tuple[dict[str, Any], list[str], list[Reading | None]]:
        operation(world)
        _, runs = runner(world, vms.deps.db)
        await runs.reconcile()
        result = await runs.execute(ctx(COMMAND))
        before = await runs.remains_pass()  # a restart may still ask for the result: its files are no remain
        kept = left(world)
        return result, kept, [before, await closed(world, runs)]

    result, kept, readings = world.run(body)
    assert result["state"] == state
    assert any(name.endswith(f".{OP}.result") for name in kept)
    assert readings == [NOTHING, NOTHING]
    assert left(world) == []
    assert vm_rows(world)[0]["state"] == "deleted"


def test_a_cancelled_run_leaves_nothing_and_a_run_that_goes_keeps_what_it_holds(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[dict[str, Any], list[Reading | None]]:
        operation(world)
        world.scripts["pytest"] = (PYTEST_FAIL, "running", None)
        _, runs = runner(world, vms.deps.db)
        await runs.reconcile()
        task = asyncio.ensure_future(runs.execute(ctx(COMMAND)))
        await polled(world, task)
        going = await runs.remains_pass()
        assert any(name.startswith(runremains.PREFIX) for name in left(world))
        assert [row["state"] for row in (*vm_rows(world), *run_rows(world))] == ["running", "running"]
        runs.cancel(reason="session_ended", session_id=SESSION)
        return await task, [going, await closed(world, runs, "failed")]

    result, readings = world.run(body)
    assert (result["state"], result["reason"]) == ("cancelled", "cancelled")
    assert readings == [NOTHING, NOTHING]
    assert left(world) == []


def test_a_run_that_fails_without_a_result_leaves_nothing(world: World) -> None:
    async def body(vms: WorkVms) -> Reading | None:
        operation(world)
        _, runs = runner(world, vms.deps.db)
        runs.workvms.push_export = broken  # type: ignore[method-assign]
        await runs.reconcile()
        with pytest.raises(OSError, match="does not answer"):
            await runs.execute(ctx(COMMAND))
        return await closed(world, runs, "failed")

    assert world.run(body) == NOTHING
    assert left(world) == []


def test_a_run_over_a_restart_of_the_runner_keeps_its_vm_and_leaves_nothing_after_its_end(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[dict[str, Any], list[Reading | None]]:
        await started(world, vms)
        _, runs = runner(world, vms.deps.db)
        readings = [await runs.remains_pass()]  # the runs of the runner before are not judged yet
        await runs.reconcile()
        readings.append(await runs.remains_pass())  # nobody follows it yet
        task = asyncio.ensure_future(runs.execute(again()))
        await polled(world, task)
        readings.append(await runs.remains_pass())
        assert [row["state"] for row in vm_rows(world)] == ["running"]
        ends(world)
        return await task, [*readings, await closed(world, runs)]

    result, readings = world.run(body)
    assert result["state"] == "passed"
    assert readings == [None, NOTHING, NOTHING, NOTHING]
    assert len(world.started) == 1
    assert left(world) == []


def test_a_run_a_restart_of_the_device_ended_leaves_nothing(world: World) -> None:
    async def body(vms: WorkVms) -> Reading | None:
        await started(world, vms)
        for name in world.instances:
            world.instances[name] = "Stopped"
        _, runs = runner(world, vms.deps.db)
        await runs.reconcile()
        return await closed(world, runs, "failed")

    assert world.run(body) == NOTHING
    assert left(world) == []
    assert [event["state"] for event in events(world)] == ["running", "error"]


def test_a_run_whose_operation_ended_over_the_restart_leaves_nothing(world: World) -> None:
    async def body(vms: WorkVms) -> Reading | None:
        await started(world, vms)
        operation(world, state="failed")
        _, runs = runner(world, vms.deps.db)
        await runs.reconcile()
        return await runs.remains_pass()

    assert world.run(body) == NOTHING
    assert left(world) == []


def test_a_run_whose_end_the_runner_missed_gets_one_and_leaves_nothing(world: World) -> None:
    """The run failed between the deletion of its VM and its end: before, its row stayed `running` until a restart."""
    cancelled: list[str] = []

    async def cancel(placement: str) -> None:
        cancelled.append(placement)

    async def body(vms: WorkVms) -> Reading | None:
        operation(world)
        world.scripts["pytest"] = (PASSED, "exited", 0)
        _, runs = runner(world, vms.deps.db)
        runs._hand_over = broken  # type: ignore[method-assign]
        runs.cancel_placement = cancel
        await runs.reconcile()
        with pytest.raises(OSError, match="does not answer"):
            await runs.execute(ctx(COMMAND))
        assert await runs.remains_pass() == NOTHING
        assert [row["state"] for row in run_rows(world)] == ["running"]  # its operation may still go again
        with psycopg.connect(world.dsn, autocommit=True) as conn:
            conn.execute("UPDATE runner.test_run SET placement_id = %s", (PLACEMENT,))
        return await closed(world, runs, "failed")

    assert world.run(body) == NOTHING
    assert left(world) == []
    last = events(world)[-1]
    assert (last["state"], last["reason"]) == ("error", "vm_lost")
    assert cancelled == [PLACEMENT]


def test_a_run_that_ends_while_the_rows_are_read_is_not_ended_a_second_time(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        await started(world, vms)
        operation(world, state="failed")
        _, runs = runner(world, vms.deps.db)
        found = [await runs._running(), []]

        async def running() -> list[Any]:
            return found.pop(0)

        runs._running = running  # type: ignore[method-assign]
        await runs.end_rows()

    world.run(body)
    assert [event["state"] for event in events(world)] == ["running"]


@pytest.mark.parametrize("over_restart", [False, True])
def test_a_placed_run_leaves_nothing_on_the_device_it_ran_on(scene: dict[str, Device], over_restart: bool) -> None:
    hub = FakeHub(choose=lambda refused: DEVICE_B)
    restart.runs_on(scene)

    async def then(
        first: Target, following: Callable[[], Target], run: asyncio.Task[dict[str, Any]]
    ) -> tuple[dict[str, Any], list[Reading | None]]:
        await restart.follows(scene)
        target = first
        if over_restart:
            await restart.stop(first)
            target = following()
            assert await target.runs.remains_pass() is None
            await restart.judged(target)
            await restart.until(lambda: target.tasks)
        going = await target.runs.remains_pass()
        assert rows(scene[DEVICE_B], restart.VMS) == [("running", None)]
        await restart.ends(scene)
        result = await run
        await restart.until(lambda: all(task.done() for task in target.tasks.values()))
        return result, [going, await target.runs.remains_pass()]

    result, readings = restart.carried(scene, hub, then)
    assert result["state"] == "passed"
    assert readings == [NOTHING, NOTHING]
    assert left(scene[DEVICE_B].world) == []


# -- what an earlier step could not remove ---------------------------------------------------------------------------


def test_a_vm_whose_deletion_failed_before_it_was_marked_is_deleted_by_the_next_look(world: World) -> None:
    """Before, its row stayed `running` with the VM, its disk and its slot until the next restart."""

    async def body(vms: WorkVms) -> list[Reading | None]:
        operation(world)
        world.scripts["pytest"] = (PASSED, "exited", 0)
        _, runs = runner(world, vms.deps.db)
        delete = runs.workvms.delete
        runs.workvms.deps.instance_bytes = lambda _slot, names: dict.fromkeys(names, 4096)
        runs.workvms.delete = broken  # type: ignore[method-assign]
        await runs.reconcile()
        with pytest.raises(OSError, match="does not answer"):
            await runs.execute(ctx(COMMAND))
        readings = [await closed(world, runs, "failed")]
        assert [row["state"] for row in vm_rows(world)] == ["running"]
        runs.workvms.delete = delete  # type: ignore[method-assign]
        return [*readings, await runs.remains_pass()]

    assert world.run(body) == [Reading(1, 4096), NOTHING]
    assert left(world) == []
    (vm,) = vm_rows(world)
    assert any(line == f"runner.alert run_remains kind=vm workvm_id={vm['id']} bytes=4096" for line in world.logs)


def test_a_vm_lima_did_not_delete_counts_until_the_sweep_deleted_it(world: World) -> None:
    async def body(vms: WorkVms) -> list[Reading | None]:
        operation(world)
        world.scripts["pytest"] = (PASSED, "exited", 0)
        world.fail.add("delete")
        _, runs = runner(world, vms.deps.db)
        await runs.reconcile()
        await runs.execute(ctx(COMMAND))
        readings = [await closed(world, runs)]
        assert [row["state"] for row in vm_rows(world)] == ["deleting"]
        world.fail.discard("delete")
        await runs.workvms.sweep()
        return [*readings, await runs.remains_pass()]

    assert world.run(body) == [Reading(1, 0), NOTHING]  # its bytes are not known here: they add nothing
    assert left(world) == []


def test_a_vm_of_a_start_in_flight_is_left_alone_and_an_older_one_goes(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[Reading | None, list[str], dict[str, str]]:
        operation(world)
        _, runs = runner(world, vms.deps.db)
        await runs.reconcile()
        older = await runs.workvms.obtain(session(), scope="run", cpus=1)  # nobody's
        world.now += timedelta(seconds=1)
        obtain, there, goes = runs.workvms.obtain, asyncio.Event(), asyncio.Event()

        async def slow(*args: Any, **kwargs: Any) -> Any:
            vm = await obtain(*args, **kwargs)
            there.set()
            await goes.wait()
            return vm

        runs.workvms.obtain = slow  # type: ignore[method-assign]
        start = asyncio.ensure_future(runs.held.obtain(RUN, runs.workvms, world.now, session(), cpus=1))
        await there.wait()
        reading = await runs.remains_pass()
        states = {str(row["id"]): str(row["state"]) for row in vm_rows(world)}
        goes.set()
        vm = await start
        assert runs.held.vms == {RUN: vm.id}
        assert runs.held.starts == {}
        return reading, [older.id, vm.id], states

    reading, (older, newer), states = world.run(body)
    assert reading == NOTHING
    assert states == {older: "deleted", newer: "running"}


def test_a_run_gives_its_vm_back_at_its_end_but_not_when_the_runner_stops() -> None:
    held = Held(vms={RUN: "wvm-1"})
    assert not held.placed(PLACEMENT)
    held.release(RUN, asyncio.CancelledError())
    assert held.vms == {RUN: "wvm-1"}
    held.release(RUN, OSError())
    held.release(RUN)
    assert held.vms == {}


def test_a_scratch_directory_nobody_uses_goes(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its removal ignores an error, so before one that could not be removed stayed until the daemon started again."""
    scratch = world.tmp / f"{runremains.PREFIX}0123-abcd"
    scratch.mkdir()
    (scratch / "export.tar").write_bytes(b"x" * 8192)
    other = world.tmp / "of-another-area"
    other.mkdir()

    async def body(vms: WorkVms) -> list[Reading | None]:
        _, runs = runner(world, vms.deps.db)
        await runs.reconcile()
        with monkeypatch.context() as patched:
            patched.setattr(bulkio, "remove_scratch", lambda _path: None)
            stays = await runs.remains_pass()
        return [stays, await runs.remains_pass()]

    stays, gone = world.run(body)
    assert stays is not None
    assert stays.count == 1
    assert stays.bytes >= 8192
    assert gone == NOTHING
    assert not scratch.exists()
    assert other.exists()


def sealed_result(world: World, keep_until: Any) -> None:
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO runner.placed_result (placement_id, operation_id, session_id, source, sealed, sig, outcome,"
            " kept_at, keep_until) VALUES (%s, %s, %s, %s, %s, %s, 'passed', %s, %s)",
            (PLACEMENT, OP, SESSION, SESSION, b"s" * 64, "a" * 86, START, keep_until),
        )


def results(world: World) -> int:
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        row = conn.execute("SELECT count(*) FROM runner.placed_result").fetchone()
    assert row is not None
    return int(row[0])


PARTS = f"{PLACEMENT}.{TASK}.parts"


@pytest.mark.parametrize("case", ["over", "no time yet", "still offered", "its task drops it"])
def test_the_sealed_result_of_an_attempt_goes_with_its_files_once_its_time_is_over(world: World, case: str) -> None:
    """Before, only the first look at the hub's orders after a start found one its own task could not drop."""
    until = {"no time yet": None, "still offered": START + timedelta(seconds=1)}.get(case, START)
    sealed_result(world, until)

    async def body(vms: WorkVms) -> Reading | None:
        _, runs = runner(world, vms.deps.db)
        assert runs.keep is not None
        await runs.reconcile()
        await runs.keep.put(runkeep.PLACED, TASK, PLACEMENT, {"run_id": RUN})
        (runs.keep.directory / PARTS).write_bytes(b"p" * 100)
        if case == "its task drops it":
            runs.held.placed = PLACEMENT.__eq__
        return await runs.remains_pass()

    assert world.run(body) == NOTHING  # also what stays: it is on its way to the device of its session
    stays = case != "over"
    assert results(world) == int(stays)
    assert len(left(world)) == (2 if stays else 0)


def test_a_result_whose_record_cannot_be_removed_stays_and_counts(world: World) -> None:
    """Without the result its record would look like a run to go on with."""
    sealed_result(world, START)

    async def body(vms: WorkVms) -> list[Reading | None]:
        _, runs = runner(world, vms.deps.db)
        assert runs.keep is not None
        await runs.reconcile()
        retire = runs.keep.retire

        async def fails(placement_id: str) -> bool:
            return False

        runs.keep.retire = fails  # type: ignore[method-assign]
        readings = [await runs.remains_pass()]
        runs.keep.retire = retire  # type: ignore[method-assign]
        return [*readings, await runs.remains_pass()]

    assert world.run(body) == [Reading(1, 64), NOTHING]
    assert results(world) == 0


def test_a_runner_that_keeps_no_files_still_drops_a_result_whose_time_is_over(world: World) -> None:
    sealed_result(world, START)

    async def body(vms: WorkVms) -> Reading | None:
        runs = runs_for(vms)
        await runs.reconcile()
        return await runs.remains_pass()

    assert world.run(body) == NOTHING
    assert results(world) == 0


def test_an_archive_stays_until_its_time_and_a_file_of_no_test_run_is_not_touched(world: World) -> None:
    """ADR-2488: a later run of the task may ask for the archive on this device, so before its time it is no remain."""
    archive, check = f"{TASK}.{RUN}.tar", f"{TASK}.ck-0123456789ab.check"
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO runner.test_run_files (run_id, task_id, bytes, kept_at, kept_until)"
            " VALUES (%s, %s, 3, %s, %s)",
            (RUN, TASK, START, START + timedelta(hours=24)),
        )

    async def body(vms: WorkVms) -> list[list[str]]:
        _, runs = runner(world, vms.deps.db)
        assert runs.keep is not None
        directory = runs.keep.directory
        runs.files = resultfiles.Kept(
            directory=directory, db=vms.deps.db, now=vms.deps.now, log=vms.deps.log, policy=lambda: None
        )
        await runs.reconcile()
        directory.mkdir()
        for name in (archive, check):
            (directory / name).write_bytes(b"abc")
        found = []
        for passed in (timedelta(hours=23), timedelta(hours=1)):
            world.now += passed
            assert await runs.remains_pass() == NOTHING
            found.append(left(world))
        return found

    assert world.run(body) == [sorted([archive, check]), [check]]


def test_a_file_that_cannot_be_removed_counts_with_its_bytes(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(vms: WorkVms) -> list[Reading | None]:
        _, runs = runner(world, vms.deps.db)
        assert runs.keep is not None
        await runs.reconcile()
        runs.keep.directory.mkdir()
        (runs.keep.directory / PARTS).write_bytes(b"p" * 100)

        def refused(_path: Path) -> None:
            raise PermissionError(13, "Permission denied")

        with monkeypatch.context() as patched:
            patched.setattr(runremains, "_unlink", refused)
            stays = await runs.remains_pass()
        return [stays, await runs.remains_pass()]

    assert world.run(body) == [Reading(1, 100), NOTHING]
    failed = f"runner.workvm step_failed step=remains_pass kind=file name={PARTS}"
    assert any(line.startswith(failed) for line in world.logs)


def test_a_file_that_went_since_it_was_listed_is_no_remain(tmp_path: Path) -> None:
    assert runremains._sizes([tmp_path / "gone"]) == {}


# -- a reading that is not known ---------------------------------------------------------------------------------------


def test_without_the_volume_nothing_is_looked_at_and_the_reading_is_not_known(world: World) -> None:
    """Without the slot homes a deletion would count as done while the VM's disk stays, and 0 would be a lie."""

    async def body(vms: WorkVms) -> list[Reading | None]:
        _, runs = runner(world, vms.deps.db)
        await runs.reconcile()
        await runs.workvms.obtain(session(), scope="run", cpus=1)
        world.volume = False
        readings = [await runs.remains_pass()]
        world.cached_volume = True  # an earlier look said that it is there: the fresh one before the deletion counts
        readings.append(await runs.remains_pass())
        assert [row["state"] for row in vm_rows(world)] == ["running"]
        world.volume, world.cached_volume = True, None
        return [*readings, await runs.remains_pass()]

    assert world.run(body) == [None, Reading(1, 0), NOTHING]
    assert left(world) == []


def test_a_look_that_fails_leaves_no_earlier_reading(world: World) -> None:
    async def body(vms: WorkVms) -> Reading | None:
        _, runs = runner(world, vms.deps.db)
        await runs.reconcile()
        assert await runs.remains_pass() == NOTHING
        assert runs.held.reading == NOTHING
        runs.end_rows = broken  # type: ignore[method-assign]
        with pytest.raises(OSError, match="does not answer"):
            await runs.remains_pass()
        return runs.held.reading

    assert world.run(body) is None


def test_a_stopped_runner_s_run_is_the_next_one_s_to_judge(world: World) -> None:
    """A runner that stops leaves the VM and the files; its own last look removes nothing of them."""

    async def body(vms: WorkVms) -> list[str]:
        operation(world)
        world.scripts["pytest"] = (PYTEST_FAIL, "running", None)
        _, runs = runner(world, vms.deps.db)
        await stopped(runs, lambda: any(command == "wait" for _vm, command in world.shell_calls))
        before = left(world)
        assert await runs.remains_pass() == NOTHING
        assert left(world) == before
        return [str(row["state"]) for row in vm_rows(world)]

    assert world.run(body) == ["running"]
