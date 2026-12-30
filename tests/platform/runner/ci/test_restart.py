"""A restart of the runner ends no CI check (ADR-1929, amendment of 2026-12-30): the next runner follows a running one
in its VM, starts one of which nothing ran, keeps the result of one that ended, and follows one on another device at the
hub; only what did not outlive the restart ends `runner_restarted`, which the hub's schedule runs again. Real
PostgreSQL, fake Lima and job helper; a runner is an area and work VMs of its own over the same store, disk and VMs."""

from __future__ import annotations

import asyncio
import dataclasses
import time
from collections.abc import Awaitable, Callable, Mapping
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_runner.admission import CI
from agent_runner.ci import keep, placed
from agent_runner.ci.area import Area, Check, Spec, owner_of
from agent_runner.ci.link import LinkRefused
from agent_runner.workvm import checkkeep, lifetime, records, runkeep
from agent_runner.workvm.jobs import ShellResult
from agent_runner.workvm.manager import WorkVms
from agent_runner.workvm.testrun import ANSWER_MARGIN

from ..workvm.kit import World
from .kit import PR_TASK
from .test_area import ARCHIVE, PASSING, TAIL, _ended, request, spool, world
from .test_placed_area import (
    PLACED,
    REQUESTED,
    RESULT,
    RUNNING,
    SEALED,
    URL,
    WAITING,
    WITHDRAWN,
    Hub,
    Placer,
    _keys,
    _opened,
    _states,
    _until_settled,
    head_archive,
    order,
)

__all__ = ["spool", "world"]  # the fixtures

LOST = ("error", "runner_restarted")


async def _no_audit(item: Mapping[str, Any]) -> None:
    del item


def _runner(world: World, db: Any, spool: Path | None, **settings: Any) -> Area:
    """A runner process: its own memory over the same store, disk and VMs."""
    folder = runkeep.Folder(directory=world.tmp / "run-files", log=world.logs.append)
    return Area(
        WorkVms(world.deps(db)),
        _no_audit,
        world.logs.append,
        spool=spool,
        **{"poll_s": 0.0, "keep": folder, **settings},
    )


async def _until(holds: Callable[[], object]) -> None:
    async with asyncio.timeout(20):
        while not holds():
            await asyncio.sleep(0.005)


async def _next(world: World, old: Area, **settings: Any) -> Area:
    """The runner stops, as at a release, and the next one starts: the VMs left over are judged, the checks taken up."""
    await old.close()
    new = _runner(world, old.db, old.spool, **settings)
    await checkkeep.spare(new.workvms, new.keep)
    await new.workvms.reconcile()
    new.workvms.taken_up.set()
    await new.take_up()
    return new


async def _running(world: World, area: Area) -> str:
    """A check whose job runs and has answered."""
    world.scripts[PASSING] = (b"collected 3 items\n", "running", None)
    check_id = str((await area.handle("check", request()))["check_id"])
    await _until(lambda: any(command == "wait" for _vm, command in world.shell_calls))
    return check_id


def _ends(world: World) -> None:
    (job,) = world.helper.jobs.values()
    job.output, job.state, job.exit_code = TAIL, "exited", 0


async def _result(area: Area, check_id: str) -> dict[str, Any]:
    return dict(await area.handle("result", {"check_id": check_id}))


async def _records(area: Area) -> list[tuple[str, str]]:
    assert area.keep is not None
    return await area.keep.checks()


async def _changed(area: Area, check_id: str, /, **changes: Any) -> None:
    """Change the kept record of a check, through another folder: the runner before knows nothing of it."""
    assert area.keep is not None
    folder = runkeep.Folder(directory=area.keep.directory, log=area.log)
    record = await folder.get(runkeep.CHECK, PR_TASK, check_id)
    assert record is not None
    assert await folder.put(runkeep.CHECK, PR_TASK, check_id, {**record, **changes})


def _bounded(world: World) -> None:
    """The hub names a lifetime of the CI VMs (ADR-1849)."""
    real = world.deps

    def deps(db: Any) -> Any:
        found = real(db)
        found.run_lifetime = lambda: lifetime.Policy(5400, 60, 60)
        return found

    world.deps = deps  # type: ignore[method-assign]


@pytest.mark.parametrize("bound", [False, True])
def test_a_running_check_goes_on_in_its_vm(world: World, spool: Path, bound: bool) -> None:
    """The heavy checks of 2026-12-30: 40 minutes of `agent/coverage` went with a restart. The job goes on without a
    runner, the next one answers for the same `check_id`, joins its key and takes the result; the command ran once."""
    if bound:
        _bounded(world)

    async def body(vms: WorkVms) -> tuple[dict[str, Any], dict[str, Any], str | None]:
        old = _runner(world, vms.deps.db, spool)
        check_id = await _running(world, old)
        before = await _result(old, check_id)
        life = old.checks[check_id].begun
        assert life is not None
        new = await _next(world, old)
        assert old.checks[check_id].state == "running"  # left, not ended
        assert (await _result(new, check_id))["state"] == "running"
        assert (await new.handle("check", request()))["check_id"] == check_id
        assert (await new.handle("joined", {"key": request()["key"]}))["check_id"] == check_id
        taken = new.checks[check_id].begun
        assert taken is not None
        assert taken.until() == life.until()
        if bound:
            assert taken.life is not None
            assert life.life is not None
            assert taken.life.allocated_at == life.life.allocated_at
        await _until(lambda: new.workvms.ci_checks)
        assert new.workvms.ci_checks[str(before["workvm_id"])]["check_id"] == check_id
        _ends(world)
        after = await _ended(new, check_id)
        await new.close()
        return before, after, await records.delete_reason(vms.deps.db, str(after["workvm_id"]))

    before, after, deleted = world.run(body)
    assert (after["state"], after["reason"], after["exit_code"]) == ("passed", None, 0)
    assert after["summary"] == {"passed": 3, "failed": 0, "skipped": None, "errors": None}
    assert (after["workvm_id"], after["job_id"]) == (before["workvm_id"], before["job_id"])
    assert after["ready_ms"] == before["ready_ms"]
    assert deleted == "ci_ended"
    assert len(world.started) == 1
    assert any(line.startswith("runner.ci check_left") for line in world.logs)


def test_a_check_outlives_one_restart_after_the_other(world: World, spool: Path) -> None:
    async def body(vms: WorkVms) -> dict[str, Any]:
        area = _runner(world, vms.deps.db, spool)
        check_id = await _running(world, area)
        for _ in range(3):
            area = await _next(world, area)
        _ends(world)
        return await _ended(area, check_id)

    assert world.run(body)["state"] == "passed"
    assert len(world.started) == 1


def test_the_time_limit_counts_from_the_start_of_the_job(world: World, spool: Path) -> None:
    async def body(vms: WorkVms) -> dict[str, Any]:
        old = _runner(world, vms.deps.db, spool)
        check_id = await _running(world, old)
        world.now += timedelta(seconds=600)  # the limit of the check
        return await _ended(await _next(world, old), check_id)

    answer = world.run(body)
    assert (answer["state"], answer["reason"]) == ("timed_out", None)


@pytest.mark.parametrize("bound", [False, True])
@pytest.mark.parametrize("vm", ["ended", "silent", "stopped"])
def test_a_check_whose_time_ran_out_without_a_runner_is_asked_once(
    world: World, spool: Path, vm: str, bound: bool
) -> None:
    """The outage took longer than the check had left. A job that ended in time keeps its result; a VM that does not
    answer was lost with the restart, which the hub's schedule repeats, and is no `timed_out`, which nothing does. The
    checks are taken up before the work VM reconciliation, whose row still says `running` then."""
    if bound:
        _bounded(world)

    async def body(vms: WorkVms) -> dict[str, Any]:
        old = _runner(world, vms.deps.db, spool)
        check_id = await _running(world, old)
        await old.close()
        world.now += timedelta(hours=3)
        if vm == "ended":
            _ends(world)
        else:
            world.helper_fail["wait"] = ShellResult(255, b"", False)
            if vm == "stopped":
                for name in world.instances:
                    world.instances[name] = "Stopped"
        new = _runner(world, vms.deps.db, spool)
        await new.take_up()
        return await _ended(new, check_id)

    answer = world.run(body)
    assert (answer["state"], answer["reason"]) == (("passed", None) if vm == "ended" else LOST)
    assert len(world.started) == 1


def test_a_taken_up_check_whose_vm_hangs_past_its_lifetime_was_lost_with_the_restart(
    world: World, spool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The host's bound cuts a poll that never comes back."""
    _bounded(world)
    clock = [1000.0]

    async def tick(seconds: float) -> None:
        clock[0] += seconds
        await asyncio.sleep(0)

    async def hang(*_args: Any, **_kwargs: Any) -> None:
        await asyncio.Event().wait()

    async def body(vms: WorkVms) -> dict[str, Any]:
        old = _runner(world, vms.deps.db, spool)
        check_id = await _running(world, old)
        await old.close()
        world.now += timedelta(hours=3)
        monkeypatch.setattr(Area, "_follow", hang)
        new = _runner(world, vms.deps.db, spool, clock=lambda: clock[0], tick=tick)
        await new.take_up()
        return await _ended(new, check_id)

    answer = world.run(body)
    assert (answer["state"], answer["reason"]) == LOST
    assert clock[0] >= 1000.0 + ANSWER_MARGIN  # it had the time of one answer
    assert any(line.startswith("runner.ci lifetime_reached") for line in world.logs)


@pytest.mark.parametrize("waits_for", ["vm", "head"])
def test_a_check_of_which_nothing_ran_starts_in_the_next_runner(world: World, spool: Path, waits_for: str) -> None:
    """It waits for its VM, or the head is being unpacked: the same `check_id` runs once, in a VM of the next runner."""

    async def body(vms: WorkVms) -> tuple[dict[str, Any], list[Any]]:
        world.scripts[PASSING] = (TAIL, "exited", 0)
        old = _runner(world, vms.deps.db, spool)
        reached = asyncio.Event()

        async def hang(*_args: Any, **_kwargs: Any) -> Any:
            reached.set()
            await asyncio.Event().wait()

        if waits_for == "vm":
            old.workvms.obtain = hang  # type: ignore[method-assign]
        else:
            old._filled = hang  # type: ignore[method-assign]
        check_id = str((await old.handle("check", request()))["check_id"])
        await reached.wait()
        new = await _next(world, old)
        return await _ended(new, check_id), [vm.id for vm in await records.live(vms.deps.db)]

    answer, left = world.run(body)
    assert answer["state"] == "passed"
    assert len(world.started) == 1
    assert left == []  # the VM of the runner before went too


@pytest.mark.parametrize("last", ["vms", "state"])
def test_a_check_of_which_nothing_ran_waits_for_the_first_look_of_the_next_runner(
    world: World, spool: Path, last: str
) -> None:
    """The areas and the work VM reconciliation start side by side: a VM made before the VMs left over are judged would
    go as one of them, and one made before the first device state would have no lifetime (ADR-1849)."""
    env = SimpleNamespace(desired=None)

    async def body(vms: WorkVms) -> tuple[list[int], dict[str, Any], int]:
        world.scripts[PASSING] = (TAIL, "exited", 0)
        old = _runner(world, vms.deps.db, spool)

        async def hang(*_args: Any, **_kwargs: Any) -> Any:
            await asyncio.Event().wait()

        old.workvms.obtain = hang  # type: ignore[method-assign]
        check_id = str((await old.handle("check", request()))["check_id"])
        await old.close()
        new = _runner(world, vms.deps.db, spool, env=env)
        obtain = new.workvms.obtain
        asked: list[Any] = []

        async def obtained(*args: Any, **kwargs: Any) -> Any:
            asked.append(env.desired)
            return await obtain(*args, **kwargs)

        new.workvms.obtain = obtained  # type: ignore[method-assign]
        await new.take_up()

        async def judged() -> None:
            await new.workvms.reconcile(await new.workvms.left_over())
            new.workvms.taken_up.set()

        async def heard() -> None:
            env.desired = {}

        seen = []
        for step in (heard, judged) if last == "vms" else (judged, heard):
            await asyncio.sleep(0.05)
            seen.append(len(asked))
            await step()
        return seen, await _ended(new, check_id), len(asked)

    seen, answer, asked = world.run(body)
    assert seen == [0, 0]
    assert (answer["state"], asked) == ("passed", 1)
    assert len(world.started) == 1


@pytest.mark.parametrize("how", ["cancel", "stop"])
def test_a_check_that_waits_for_the_first_look_can_be_cancelled_and_left_again(
    world: World, spool: Path, how: str
) -> None:
    async def body(vms: WorkVms) -> dict[str, Any]:
        old = _runner(world, vms.deps.db, spool)
        check_id = await _running(world, old)
        world.scripts[PASSING] = (TAIL, "exited", 0)
        await old.close()
        await _changed(old, check_id, begun=None, workvm_id=None)
        new = _runner(world, vms.deps.db, spool)
        await new.take_up()
        await asyncio.sleep(0.02)
        if how == "cancel":
            await new.handle("cancel", {"check_id": check_id, "reason": "closed"})
            return await _ended(new, check_id)
        return await _ended(await _next(world, new), check_id)

    answer = world.run(body)
    if how == "cancel":
        assert (answer["state"], answer["reason"]) == ("cancelled", "closed")
    assert len(world.started) == (1 if how == "cancel" else 2)


@pytest.mark.parametrize("gone", ["vm", "job", "head", "claim"])
def test_a_check_that_did_not_outlive_the_restart_ends_runner_restarted(world: World, spool: Path, gone: str) -> None:
    """The device rebooted, the VM lost the job, or a check of which nothing ran cannot start any more: the hub's
    schedule runs a light check that ended `runner_restarted` again without counting the run."""

    async def body(vms: WorkVms) -> dict[str, Any]:
        old = _runner(world, vms.deps.db, spool)
        check_id = await _running(world, old)
        if gone == "vm":
            for name in world.instances:
                world.instances[name] = "Stopped"
        elif gone == "job":
            world.helper.jobs.clear()
        else:
            await old.close()
            # nothing of it ran yet, and its archive is gone or its placement at the hub was never known
            await _changed(old, check_id, begun=None, workvm_id=None, handed=gone == "claim")
            if gone == "head":
                (spool / ARCHIVE).unlink()
        return await _ended(await _next(world, old), check_id)

    answer = world.run(body)
    assert (answer["state"], answer["reason"]) == LOST
    assert len(world.started) == 1


def test_the_result_of_a_check_that_ended_survives_until_nobody_asks_any_more(world: World, spool: Path) -> None:
    clock = [1000.0]

    async def body(vms: WorkVms) -> tuple[dict[str, Any], dict[str, Any]]:
        world.scripts[PASSING] = (TAIL, "exited", 0)
        old = _runner(world, vms.deps.db, spool)
        check_id = str((await old.handle("check", request()))["check_id"])
        before = await _ended(old, check_id)
        finished = old.checks[check_id].finished
        new = await _next(world, old, clock=lambda: clock[0])
        after = await _result(new, check_id)
        assert new.checks[check_id].finished == finished
        assert await _records(new) == [(PR_TASK, check_id)]
        clock[0] += new.keep_s
        await new.handle("check", request("lint"))
        with pytest.raises(LinkRefused, match="not_found"):
            await _result(new, check_id)
        assert (PR_TASK, check_id) not in await _records(new)
        await new.close()
        return before, after

    before, after = world.run(body)
    assert after == before
    assert after["state"] == "passed"


@pytest.mark.parametrize("ran", [True, False])
def test_a_cancel_the_runner_before_took_is_carried_out(world: World, spool: Path, ran: bool) -> None:
    async def body(vms: WorkVms) -> dict[str, Any]:
        old = _runner(world, vms.deps.db, spool)
        check_id = await _running(world, old)
        await old.close()
        await _changed(old, check_id, cancel="superseded", **({} if ran else {"begun": None, "workvm_id": None}))
        return await _ended(await _next(world, old), check_id)

    answer = world.run(body)
    assert (answer["state"], answer["reason"]) == ("cancelled", "superseded")
    assert [job.state for job in world.helper.jobs.values()] == ["killed" if ran else "running"]
    assert len(world.started) == 1


def test_a_cancel_is_kept_and_ends_the_check_in_the_runner_that_took_it(world: World, spool: Path) -> None:
    """The controller's cancel while the runner stops: nothing is left to the next runner but the end."""

    async def body(vms: WorkVms) -> tuple[dict[str, Any], dict[str, Any] | None]:
        old = _runner(world, vms.deps.db, spool)
        check_id = await _running(world, old)
        await old.handle("cancel", {"check_id": check_id, "reason": "closed"})
        new = await _next(world, old)
        assert new.keep is not None
        return await _result(new, check_id), await new.keep.get(runkeep.CHECK, PR_TASK, check_id)

    answer, record = world.run(body)
    assert (answer["state"], answer["reason"]) == ("cancelled", "closed")
    assert record is not None
    assert (record["cancel"], record["ended"]["state"]) == ("closed", "cancelled")


@pytest.mark.parametrize(
    "changes",
    [
        {"spec": None},
        {"check_id": "another"},
        {"owner": {"task_id": "x"}},
        {"ended": {"state": "running"}},
        {"begun": {}},
        None,
    ],
)
def test_a_record_that_cannot_be_read_is_forgotten(
    world: World, spool: Path, monkeypatch: pytest.MonkeyPatch, changes: dict[str, Any] | None
) -> None:
    """Its check is `not_found`, which the controller names `runner_restarted`; its VM goes with the reconciliation."""
    monkeypatch.setattr(runkeep, "AGAIN_SECONDS", ())

    async def body(vms: WorkVms) -> list[Any]:
        old = _runner(world, vms.deps.db, spool)
        check_id = await _running(world, old)
        await old.close()
        assert old.keep is not None
        if changes is None:
            old.keep.path(PR_TASK, check_id, runkeep.CHECK).write_bytes(b"no sealed file")
        else:
            await _changed(old, check_id, **changes)
        new = await _next(world, old)
        with pytest.raises(LinkRefused, match="not_found"):
            await _result(new, check_id)
        return await _records(new)

    assert world.run(body) == []
    assert any(line.startswith("runner.ci check_unreadable") for line in world.logs)


def test_a_check_whose_record_cannot_be_written_ends_with_its_runner(
    world: World, spool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keeping is help, never a condition: the check runs, and a runner that stops deletes its VM as before."""

    async def body(vms: WorkVms) -> tuple[str, str | None, list[Any]]:
        old = _runner(world, vms.deps.db, spool)
        assert old.keep is not None

        async def put(*_args: Any) -> bool:
            return False

        monkeypatch.setattr(old.keep, "put", put)
        check_id = await _running(world, old)
        found = old.checks[check_id]
        assert not found.kept
        await old.close()
        return found.state, await records.delete_reason(old.db, str(found.workvm_id)), await _records(old)

    state, deleted, left = world.run(body)
    assert state == "error"
    assert deleted == "ci_ended"
    assert left == []


# -- a VM nobody takes up ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("bound", [False, True])
def test_a_spared_vm_nobody_takes_up_goes_at_the_end_of_its_time(world: World, spool: Path, bound: bool) -> None:
    """The CI area was switched off, or the hub was not heard: the VM stays for the area, never beyond its deadline, and
    not while the volume of its disk is away."""
    if bound:
        _bounded(world)

    async def body(vms: WorkVms) -> list[int]:
        old = _runner(world, vms.deps.db, spool)
        await _running(world, old)
        await old.close()
        new = _runner(world, vms.deps.db, spool).workvms
        await checkkeep.spare(new, None)
        assert new.kept_runs == set()
        await checkkeep.spare(new, old.keep)
        await new.reconcile()
        seen = []
        for seconds, volume in ((0, True), (5400 if bound else 1500, False), (0, True), (0, True)):
            world.now += timedelta(seconds=seconds)
            world.volume, world.remounts = volume, False
            await checkkeep.untaken_pass(new)
            seen.append(len(await records.live(vms.deps.db)))
        assert (new.kept_checks, new.kept_runs) == ({}, set())
        return seen

    assert world.run(body) == [1, 1, 0, 0]


def test_a_spared_vm_that_is_gone_already_is_looked_at_no_more(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        vms.kept_checks["wvm-00000001"] = world.now
        await checkkeep.untaken_pass(vms)
        assert vms.kept_checks == {}

    world.run(body)


def test_a_spared_vm_whose_deletion_failed_is_deleted_again(world: World, spool: Path) -> None:
    async def body(vms: WorkVms) -> None:
        old = _runner(world, vms.deps.db, spool)
        await _running(world, old)
        await old.close()
        new = _runner(world, vms.deps.db, spool).workvms
        (vm,) = await records.live(vms.deps.db)
        new.kept_checks[vm.id] = world.now

        async def failing(*_args: Any, **_kwargs: Any) -> bool:
            return False

        new.delete = failing  # type: ignore[method-assign]
        await checkkeep.untaken_pass(new)
        assert list(new.kept_checks) == [vm.id]

    world.run(body)


def test_only_a_check_whose_job_began_and_did_not_end_spares_a_vm() -> None:
    begun = {"workvm_id": "wvm-1", "until": "2026-12-30T12:00:00+00:00"}
    whole = {"check_id": "ck-1", "owner": {"task_id": "t"}, "workvm_id": "wvm-1", "begun": begun, "ended": None}
    assert checkkeep._spared(whole, "t", "ck-1") is not None
    for record in (
        None,
        {**whole, "workvm_id": "wvm-2"},  # another VM for the check than for its job: no area takes it up
        {**whole, "workvm_id": None},
        {**whole, "begun": None},
        {**whole, "ended": {"state": "passed"}},
        {**whole, "begun": {"workvm_id": "wvm-1"}},
        {**whole, "begun": {**begun, "until": "soon"}},
        {**whole, "begun": {**begun, "until": "2026-12-30T12:00:00"}},  # without a time zone
        {**whole, "check_id": "ck-2"},
        {**whole, "owner": {"task_id": "another"}},
        {**whole, "owner": None},
    ):
        assert checkkeep._spared(record, "t", "ck-1") is None


# -- the findings of Review 2 of #4528 -------------------------------------------------------------------------------


@pytest.mark.parametrize("field", ["at", "life", "workvm_id"])
def test_a_record_whose_job_does_not_fit_is_forgotten(world: World, spool: Path, field: str) -> None:
    """A moment without a time zone, or a job in another VM than the check's."""
    _bounded(world)

    async def body(vms: WorkVms) -> list[Any]:
        old = _runner(world, vms.deps.db, spool)
        check_id = await _running(world, old)
        await old.close()
        assert old.keep is not None
        record = await old.keep.get(runkeep.CHECK, PR_TASK, check_id)
        assert record is not None
        begun = record["begun"]
        wrong = {
            "at": "2026-12-30T12:00:00",
            "life": {**begun["life"], "allocated_at": "2026-12-30T12:00:00"},
            "workvm_id": "wvm-ffffffff",
        }[field]
        await _changed(old, check_id, begun={**begun, field: wrong})
        new = _runner(world, vms.deps.db, spool)
        assert await new.take_up() == []
        return await _records(new)

    assert world.run(body) == []


@pytest.mark.parametrize("renamed", [True, False])
def test_two_records_never_follow_the_same_vm(world: World, spool: Path, renamed: bool) -> None:
    """A copy of a record under another name: refused when it still names the first check, and as a second one of the
    same VM when it names itself."""
    copy = "ck-000000000000"

    async def body(vms: WorkVms) -> tuple[list[str], str]:
        old = _runner(world, vms.deps.db, spool)
        check_id = await _running(world, old)
        await old.close()
        assert old.keep is not None
        record = await old.keep.get(runkeep.CHECK, PR_TASK, check_id)
        assert record is not None
        assert await old.keep.put(
            runkeep.CHECK, PR_TASK, copy, {**record, "check_id": copy if renamed else record["check_id"]}
        )
        new = _runner(world, vms.deps.db, spool)
        taken = await new.take_up()
        _ends(world)
        for found in taken:
            assert (await _ended(new, found.check_id))["state"] == "passed"
        return [found.check_id for found in taken], check_id

    taken, check_id = world.run(body)
    assert taken == [copy if renamed else check_id]
    assert len(world.started) == 1
    assert any(line.startswith("runner.ci check_unreadable") for line in world.logs)


@pytest.mark.parametrize(
    ("changes", "wins"),
    [
        # the same VM in another queue: the first record by name follows it
        ({"order": "p9", "nonce": "0f" * 16}, "copy"),
        ({"order": keep.QUEUED + "p9", "nonce": "0f" * 16}, "copy"),
        # the same run, of which this copy says that nothing ran yet: the record with the job goes on
        ({"begun": None, "workvm_id": None}, "check"),
        ({"order": "p9", "begun": None, "workvm_id": None}, "check"),
        ({"order": keep.QUEUED + "p9", "begun": None, "workvm_id": None}, "check"),
    ],
)
def test_two_records_of_one_run_or_vm_are_never_both_taken_up_whatever_their_queues(
    world: World, spool: Path, changes: dict[str, Any], wins: str
) -> None:
    """The areas share the files and take up their checks one after the other."""
    copy = "ck-000000000000"

    async def body(vms: WorkVms) -> tuple[list[str], str, int]:
        old = _runner(world, vms.deps.db, spool)
        check_id = await _running(world, old)
        await old.close()
        assert old.keep is not None
        record = await old.keep.get(runkeep.CHECK, PR_TASK, check_id)
        assert record is not None
        assert await old.keep.put(runkeep.CHECK, PR_TASK, copy, {**record, "check_id": copy, **changes})
        new = _runner(world, vms.deps.db, spool)
        taken = [*await new.take_up(), *await new.take_up(placed=True), *await new.take_up(queued=True)]
        left = len(await _records(new))
        _ends(world)
        for found in taken:
            assert (await _ended(new, found.check_id))["state"] == "passed"
        return [found.check_id for found in taken], check_id, left

    taken, check_id, left = world.run(body)
    assert taken == [copy if wins == "copy" else check_id]
    assert left == 1
    assert len(world.started) == 1


def test_the_source_and_the_target_of_a_placement_may_be_the_same_device() -> None:
    """The hub places a check on its source's own device as on every other: both records name the placement, and the
    source's names the VM once it took the result."""
    owner, spec = owner_of(request()["owner"]), Spec("checks", PASSING, ".", 1, 600)
    source = Check("ck-1", "k", owner, spec, None, placement="p1", workvm_id="wvm-1")
    target = Check("ck-2", "k", owner, spec, None, order="p1", workvm_id="wvm-1")
    assert keep.holds(source) & keep.holds(target) == set()
    again = Check("ck-3", "k", owner, spec, None, order=keep.QUEUED + "p1")
    assert keep.holds(target) & keep.holds(again) == {"order p1"}


def test_the_vm_of_another_task_is_neither_spared_nor_followed_nor_deleted(
    world: World, spool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(vms: WorkVms) -> tuple[dict[str, Any], int]:
        old = _runner(world, vms.deps.db, spool)
        check_id = await _running(world, old)
        await old.close()
        real = records.get

        async def another(db: Any, workvm_id: str) -> Any:
            vm = await real(db, workvm_id)
            return None if vm is None else dataclasses.replace(vm, task_id="another")

        monkeypatch.setattr(records, "get", another)
        new = _runner(world, vms.deps.db, spool)
        await checkkeep.spare(new.workvms, new.keep)
        assert (new.workvms.kept_runs, new.workvms.kept_checks) == (set(), {})
        await new.take_up()
        answer = await _ended(new, check_id)
        monkeypatch.setattr(records, "get", real)
        return answer, len(await records.live(vms.deps.db))

    answer, live = world.run(body)
    assert (answer["state"], answer["reason"]) == LOST
    assert live == 1


@pytest.mark.parametrize("back", [True, False])
def test_a_store_that_does_not_answer_at_the_take_up_leaves_no_check_running(
    world: World, spool: Path, monkeypatch: pytest.MonkeyPatch, back: bool
) -> None:
    """A passing failure is asked again; one that stays ends the check for the hub's schedule."""

    async def body(vms: WorkVms) -> dict[str, Any]:
        old = _runner(world, vms.deps.db, spool)
        check_id = await _running(world, old)
        await old.close()
        _ends(world)
        real, failures = records.get, [2]

        async def failing(db: Any, workvm_id: str) -> Any:
            if back and not failures[0]:
                return await real(db, workvm_id)
            failures[0] -= 1
            raise psycopg.OperationalError("away")

        monkeypatch.setattr(records, "get", failing)
        new = _runner(world, vms.deps.db, spool, **({} if back else {"lost_s": 0.0}))
        await new.take_up()
        answer = await _ended(new, check_id)
        monkeypatch.setattr(records, "get", real)
        return answer

    answer = world.run(body)
    assert (answer["state"], answer["reason"]) == (("passed", None) if back else LOST)
    assert any(line.startswith("runner.ci check_vm_unread") for line in world.logs)
    assert any(line.startswith("runner.ci check_take_up_failed") for line in world.logs) is not back


def test_a_failure_after_the_end_of_a_taken_up_check_keeps_its_end(
    world: World, spool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(vms: WorkVms) -> dict[str, Any]:
        old = _runner(world, vms.deps.db, spool)
        check_id = await _running(world, old)
        await old.close()

        async def ended(_area: Area, found: Any) -> None:
            found.end("passed", exit_code=0)
            raise RuntimeError("after its end")

        monkeypatch.setattr(Area, "_go_on", ended)
        new = _runner(world, vms.deps.db, spool)
        await new.take_up()
        return await _ended(new, check_id)

    assert world.run(body)["state"] == "passed"


@pytest.mark.parametrize("restarted", [False, True])
def test_a_check_whose_vm_cannot_be_deleted_is_closed_all_the_same(
    world: World, spool: Path, monkeypatch: pytest.MonkeyPatch, restarted: bool
) -> None:
    """The store fails while the VM is deleted, after the end stood: the check gets its time, so it is reported."""

    async def failing(*_args: Any, **_kwargs: Any) -> bool:
        raise psycopg.OperationalError("away")

    async def body(vms: WorkVms) -> None:
        area = _runner(world, vms.deps.db, spool)
        check_id = await _running(world, area)
        if restarted:
            area = await _next(world, area)
        monkeypatch.setattr(area.workvms, "delete", failing)
        _ends(world)
        assert (await _ended(area, check_id))["state"] == "passed"
        found = area.checks[check_id]
        await _until(lambda: found.ended_at is not None)
        assert found.finished is not None

    world.run(body)


@pytest.mark.parametrize("how", ["gone", "hangs"])
def test_a_cancelled_check_stays_cancelled_when_its_vm_did_not_outlive_the_restart(
    world: World, spool: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """`runner_restarted` would make the hub's schedule run a check again that its controller cancelled."""
    _bounded(world)
    clock = [1000.0]

    async def tick(seconds: float) -> None:
        clock[0] += seconds
        await asyncio.sleep(0)

    async def hang(*_args: Any, **_kwargs: Any) -> None:
        await asyncio.Event().wait()

    async def body(vms: WorkVms) -> dict[str, Any]:
        old = _runner(world, vms.deps.db, spool)
        check_id = await _running(world, old)
        await old.close()
        await _changed(old, check_id, cancel="closed")
        if how == "gone":
            for name in world.instances:
                world.instances[name] = "Stopped"
            return await _ended(await _next(world, old), check_id)
        world.now += timedelta(hours=3)
        monkeypatch.setattr(Area, "_job", hang)
        new = _runner(world, vms.deps.db, spool, clock=lambda: clock[0], tick=tick)
        await new.take_up()
        return await _ended(new, check_id)

    answer = world.run(body)
    assert (answer["state"], answer["reason"]) == ("cancelled", "closed")
    assert len(world.started) == 1


def test_a_folder_that_cannot_be_listed_names_no_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runkeep, "AGAIN_SECONDS", ())
    (tmp_path / "run-files").write_bytes(b"")  # a file in the directory's place
    logs: list[str] = []
    folder = runkeep.Folder(directory=tmp_path / "run-files", log=logs.append)
    assert asyncio.run(folder.checks()) == []
    assert len(logs) == 1


# -- a check on another device ----------------------------------------------------------------------------------------


def _source(world: World, db: Any, spool: Path, placer: Placer) -> dict[str, Any]:
    """The settings of a controller's device without room, whose hub places checks elsewhere."""
    del world, db, spool
    return {"placer": placer, "env": SimpleNamespace(desired={"ci_place": True})}


def _full(area: Area) -> None:
    async def start_refusal(cpus: int, *, kind: str = CI) -> str | None:
        del cpus, kind
        return "slot"

    area.workvms.start_refusal = start_refusal  # type: ignore[method-assign]


@pytest.mark.parametrize("end", ["ended", "back"])
def test_a_check_on_another_device_is_followed_at_the_hub_again(world: World, spool: Path, end: str) -> None:
    """The stopping runner no longer cancels the placement; the next one takes the result, or runs the check here when
    the hub sends it back."""
    placer = Placer(places=(PLACED,), polls=({"state": "running"},))
    placer.results[SEALED] = RESULT

    async def body(vms: WorkVms) -> dict[str, Any]:
        settings = _source(world, vms.deps.db, spool, placer)
        world.scripts[PASSING] = (TAIL, "exited", 0)
        old = _runner(world, vms.deps.db, spool, **settings)
        _full(old)
        check_id = str((await old.handle("check", {**request(), "fetch": {"url": URL}}))["check_id"])
        await _until(lambda: len(placer.polled) > 1)
        await old.close()
        placer.polls = [
            {"state": "ended", "result_sealed": SEALED} if end == "ended" else {"state": "gone", "reason": "refused"}
        ]
        return await _ended(await _next(world, old, **settings), check_id)

    answer = world.run(body)
    assert answer["state"] == "passed"
    assert placer.cancels == []
    assert len(placer.placed) == 1
    assert len(world.started) == (0 if end == "ended" else 1)
    assert not any(URL in line for line in world.logs)


ENDED = {"state": "ended", "result_sealed": SEALED}
REFUSED = {"state": "gone", "reason": "refused"}


@pytest.mark.parametrize(
    ("answer", "poll", "changes", "end", "cancels", "ran"),
    [
        # a device claimed it, or it ended there: followed without a cancel, never run a second time
        (RUNNING, ENDED, {}, ("passed", None), [], 0),
        ({**PLACED, **ENDED}, ENDED, {}, ("passed", None), [], 0),
        (RUNNING, REFUSED, {}, ("passed", None), [], 1),
        # it ran there and was ended there: that is its end
        (RUNNING, {"state": "ended", "result_sealed": "credit"}, {}, ("cancelled", "credit_exhausted"), [], 0),
        # its target got no head: nothing ran
        (RUNNING, {"state": "ended", "result_sealed": "unlinked"}, {}, ("passed", None), [], 1),
        # no device claimed it, and none will: run here
        (WITHDRAWN, None, {}, ("passed", None), [], 1),
        (WITHDRAWN, None, {"archive": None}, LOST, [], 0),
        # cancelled: its placement is cancelled too, and nothing runs again
        (RUNNING, {"state": "ended"}, {"cancel": "closed"}, ("cancelled", "closed"), [("p1", "closed")], 0),
        (WITHDRAWN, None, {"cancel": "closed"}, ("cancelled", "closed"), [], 0),
    ],
)
def test_a_check_whose_acceptance_was_lost_is_looked_up_before_it_runs_again(
    world: World,
    spool: Path,
    *,
    answer: dict[str, Any],
    poll: dict[str, Any] | None,
    changes: dict[str, Any],
    end: tuple[str, str | None],
    cancels: list[tuple[str, str]],
    ran: int,
) -> None:
    """The runner stopped after the hub took the check and before its placement was kept: the next one settles the
    ticket at the hub, so no second attempt starts while the first may still run on the other device."""
    placer = Placer(places=(None,), polls=(poll,))
    credit = {**RESULT, "state": "cancelled", "reason": "credit_exhausted", "exit_code": None}
    placer.results = {SEALED: RESULT, "unlinked": placed.ERROR_RESULT, "credit": credit}

    async def body(vms: WorkVms) -> dict[str, Any]:
        settings = _source(world, vms.deps.db, spool, placer)
        world.scripts[PASSING] = (TAIL, "exited", 0)
        old = _runner(world, vms.deps.db, spool, **settings)
        _full(old)
        check_id = str((await old.handle("check", {**request(), "fetch": {"url": URL}}))["check_id"])
        await _until(lambda: placer.placed)
        await old.close()
        if changes:
            await _changed(old, check_id, **changes)
        placer.withdraws, asked = [answer], len(placer.placed)
        found = await _ended(await _next(world, old, **settings), check_id)
        assert len(placer.placed) == asked  # no new request of a placement
        return found

    found = world.run(body)
    assert (found["state"], found["reason"]) == end
    assert placer.cancels == cancels
    assert placer.withdrawn == [(placer.placed[0]["nonce"], changes.get("cancel", "stopped"))]  # the same ticket
    assert len(world.started) == ran


async def _unsure(world: World, db: Any, spool: Path, placer: Placer, settings: dict[str, Any]) -> tuple[Area, str]:
    """A runner that stopped before the hub's answer to its hand-over came."""
    world.scripts[PASSING] = (TAIL, "exited", 0)
    old = _runner(world, db, spool, **settings)
    _full(old)
    check_id = str((await old.handle("check", {**request(), "fetch": {"url": URL}}))["check_id"])
    await _until(lambda: placer.placed)
    await old.close()
    return old, check_id


def test_neither_a_refusal_nor_a_silent_store_proves_that_no_placement_exists(world: World, spool: Path) -> None:
    """The hub is not reached; it does not know the question by the ticket and refuses a new placement; the store does
    not give the workgroup key: asked again, never a second run."""
    placer = Placer(places=(None,), polls=(ENDED,))
    placer.results[SEALED] = RESULT
    placer.withdraws = [None, {}, {}, RUNNING]
    place, answers = placer.place, [psycopg.OperationalError("away"), {"state": placed.NO_ROOM}]

    async def answered(*args: Any) -> Any:
        await place(*args)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def body(vms: WorkVms) -> dict[str, Any]:
        settings = _source(world, vms.deps.db, spool, placer)
        old, check_id = await _unsure(world, vms.deps.db, spool, placer, settings)
        placer.place = answered  # type: ignore[method-assign,assignment]
        return await _ended(await _next(world, old, **settings), check_id)

    assert world.run(body)["state"] == "passed"
    assert (answers, placer.cancels, world.started) == ([], [], [])


@pytest.mark.parametrize(
    ("row", "poll", "end", "ran"),
    [
        (RUNNING, ENDED, ("passed", None), 0),
        # the row this question made, whose order has no link to the head: its target runs nothing
        (REQUESTED, {"state": "ended", "result_sealed": "unlinked"}, ("passed", None), 1),
        ({"state": placed.NO_ROOM}, None, ("error", "vm_lost"), 0),
    ],
)
def test_an_older_hub_is_asked_with_the_order_and_no_time_that_passed_starts_a_second_run(
    world: World,
    spool: Path,
    *,
    row: dict[str, Any],
    poll: dict[str, Any] | None,
    end: tuple[str, str | None],
    ran: int,
) -> None:
    """A hub that does not know the question by the ticket answers its row to the same order; the row is never
    cancelled, since a device may claim it meanwhile. One that refuses all the time leaves the check without a run."""
    placer = Placer(places=(None,), polls=(poll,))
    placer.results = {SEALED: RESULT, "unlinked": placed.ERROR_RESULT}

    async def body(vms: WorkVms) -> dict[str, Any]:
        settings = _source(world, vms.deps.db, spool, placer)
        old, check_id = await _unsure(world, vms.deps.db, spool, placer, settings)
        placer.withdraws, placer.places = [{}], [row]
        new = await _next(world, old, **settings)
        if "id" not in row:
            await _until(lambda: len(placer.withdrawn) > 2)
            new.clock = lambda: time.monotonic() + new.checks[check_id].spec.timeout_seconds + new.lost_s
        return await _ended(new, check_id)

    found = world.run(body)
    assert (found["state"], found["reason"]) == end
    assert placer.cancels == []
    assert len({order["nonce"] for order in placer.placed}) == 1  # the same ticket
    assert len(world.started) == ran


def test_a_second_restart_while_a_found_placement_is_followed_runs_the_check_once(world: World, spool: Path) -> None:
    placer = Placer(places=(None,), polls=({"state": "running"},))
    placer.results[SEALED] = RESULT

    async def body(vms: WorkVms) -> dict[str, Any]:
        settings = _source(world, vms.deps.db, spool, placer)
        old, check_id = await _unsure(world, vms.deps.db, spool, placer, settings)
        placer.withdraws = [RUNNING]
        second = await _next(world, old, **settings)
        await _until(lambda: placer.polled)
        await second.close()
        placer.polls = [ENDED]
        return await _ended(await _next(world, second, **settings), check_id)

    assert world.run(body)["state"] == "passed"
    assert (placer.cancels, world.started) == ([], [])


def test_a_cancel_while_a_found_placement_is_followed_reaches_it(world: World, spool: Path) -> None:
    placer = Placer(places=(None,), polls=({"state": "running"},))

    async def body(vms: WorkVms) -> dict[str, Any]:
        settings = _source(world, vms.deps.db, spool, placer)
        old, check_id = await _unsure(world, vms.deps.db, spool, placer, settings)
        placer.withdraws = [RUNNING]
        new = await _next(world, old, **settings)
        await _until(lambda: placer.polled)
        await new.handle("cancel", {"check_id": check_id, "reason": "closed"})
        await _until(lambda: placer.cancels)
        placer.polls = [{"state": "ended"}]
        return await _ended(new, check_id)

    answer = world.run(body)
    assert (answer["state"], answer["reason"]) == ("cancelled", "closed")
    assert placer.cancels == [("p1", "closed")]
    assert world.started == []


@pytest.mark.parametrize(
    ("begun", "cancel", "ending"),
    [
        (False, None, ("error", "workvm_unavailable")),
        (True, None, ("error", "vm_lost")),
        (False, "closed", ("cancelled", "closed")),
    ],
)
def test_a_placed_check_whose_task_fails_in_a_runner_that_goes_on_is_reported(
    world: World, monkeypatch: pytest.MonkeyPatch, begun: bool, cancel: str | None, ending: tuple[str, str]
) -> None:
    """The store does not answer: the check ends and its end reaches the hub, whose row would else stay `running`."""
    world.browser.codeload[URL] = head_archive()
    hub = Hub()

    async def body(vms: WorkVms) -> None:
        area = _runner(world, vms.deps.db, None)

        async def failing(*_args: Any, **_kwargs: Any) -> Any:
            (found,) = area.checks.values()
            found.cancel = cancel
            raise psycopg.OperationalError("away")

        if begun:
            monkeypatch.setattr(area, "_execute", failing)
        else:
            monkeypatch.setattr(area.workvms, "obtain", failing)
        kept = placed.TargetState(area=area, keys=_keys)
        await _until_settled(hub, kept, [order(command=WAITING)])
        assert kept.left == set()
        assert await records.live(vms.deps.db) == []

    world.run(body)
    assert _states(hub.reports) == ["running", "ended"]
    end = _opened(hub.reports[1])
    assert (end["state"], end["reason"]) == ending
    assert any(line.startswith("runner.ci check_failed") for line in world.logs)


def test_a_check_of_the_hub_s_own_queue_goes_on_and_is_taken_up_by_its_own_area_alone(world: World) -> None:
    world.browser.codeload[URL] = head_archive()
    asked = request()
    world.scripts[PASSING] = (b"collected 3 items\n", "running", None)

    async def body(vms: WorkVms) -> dict[str, Any]:
        old = _runner(world, vms.deps.db, None)
        owner = owner_of(asked["owner"])
        old.placed_check(owner, "k", Spec("checks", PASSING, ".", 1, 600), URL, None, order=keep.QUEUED + "p1")
        await _until(lambda: any(command == "wait" for _vm, command in world.shell_calls))
        new = await _next(world, old)  # as this device's controller: it takes none up
        assert new.checks == {}
        assert await new.take_up(placed=True) == []
        [found] = await new.take_up(queued=True)
        assert found.order == keep.QUEUED + "p1"
        _ends(world)
        return await _ended(new, found.check_id)

    assert world.run(body)["state"] == "passed"
    assert len(world.started) == 1


Step = Callable[[Area, placed.TargetState], Awaitable[Any]]


@pytest.mark.parametrize("listed", [True, False])
def test_the_target_of_a_placed_check_goes_on_with_it(world: World, listed: bool) -> None:
    """The device that runs another's check restarts: the next runner follows the job and reports its result; one the
    hub no longer lists is stopped with its VM. Its record goes once the hub lists the order no more."""
    world.browser.codeload[URL] = head_archive()
    hub = Hub()

    async def body(vms: WorkVms) -> list[Any]:
        old = _runner(world, vms.deps.db, None)
        kept = placed.TargetState(area=old, keys=_keys)
        await placed.step(hub, _keys, [order(command=WAITING)], kept)
        await _until(lambda: any(command == "wait" for _vm, command in world.shell_calls))
        await old.close()
        await asyncio.gather(*kept.tasks.values(), return_exceptions=True)
        await placed.step(hub, _keys, [{**order(command=WAITING), "state": "running"}], kept)
        assert _states(hub.reports) == ["running"]  # the claim alone: the runner that stops reports no end
        assert (kept.left, kept.outcomes, kept.done) == ({"p1"}, {}, {})
        reported = len(hub.reports)
        new = _runner(world, vms.deps.db, None)
        await checkkeep.spare(new.workvms, new.keep)
        await new.workvms.reconcile()
        assert await new.take_up() == []  # none of this device's controller
        assert await new.take_up(queued=True) == []  # nor of the hub's own queue
        found = await new.take_up(placed=True)
        assert [check.order for check in found] == ["p1"]
        state = placed.TargetState(area=new, keys=_keys, resumed={"p1": found[0]})
        if listed:
            _ends(world)
        await _until_settled(hub, state, [{**order(command=WAITING), "state": "running"}] if listed else [])
        await placed.step(hub, _keys, [], state)
        assert await _records(new) == []
        assert (state.tasks, state.outcomes, state.done, state.dropped) == ({}, {}, {}, set())
        assert await records.live(vms.deps.db) == []
        return hub.reports[reported:]

    reports = world.run(body)
    assert len(world.started) == 1
    if listed:
        assert _states(reports) == ["ended"]
        assert (_opened(reports[0])["state"], _opened(reports[0])["exit_code"]) == ("passed", 0)
    else:
        assert reports == []
        assert [job.state for job in world.helper.jobs.values()] == ["killed"]
