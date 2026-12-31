"""The device a placed work VM runs on keeps the disk of a stopped one and starts it again from it (ML-18,
`agent_runner.workvm.placed_target`, "A stop keeps the disk"), over the kit's fake Lima with real PostgreSQL.

The hub's side is `Reports` of `test_placed_vm.py`; an order with `kept_until` is one of a kept disk. The session's side
is `test_placed_stopped_source.py`.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Sequence
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.crypto.encoding import format_time, parse_time
from agent_runner.runplace.target import REPORT_TRIES
from agent_runner.sync.http import HubRefusal
from agent_runner.vm.lima import EXIT_TIMEOUT
from agent_runner.workvm import jobs, reconcile, records
from agent_runner.workvm.jobs import WorkVmError
from agent_runner.workvm.manager import WorkVms
from agent_runner.workvm.placed_source import RESUME_SECONDS
from agent_runner.workvm.placed_target import REOPEN_SECONDS, PlacedTarget
from agent_runner.workvm.records import WorkVm
from agent_runner.workvm.work_cap import Cap

from .kit import World
from .test_placed_vm import AWAY, OTHER, Reports, carrier, lost, nothing_left, order, over, started, until, world
from .test_remote_calls_stream import ORG, PLACEMENT

__all__ = ["world"]

SERVED = [("accepted", None), ("started", None)]
ENDED = [("ending", "restart"), ("ended", "restart")]
"""A VM that ran at the restart: the hub confirms its end, the disk goes, and the hub hears that it is gone."""
FIRST, SECOND = "2026-12-27T12:00:00.001Z", "2026-12-27T12:00:00.002Z"
"""The hub's names of two resumes."""


def kept(state: str = "stopped", attempt: str | None = None) -> dict[str, Any]:
    """The hub's order of a placement whose disk is kept (`stopped`), or is to start again (`placed`), after the resume
    `attempt`, if any."""
    named = {} if attempt is None else {"resumed_at": attempt}
    return {**order(state), "kept_until": "2026-12-28T12:00:00.000Z", **named}


def attempts(reports: Reports, event: str) -> list[str | None]:
    """The attempt each report of the event named."""
    return [seen.get("resumed_at") for seen in reports.seen if seen["event"] == event]


async def row(vms: WorkVms, vm: WorkVm) -> WorkVm:
    found = await records.get(vms.deps.db, vm.id)
    assert found is not None
    return found


async def told(target: PlacedTarget, *orders: dict[str, Any]) -> None:
    """The next desired state, and what it began is done."""
    target.follow(list(orders))
    await over(target)


async def stopped(vms: WorkVms, reports: Reports) -> tuple[PlacedTarget, WorkVm]:
    """A placement that served and that its session stopped."""
    vms.reconciled = True
    target = carrier(vms, reports)
    vm = await started(target, reports)
    reports.script["alive"] = ["stopped"]
    await over(target)
    return target, vm


def at_the_hub(**script: Sequence[str | Exception]) -> Reports:
    """The hub's answers for a placement that a former daemon reported `started`: `life()` begins with that."""
    reports = Reports(**script)
    reports.seen.append({"placement_id": PLACEMENT, "event": "started"})
    return reports


async def restarted(world: World, former: PlacedTarget, reports: Reports) -> PlacedTarget:
    """`next_daemon` of a device on which a VM of a placement was left."""
    target = await next_daemon(world, former, reports)
    assert target.workvms.placed_left
    return target


async def next_daemon(world: World, former: PlacedTarget, reports: Reports) -> PlacedTarget:
    """The daemon of `former` ends, none of its placements and no renewal of their leases goes on, and a new one took
    its work VMs up."""
    renewals = [
        task
        for task in asyncio.all_tasks()
        if getattr(task.get_coro(), "__qualname__", "") == PlacedTarget._alive.__qualname__
    ]
    left: list[asyncio.Task[Any]] = [*former.tasks.values(), *renewals]
    for task in left:
        task.cancel()
    await asyncio.gather(*left, return_exceptions=True)
    fresh = WorkVms(world.deps(former.workvms.deps.db))
    await fresh.reconcile()
    return carrier(fresh, reports)


def ends_then_starts(world: World, since: int) -> bool:
    """Whether Lima ended the VM and only then started it, in its calls from the number `since` on."""
    names = [name for name, _ in world.calls[since:] if name in {"stop", "halt", "start"}]
    return names[0] in {"stop", "halt"} and names[-1] == "start"


async def runs_again(target: PlacedTarget, reports: Reports, attempt: str = FIRST, times: int = 2) -> None:
    target.follow([kept("placed", attempt)])
    await until(lambda: reports.life().count(("started", None)) == times)


def test_a_stopped_placement_keeps_its_disk_and_starts_from_it(world: World) -> None:
    """Stopped it holds no RAM, no stream, no scratch file and no lease; the hub's next order starts the same VM with
    the same task volume, and a placement no longer listed leaves nothing."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target, vm = await stopped(vms, reports)
        assert reports.life() == SERVED
        assert (await row(vms, vm)).state == "stopped"
        assert list(world.instances.values()) == ["Stopped"]
        assert (target.kept, target.over, target.owned, target.begun) == ({PLACEMENT}, {}, {}, set())
        assert (target.calls.placed, list(world.tmp.iterdir())) == ({}, [])
        renewed = len(reports.seen)
        await told(target, kept())
        await asyncio.sleep(3 * target.report_seconds)
        assert len(reports.seen) == renewed
        assert (await row(vms, vm)).state == "stopped"

        opened = len(world.volumes)
        await runs_again(target, reports)
        assert [found.id for found in await records.live(vms.deps.db, "running")] == [vm.id]
        assert world.volumes[opened:] == [world.volumes[0]]  # sealed with the same task's key as before
        assert reports.life() == SERVED * 2
        assert [name for name, _ in world.calls].count("clone") == 1

        await told(target)
        assert reports.life()[-1] == ("ended", "withdrawn")
        for event in ("accepted", "started"):
            assert attempts(reports, event) == [None, FIRST]
        assert attempts(reports, "ended") == [FIRST]
        assert target.kept == set()
        await nothing_left(world, target, vm)

    world.run(body)


@pytest.mark.parametrize("code", [jobs.CRYPT_FAILED, EXIT_TIMEOUT])
def test_a_resume_whose_volume_does_not_open_is_heard_by_the_session(world: World, code: int) -> None:
    """The resume is not refused, so the session hears the code of this device's own call at its first one, and the
    next one opens the volume of the same disk."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target, vm = await stopped(vms, reports)
        opened = len(world.volumes)
        world.helper_fail["crypt"] = jobs.ShellResult(code, b"", False)
        await runs_again(target, reports)
        del world.helper_fail["crypt"]
        assert (reports.life(), len(world.volumes)) == (SERVED * 2, opened)
        shell = target.calls.placed[PLACEMENT].shell
        for expected in (code, 0):
            argv = jobs.crypt_argv(vm.disk_gib)
            assert (await shell(argv, stdin=bytes(64), timeout=10.0, limit=4096)).returncode == expected
        assert set(world.volumes[opened:]) == {world.volumes[0]}  # the same disk, with the same key
        assert (await row(vms, vm)).state == "running"
        await told(target)
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_resume_whose_volume_hangs_is_heard_while_its_session_still_waits(world: World) -> None:
    """Review 1 of #4639: a call that opens the volume and gets no answer ran for five minutes, longer than the
    session's device waits for a resume, so nobody heard of the volume. A later call that opened it drops the code."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target, vm = await stopped(vms, reports)
        shell_for = vms.deps.shell_for
        waited: list[float] = []

        def hanging(found: Any) -> Any:
            shell = shell_for(found)

            async def call(argv: Any, *, timeout: float, **more: Any) -> jobs.ShellResult:
                if list(argv) != list(jobs.crypt_argv(vm.disk_gib)):
                    result: jobs.ShellResult = await shell(argv, timeout=timeout, **more)
                    return result
                waited.append(timeout)  # no answer: the call ends at its own limit
                return jobs.ShellResult(EXIT_TIMEOUT, b"", False)

            return call

        vms.deps.shell_for = hanging
        await runs_again(target, reports)
        vms.deps.shell_for = shell_for
        assert (reports.life(), waited) == (SERVED * 2, [REOPEN_SECONDS])
        assert REOPEN_SECONDS * 2 < RESUME_SECONDS  # the boot has the longer part
        shell = target.calls.placed[PLACEMENT].shell
        for argv, stdin in ((jobs.version_argv(), None), (jobs.crypt_argv(vm.disk_gib), bytes(64))):
            assert (await shell(argv, stdin=stdin, timeout=10.0, limit=4096)).returncode == 0
        await told(target)
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_cap_that_comes_while_an_ordinary_vm_is_stopped_refuses_its_resume_and_keeps_the_disk(world: World) -> None:
    """Review 2 of #4367: a resume checked nothing of its order's scope, so an ordinary work VM above the cap that came
    while it was stopped started again. The resume is refused with `vm_size_invalid`, the disk stays, and a resume after
    the cap is gone starts it."""

    async def body(vms: WorkVms) -> None:
        vms.reconciled = True
        vms.deps.names_scope = lambda: True
        reports = Reports()
        target = carrier(vms, reports)
        ordinary = {"cpus": 2, "scope": "task"}
        target.follow([{**order(), **ordinary}])
        await until(lambda: ("started", None) in reports.life())
        (vm,) = await records.live(vms.deps.db)
        reports.script["alive"] = ["stopped"]
        await over(target)
        vms.deps.work_max_cpus = lambda: Cap(1, frozenset({"task", "session", "browser"}))
        await told(target, {**kept("placed", FIRST), **ordinary})
        assert reports.life()[2:] == [("refused", "vm_size_invalid")]
        assert (await row(vms, vm)).state == "stopped"
        assert (target.kept, target.over) == ({PLACEMENT}, {})
        vms.deps.work_max_cpus = lambda: None
        await told(target, {**kept(attempt=FIRST), **ordinary})
        target.follow([{**kept("placed", SECOND), **ordinary}])
        await until(lambda: reports.life().count(("started", None)) == 2)
        assert (await row(vms, vm)).state == "running"
        await told(target)
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_cap_that_comes_during_the_admission_of_a_resume_refuses_it_and_keeps_the_disk(world: World) -> None:
    """Review 2 of #4367 (to-do 01a2c246-89bd-71a2): the resume checked its order's scope before its queue and its
    admission, so a cap that came there let the ordinary VM start above it. The last check is directly before
    `limactl start`: the VM is not started, stays stopped with its disk, and a resume after the cap starts it."""

    async def body(vms: WorkVms) -> None:
        vms.reconciled = True
        vms.deps.names_scope = lambda: True
        reports = Reports()
        target = carrier(vms, reports)
        ordinary = {"cpus": 2, "scope": "task"}
        target.follow([{**order(), **ordinary}])
        await until(lambda: ("started", None) in reports.life())
        (vm,) = await records.live(vms.deps.db)
        reports.script["alive"] = ["stopped"]
        await over(target)
        admission = vms.deps.admission
        admitted = admission.started

        async def capped(*args: Any, **kwargs: Any) -> None:
            await admitted(*args, **kwargs)
            vms.deps.work_max_cpus = lambda: Cap(1, frozenset({"task", "session", "browser"}))

        admission.started = capped  # type: ignore[method-assign]
        starts = [name for name, _ in world.calls].count("start")
        await told(target, {**kept("placed", FIRST), **ordinary})
        assert reports.life()[2:] == [("refused", "vm_size_invalid")]
        assert [name for name, _ in world.calls].count("start") == starts
        assert (await row(vms, vm)).state == "stopped"
        assert list(world.instances.values()) == ["Stopped"]
        assert (target.kept, target.over) == ({PLACEMENT}, {})
        admission.started = admitted  # type: ignore[method-assign]
        vms.deps.work_max_cpus = lambda: None
        await told(target, {**kept(attempt=FIRST), **ordinary})
        target.follow([{**kept("placed", SECOND), **ordinary}])
        await until(lambda: reports.life().count(("started", None)) == 2)
        assert (await row(vms, vm)).state == "running"
        await told(target)
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_stopped_test_vm_resumes_with_its_cores_under_the_cap(world: World) -> None:
    """The test VM of a `test.run` keeps its cores: the cap of the session scopes refuses no resume of it, and its
    samples name `test_run` again."""

    async def body(vms: WorkVms) -> None:
        vms.reconciled = True
        vms.deps.names_scope = lambda: True
        vms.deps.work_max_cpus = lambda: Cap(1, frozenset({"task", "session", "browser"}))
        vms.deps.settings = dataclasses.replace(vms.deps.settings, run_max_cpus=12)
        reports = Reports()
        target = carrier(vms, reports)
        run = {"cpus": 2, "scope": "run"}
        target.follow([{**order(), **run}])
        await until(lambda: ("started", None) in reports.life())
        (vm,) = await records.live(vms.deps.db)
        reports.script["alive"] = ["stopped"]
        await over(target)
        vms.placed_scopes.clear()
        target.follow([{**kept("placed", FIRST), **run}])
        await until(lambda: reports.life().count(("started", None)) == 2)
        assert vms.placed_scopes == {vm.id: "run"}
        await told(target)
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_stop_ends_the_marks_of_a_browser_and_a_job(world: World) -> None:
    """The VM that runs again has neither, so the idle passes of the device count it like any other."""

    async def body(vms: WorkVms) -> None:
        vms.reconciled = True
        reports = Reports()
        target = carrier(vms, reports)
        vm = await started(target, reports)
        vms.placed_browsers.add(vm.id)
        vms.placed_jobs.add(vm.id)
        idle = timedelta(seconds=world.settings.idle_seconds + 1)
        world.now += idle
        assert await vms.idle_pass() == []
        reports.script["alive"] = ["stopped"]
        await over(target)
        assert (vms.placed_browsers, vms.placed_jobs) == (set(), set())
        await runs_again(target, reports)
        world.now += idle
        assert await vms.idle_pass() == [vm.id]
        await told(target)
        await nothing_left(world, target, vm)

    world.run(body)


@pytest.mark.parametrize("event", ["accepted", "started"])
def test_a_stop_before_the_vm_serves_keeps_the_disk(world: World, event: str) -> None:
    async def body(vms: WorkVms) -> None:
        vms.reconciled = True
        reports = Reports(**{event: ["stopped"]})
        target = carrier(vms, reports)
        target.follow([order()])
        await until(lambda: PLACEMENT in target.kept)
        await over(target)
        assert list(world.instances.values()) == ["Stopped"]
        assert reports.life() == SERVED[: 1 + (event == "started")]

    world.run(body)


def test_a_list_with_a_kept_disk_asks_the_hub_at_once(world: World) -> None:
    """The hub's answer decides, not the list, which may be older than the last report."""

    async def body(vms: WorkVms) -> None:
        vms.reconciled = True
        reports = Reports(alive=["running", "stopped"])
        target = carrier(vms, reports)
        target.report_seconds = 60.0
        vm = await started(target, reports)

        def renewals() -> int:
            return sum(1 for seen in reports.seen if seen["event"] == "alive")

        target.follow([kept()])
        await until(lambda: renewals() == 1)
        assert not target.stops[PLACEMENT].done()
        target.follow([kept()])
        await over(target)
        assert (await row(vms, vm)).state == "stopped"

    world.run(body)


def test_a_vm_its_session_stopped_and_needs_again_starts_from_its_disk(world: World) -> None:
    """The device heard neither of the stop nor of the resume until its next report, which names the attempt before
    them: the answer `stopped` ends the calls from before the stop, and the listed attempt starts the disk."""

    async def body(vms: WorkVms) -> None:
        vms.reconciled = True
        reports = Reports(alive=["stopped"])
        target = carrier(vms, reports)
        target.report_seconds = 60.0
        vm = await started(target, reports)
        target.follow([kept("placed", FIRST)])
        await until(lambda: reports.life() == SERVED * 2)
        assert (attempts(reports, "alive"), attempts(reports, "started")) == ([None], [None, FIRST])
        assert [found.id for found in await records.live(vms.deps.db, "running")] == [vm.id]
        assert "stop" in {name for name, _ in world.calls}
        await told(target)
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_resume_the_hub_stopped_is_not_started_again(world: World) -> None:
    """The list still names the attempt the hub ended meanwhile, by its time or by its session: only a newer one starts
    the disk again."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target, vm = await stopped(vms, reports)
        reports.script["accepted"] = ["stopped"]
        target.follow([kept("placed", FIRST)])
        await told(target, kept("placed", FIRST))
        assert reports.life()[2:] == [("accepted", None)]
        assert ((await row(vms, vm)).state, target.kept) == ("stopped", {PLACEMENT})
        await runs_again(target, reports, SECOND)
        assert attempts(reports, "accepted") == [None, FIRST, SECOND]
        await told(target)

    world.run(body)


def test_a_lost_disk_is_reported_for_the_newest_attempt_as_well(world: World) -> None:
    """The hub takes the end of an older attempt for no end: its session resumed the VM in between."""

    async def body(vms: WorkVms) -> None:
        reports = Reports(ended=["stopped"])
        target, vm = await stopped(vms, reports)
        await lost(world, vms)
        await told(target, kept())
        assert target.over == {}
        await told(target, kept("placed", FIRST))
        assert reports.life()[2:] == [("ended", "disk_gone")] * 2
        assert (attempts(reports, "ended"), target.over) == ([None, FIRST], {PLACEMENT: None})
        await told(target)
        assert target.attempts == {}
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_start_that_fails_is_refused_and_leaves_the_disk(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target, vm = await stopped(vms, reports)
        world.exhausted.add(ORG)
        await told(target, kept("placed", FIRST))
        assert reports.life()[2:] == [("refused", "credit_exhausted")]
        assert attempts(reports, "refused") == [FIRST]
        assert (await row(vms, vm)).state == "stopped"
        assert (target.kept, target.over) == ({PLACEMENT}, {})
        world.exhausted.clear()
        await told(target, kept(attempt=FIRST))
        await runs_again(target, reports, SECOND)
        assert (await row(vms, vm)).state == "running"
        await told(target)

    world.run(body)
    assert world.instances == {}


@pytest.mark.parametrize("state", ["stopped", "placed"])
def test_a_disk_that_is_gone_ends_the_placement(world: World, state: str) -> None:
    """Never a new, empty disk in its place."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target, vm = await stopped(vms, reports)
        await lost(world, vms)
        await told(target, kept(state))
        assert reports.life()[2:] == [("ended", "disk_gone")]
        assert target.kept == set()
        await nothing_left(world, target, vm)

    world.run(body)
    assert [name for name, _ in world.calls].count("clone") == 1


def test_a_list_from_before_the_stop_changes_nothing(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target, vm = await stopped(vms, reports)
        reports.script["ending"] = ["stopped"]  # the hub's answer decides, not the list
        target.report_seconds = 60.0  # no renewal hears `stopped` before the question is asked
        await told(target, order("running"))
        assert reports.life() == [*SERVED, ("ending", "restart")]
        assert (target.kept, target.over) == ({PLACEMENT}, {})
        assert (await row(vms, vm)).state == "stopped"

    world.run(body)


def test_a_stop_that_fails_is_tried_again_with_the_next_list(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its lease is renewed no more, and the disk stays whatever failed."""

    async def body(vms: WorkVms) -> None:
        vms.reconciled = True
        reports = Reports()
        target = carrier(vms, reports)
        vm = await started(target, reports)
        world.fail = {"stop", "halt"}
        reports.script["alive"] = ["stopped"]
        await over(target)
        assert list(world.instances.values()) == ["Running"]
        renewed = len(reports.seen)

        async def broken(*_: Any, **__: Any) -> bool:
            raise RuntimeError("secret")

        with monkeypatch.context() as patched:
            patched.setattr(vms, "stop", broken)
            await told(target, kept())
        assert f"runner.workvm placed_failed placement_id={PLACEMENT} error=RuntimeError" in world.logs
        await records.update(vms.deps.db, vm.id, state="stopping")
        await told(target, kept())
        assert (await row(vms, vm)).state == "stopping"
        assert (target.kept, len(reports.seen)) == ({PLACEMENT}, renewed)
        world.fail = set()
        await told(target, kept())
        assert (await row(vms, vm)).state == "stopped"
        assert list(world.instances.values()) == ["Stopped"]

    world.run(body)
    assert not any("secret" in line for line in world.logs)


@pytest.mark.parametrize("confirmed", [True, False], ids=["stops-now", "still-runs"])
def test_a_vm_whose_stop_failed_is_stopped_before_it_starts_again(world: World, confirmed: bool) -> None:
    """Its jobs still run, and its session counts them as lost: the attempt never serves the VM as it is. While its end
    is not confirmed the attempt is refused, and a later one starts it."""

    async def body(vms: WorkVms) -> None:
        vms.reconciled = True
        reports = Reports()
        target = carrier(vms, reports)
        vm = await started(target, reports)
        world.fail = {"stop", "halt"}
        reports.script["alive"] = ["stopped"]
        await over(target)
        assert ((await row(vms, vm)).state, list(world.instances.values())) == ("running", ["Running"])
        if not confirmed:
            await told(target, kept("placed", FIRST))
            assert reports.life() == [*SERVED, ("refused", "workvm_unavailable")]
            assert attempts(reports, "refused") == [FIRST]
            assert (target.kept, list(world.instances.values())) == ({PLACEMENT}, ["Running"])
        world.fail = set()
        before = len(world.calls)
        await runs_again(target, reports, FIRST if confirmed else SECOND)
        assert ends_then_starts(world, before)
        assert [found.id for found in await records.live(vms.deps.db, "running")] == [vm.id]
        await told(target)

    world.run(body)


def test_the_disk_goes_after_the_time_the_hub_named_without_another_word(world: World) -> None:
    """The answer to the report names it, also for a VM that was idle and stopped long before: the disk does not go by
    the time of that stop before the next list names the hub's (Review 2 of #3629)."""

    async def body(vms: WorkVms) -> None:
        vms.reconciled = True
        reports = Reports()
        target = carrier(vms, reports)
        vm = await started(target, reports)
        world.now += timedelta(seconds=world.settings.idle_seconds + 1)
        assert await vms.idle_pass() == [vm.id]
        world.now += timedelta(hours=2)
        reports.script["alive"] = ["stopped"]
        await over(target)
        keep = timedelta(seconds=vms.deps.settings.keep_stopped_seconds)
        assert (await row(vms, vm)).kept_until == world.now + keep
        world.now += keep - timedelta(seconds=1)
        assert await vms.idle_pass() == []
        world.now += timedelta(seconds=2)
        assert await vms.idle_pass() == [vm.id]
        assert world.instances == {}
        await told(target, kept())
        assert reports.life()[-1] == ("ended", "disk_gone")
        await nothing_left(world, target, vm)

    world.run(body)


def until_then(vms: WorkVms, stop: datetime) -> str:
    """The hub's `kept_until` of a VM stopped at `stop`."""
    return format_time(stop + timedelta(seconds=vms.deps.settings.keep_stopped_seconds))


@pytest.mark.parametrize("failed", ["volume", "accepted", "started", "restart"])
def test_a_resume_that_fails_leaves_the_keep_time_as_it_was(
    world: World, monkeypatch: pytest.MonkeyPatch, failed: str
) -> None:
    """One minute before its end the disk starts again, and the handover fails after the local boot; from then on the
    hub is not reachable. The disk goes at the end the hub counts, not a whole keep time later; after a restart only
    once a list of the hub names that end again."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target, vm = await stopped(vms, reports)
        first, end = world.now, until_then(vms, world.now)
        world.now += timedelta(seconds=vms.deps.settings.keep_stopped_seconds - 60)
        reports.script["refused"] = [AWAY] * REPORT_TRIES
        if failed in ("accepted", "started"):
            reports.script[failed] = ["stopped"]
        else:

            async def closed(*_: Any, **_limit: Any) -> None:
                if failed == "restart":
                    await asyncio.Event().wait()
                raise WorkVmError("workvm_unavailable")

            monkeypatch.setattr(vms, "volume_ready", closed)
        resume = {**kept("placed", FIRST), "kept_until": end}
        if failed == "restart":
            target.follow([resume])
            async with asyncio.timeout(10):
                while (await row(vms, vm)).state != "running":
                    await asyncio.sleep(0.005)
            vms = WorkVms(world.deps(vms.deps.db))
            await vms.reconcile()
        else:
            await told(target, resume)
        assert [name for name, _ in world.calls].count("start") == 2
        found = await row(vms, vm)
        assert (found.state, found.stopped_at) == ("stopped", first)
        assert found.kept_until == parse_time(end)
        world.now += timedelta(seconds=59)
        assert await vms.idle_pass() == []
        world.now += timedelta(seconds=1)
        if failed == "restart":
            assert await vms.idle_pass() == []
            await told(carrier(vms, Reports()), {**resume, "state": "stopped"})
        assert await vms.idle_pass() == [vm.id]
        assert world.instances == {}

    world.run(body)


@pytest.mark.parametrize("resumed", [True, False], ids=["resume", "first-start"])
def test_a_vm_that_stopped_before_the_hub_refused_its_start_goes_by_the_time_of_the_hub(
    world: World, resumed: bool
) -> None:
    """The VM stops here while its report `started` is on the way, and the hub answers `stopped`: the time it names
    counts, for a resume the one of the stop before it."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        keep = timedelta(seconds=vms.deps.settings.keep_stopped_seconds)
        if resumed:
            target, _vm = await stopped(vms, reports)
            end = world.now + keep
            world.now = end - timedelta(seconds=60)
            listed = {**kept("placed", FIRST), "kept_until": format_time(end)}
        else:
            vms.reconciled = True
            target, listed = carrier(vms, reports), order()
            end = world.now + timedelta(seconds=10) + keep  # the hub hears `started` ten seconds from now
        reports.script["started"] = ["stopped"]
        post = reports.post

        async def stops_first(path: str, body: Any) -> Any:
            if body["event"] == "started":
                (vm,) = await records.live(vms.deps.db)
                assert await vms.stop(vm, reason="failed")
                world.now += timedelta(seconds=10)
            return await post(path, body)

        target.post = stops_first
        await told(target, listed)
        (vm,) = await records.live(vms.deps.db)
        assert (vm.state, vm.kept_until, target.kept) == ("stopped", end, {PLACEMENT})
        world.now = end - timedelta(seconds=1)
        assert await vms.idle_pass() == []
        world.now = end
        assert await vms.idle_pass() == [vm.id]
        assert world.instances == {}

    world.run(body)


def test_a_start_whose_end_was_not_confirmed_renews_no_keep_time(world: World) -> None:
    """The start failed and Lima could not end the VM; the slot pass finds it ended later."""

    async def body(vms: WorkVms) -> None:
        _target, vm = await stopped(vms, Reports())
        first = world.now
        await records.update(vms.deps.db, vm.id, state="stopping")
        world.now += timedelta(hours=1)
        assert await vms.slot_pass() == [vm.id]
        found = await row(vms, vm)
        assert (found.state, found.stopped_at) == ("stopped", first)

    world.run(body)


def test_the_disk_stays_as_long_as_the_hub_says(world: World) -> None:
    """The hub counted a resume whose answer was lost here, and its session stopped the VM again: the list names the
    later end. An earlier one, of a list made before, changes nothing."""

    async def body(vms: WorkVms) -> None:
        target, vm = await stopped(vms, Reports())
        first = world.now
        later, latest = first + timedelta(hours=1), first + timedelta(hours=3)
        for stop, counts in (
            (first - timedelta(hours=1), first),
            (later, later),
            (first, later),
            (latest, latest),
        ):
            await told(target, {**kept(attempt=FIRST), "kept_until": until_then(vms, stop)})
            assert (await row(vms, vm)).kept_until == parse_time(until_then(vms, counts))
        world.now = parse_time(until_then(vms, latest)) - timedelta(seconds=1)
        assert await vms.idle_pass() == []
        world.now += timedelta(seconds=1)
        assert await vms.idle_pass() == [vm.id]

    world.run(body)


def test_a_resume_with_a_later_time_that_fails_keeps_the_disk_until_then(world: World) -> None:
    """The order of the resume names the time as well: the start fails at once, and the disk goes at that time and not
    at the one this device heard before (Review 2 of #3629)."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target, vm = await stopped(vms, reports)
        later = world.now + timedelta(hours=1)
        world.exhausted.add(ORG)
        await told(target, {**kept("placed", FIRST), "kept_until": until_then(vms, later)})
        assert reports.life()[-1] == ("refused", "credit_exhausted")
        world.now = parse_time(until_then(vms, later)) - timedelta(seconds=1)
        assert await vms.idle_pass() == []
        world.now += timedelta(seconds=1)
        assert await vms.idle_pass() == [vm.id]

    world.run(body)


def test_a_kept_disk_is_no_room_a_start_takes_back(world: World) -> None:
    """The heartbeat's figure leaves it out, and it does not hold back the agent pool, which the hub ordered to yield:
    no start could drop it. Once its time is over it is the start's own room again."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        _target, vm = await stopped(vms, reports)
        end = reports.kept_until
        assert end is not None
        assert vm.disk_gib
        world.disk_free_gib = 200
        claimed: list[str] = []

        async def finish() -> None:
            """The claimed VM is deleted."""

        async def claim() -> Any:
            claimed.append("vm-pool")
            return finish

        vms.deps = dataclasses.replace(vms.deps, claim_agent_pool=claim)
        assert (await vms.disk_figures())["workvm_disk_reclaim_mib"] == 0
        assert await vms._yield_agent_pool([], 16, 1, 0)
        assert claimed == ["vm-pool"]
        world.now = end
        assert (await vms.disk_figures())["workvm_disk_reclaim_mib"] == vm.disk_gib * 1024
        assert not await vms._yield_agent_pool([], 16, 1, 0)
        assert claimed == ["vm-pool"]

    world.run(body)


def test_a_resume_that_is_worked_on_keeps_the_disk_past_its_time(world: World) -> None:
    """The hub gave the disk to the resume before the time was over: neither the age nor a lack of room takes it while
    the target waits to start it."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target, vm = await stopped(vms, reports)
        end = reports.kept_until
        assert end is not None
        vms.reconciled, vms.left = False, None
        target.follow([{**kept("placed", FIRST), "kept_until": format_time(end)}])
        world.now = end + timedelta(minutes=1)
        assert await vms.idle_pass() == []
        assert not await vms._drop_one_stopped()
        assert (await row(vms, vm)).state == "stopped"
        vms.reconciled = True
        await until(lambda: reports.life().count(("started", None)) == 2)
        assert [found.id for found in await records.live(vms.deps.db, "running")] == [vm.id]
        await told(target)
        await nothing_left(world, target, vm)

    world.run(body)


@pytest.mark.parametrize("state", ["stopped", "placed"])
def test_a_stopped_disk_outlives_a_restart_of_the_runner(world: World, state: str) -> None:
    """As a stopped VM of the device's own sessions. The new daemon judges it only once its work VMs are taken up."""

    async def body(vms: WorkVms) -> None:
        _former, vm = await stopped(vms, Reports())
        fresh = WorkVms(world.deps(vms.deps.db))
        reports = Reports()
        target = carrier(fresh, reports)
        target.follow([kept(state)])
        await asyncio.sleep(5 * target.pause)
        assert not target.tasks[PLACEMENT].done()
        assert reports.life() == []
        await fresh.reconcile()
        if state == "stopped":
            await over(target)
        else:
            await until(lambda: reports.life() == SERVED)
        assert (await row(fresh, vm)).state == ("stopped" if state == "stopped" else "running")
        assert "delete" not in {name for name, _ in world.calls}
        await told(target)
        await nothing_left(world, target, vm)

    world.run(body)


@pytest.mark.parametrize("confirmed", [True, False], ids=["stops-now", "still-runs"])
@pytest.mark.parametrize("left", ["stopping", "starting", "running"])
def test_a_stop_or_start_a_crash_cut_off_is_no_running_vm_for_the_next_attempt(
    world: World, left: str, confirmed: bool
) -> None:
    """The restart stops the VM that still runs, and its session resumed it meanwhile: it starts from its disk before
    it serves. While its end is not confirmed no restart after that takes it for one that served."""

    async def body(vms: WorkVms) -> None:
        _former, vm = await stopped(vms, Reports())
        await records.update(vms.deps.db, vm.id, state=left)
        world.instances[vm.lima_name] = "Running"
        world.fail = set() if confirmed else {"stop", "halt"}
        before = len(world.calls)
        fresh = WorkVms(world.deps(vms.deps.db))
        await fresh.reconcile()
        assert (await row(fresh, vm)).state == ("stopped" if confirmed else "running")
        if not confirmed:
            world.fail = set()
            fresh = WorkVms(world.deps(vms.deps.db))
            await fresh.reconcile()
            assert (await row(fresh, vm)).state == "stopped"
        assert list(world.instances.values()) == ["Stopped"]
        reports = Reports()
        target = carrier(fresh, reports)
        await runs_again(target, reports, times=1)
        assert ends_then_starts(world, before)
        assert attempts(reports, "started") == [FIRST]
        await told(target)
        await nothing_left(world, target, vm)

    world.run(body)


@pytest.mark.parametrize("cut", ["volume", "accepted", "started"])
def test_a_crash_after_the_boot_of_a_resume_keeps_the_disk(
    world: World, monkeypatch: pytest.MonkeyPatch, cut: str
) -> None:
    """The daemon ends right after the local boot: before the task volume is open, or before the hub answered
    `accepted` or `started`. The VM ran for nobody and the hub counts its disk as kept, so the next daemon stops it,
    and the same attempt starts it again."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        former, vm = await stopped(vms, reports)
        reached = asyncio.Event()
        post = reports.post

        async def hang(*_: Any, **_limit: Any) -> None:
            reached.set()
            await asyncio.Event().wait()

        async def unanswered(path: str, body: Any) -> Any:
            if body["event"] == cut:
                await hang()
            return await post(path, body)

        former.post = unanswered
        if cut == "volume":
            monkeypatch.setattr(vms, "volume_ready", hang)
        former.follow([kept("placed", FIRST)])
        await reached.wait()
        left = await row(vms, vm)
        assert (left.state, left.stopped_at is None) == ("running", False)
        assert list(world.instances.values()) == ["Running"]

        before = len(world.calls)
        fresh = WorkVms(world.deps(vms.deps.db))
        await fresh.reconcile()
        assert (await row(fresh, vm)).state == "stopped"
        assert list(world.instances.values()) == ["Stopped"]
        assert fresh.placed_left
        assert "delete" not in {name for name, _ in world.calls}
        again = Reports()
        target = carrier(fresh, again)
        await runs_again(target, again, times=1)
        assert ends_then_starts(world, before)
        assert (again.life(), attempts(again, "started")) == (SERVED, [FIRST])
        assert [found.id for found in await records.live(vms.deps.db, "running")] == [vm.id]
        await told(target)
        assert world.instances == {}

    world.run(body)


async def counted(vms: WorkVms, vm: WorkVm) -> None:
    """The hub counts the VM as running, and its row says so."""
    async with asyncio.timeout(10):
        while (await row(vms, vm)).stopped_at is not None:
            await asyncio.sleep(0.005)


def test_a_vm_the_hub_counts_as_running_again_goes_with_a_restart(world: World) -> None:
    """The resume is over with the hub's answer to `started`, so calls may have run in the VM from then on. A start of
    a call that failed and that the slot pass found running after all is no kept disk either."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target, vm = await stopped(vms, reports)
        await runs_again(target, reports)
        await counted(vms, vm)
        await records.update(vms.deps.db, vm.id, state="stopping", stopped_at=world.now)
        assert await vms.slot_pass() == [vm.id]
        assert (await row(vms, vm)).state == "running"
        await counted(vms, vm)
        again = at_the_hub()
        fresh = await restarted(world, target, again)
        await told(fresh, {**order("running"), "resumed_at": FIRST})
        assert again.life()[1:] == ENDED
        await nothing_left(world, fresh, vm)

    world.run(body)


def test_a_vm_that_stopped_before_the_hub_counted_it_is_kept_from_then_on(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its placement runs, so its keep time is that of a VM that stopped now, not that of the stop before the resume.
    A row that cannot be read is looked at again."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target, vm = await stopped(vms, reports)
        world.now += timedelta(hours=2)
        post, get, failures = reports.post, records.get, [RuntimeError("away")]

        async def stops_first(path: str, body: Any) -> Any:
            answer = await post(path, body)
            if body["event"] == "started":
                await records.update(vms.deps.db, vm.id, state="stopped")
                monkeypatch.setattr(records, "get", fails_once)
            return answer

        async def fails_once(db: Any, workvm_id: str) -> Any:
            if failures:
                raise failures.pop()
            return await get(db, workvm_id)

        target.post = stops_first
        await runs_again(target, reports)
        await until(lambda: not failures)
        async with asyncio.timeout(10):
            while (await row(vms, vm)).stopped_at != world.now:
                await asyncio.sleep(0.005)
        await told(target)

    world.run(body)


@pytest.mark.parametrize("state", ["stopped", "placed"])
def test_another_vm_a_restart_left_holds_no_kept_disk_back(world: World, state: str) -> None:
    """The reconciliation settled the placement's own VM and still tries another one of the daemon before it."""

    async def body(vms: WorkVms) -> None:
        _former, vm = await stopped(vms, Reports())
        fresh = WorkVms(world.deps(vms.deps.db))
        await fresh.reconcile()
        other = dataclasses.replace(vm, id="wvm-0000000f", placement=OTHER)
        fresh.left, fresh.reconciled = [other, vm], False
        reports = Reports()
        target = carrier(fresh, reports)
        target.follow([kept(state)])
        await asyncio.sleep(5 * target.pause)
        assert not target.tasks[PLACEMENT].done()
        assert reports.life() == []  # its own VM is not judged yet
        fresh.left = [other]
        if state == "stopped":
            await over(target)
        else:
            await until(lambda: reports.life() == SERVED)
        await told(target)
        await nothing_left(world, target, vm)

    world.run(body)


@pytest.mark.parametrize("listed", [kept("placed", FIRST), order("running")], ids=["resume", "running"])
@pytest.mark.parametrize("end", ["stopped", "withdrawn"])
def test_a_placement_that_ends_waits_for_no_reconciliation(world: World, end: str, listed: dict[str, Any]) -> None:
    """Stopped its disk stays for the next list, withdrawn it goes."""

    async def body(vms: WorkVms) -> None:
        _former, vm = await stopped(vms, Reports())
        fresh = WorkVms(world.deps(vms.deps.db))
        reports = Reports()
        target = carrier(fresh, reports)
        target.follow([listed])
        await until(lambda: PLACEMENT in target.asks)
        if end == "stopped":
            target._end(PLACEMENT, "stopped")
            await over(target)
            assert ((await row(fresh, vm)).state, target.kept, reports.life()) == ("stopped", {PLACEMENT}, [])
        await told(target)
        assert not fresh.reconciled
        assert reports.life() == ([] if end == "stopped" else [("ended", "withdrawn")])
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_resume_listed_while_the_disk_is_being_kept_starts_without_another_list(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        _former, vm = await stopped(vms, Reports())
        fresh = WorkVms(world.deps(vms.deps.db))
        reports = Reports()
        target = carrier(fresh, reports)
        target.follow([kept()])
        target.follow([kept("placed", FIRST)])
        await fresh.reconcile()
        await until(lambda: reports.life() == SERVED)
        assert attempts(reports, "started") == [FIRST]
        assert [found.id for found in await records.live(vms.deps.db, "running")] == [vm.id]
        await told(target)
        await nothing_left(world, target, vm)

    world.run(body)


@pytest.mark.parametrize("left", ["stopping", "starting"])
def test_a_stop_or_start_a_crash_cut_off_leaves_the_disk(world: World, left: str) -> None:
    async def body(vms: WorkVms) -> None:
        _former, vm = await stopped(vms, Reports())
        await records.update(vms.deps.db, vm.id, state=left)
        world.instances[vm.lima_name] = "Running"
        fresh = WorkVms(world.deps(vms.deps.db))
        await fresh.reconcile()
        reports = Reports()
        target = carrier(fresh, reports)
        await told(target, kept())
        assert (await row(fresh, vm)).state == "stopped"
        assert list(world.instances.values()) == ["Stopped"]
        assert reports.life() == []

    world.run(body)


def test_a_disk_the_hub_lists_no_more_goes_after_a_restart(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The placement ended while the runner was down, so the list is empty: the reconcile step judges what was left all
    the same, and a device without anything left builds no target. A desired state without the list judges nothing."""

    async def body(vms: WorkVms) -> None:
        _former, vm = await stopped(vms, Reports())
        fresh = WorkVms(world.deps(vms.deps.db))
        target, built = carrier(fresh, Reports()), []

        def build(context: Any) -> PlacedTarget:
            built.append(context)
            return target

        monkeypatch.setattr(reconcile, "existing", lambda _context: fresh)
        monkeypatch.setattr(reconcile, "placed_target_for", build)
        run = cast(Any, SimpleNamespace(desired={"work_placements": []}, context=SimpleNamespace()))
        await reconcile.placements_step(run)
        assert built == []
        await fresh.reconcile()
        assert fresh.placed_left
        await reconcile.placements_step(cast(Any, SimpleNamespace(desired={}, context=run.context)))
        assert built == []
        await reconcile.placements_step(run)
        assert len(built) == 1
        await over(target)
        assert await records.delete_reason(vms.deps.db, vm.id) == "placement_ended"
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_running_vm_goes_with_the_restart_of_the_runner_also_when_its_placement_is_named(world: World) -> None:
    """13-work-vm.md section 12.2d: which calls ran was known to the former daemon only. The restart stops the VM, and
    it goes once the hub confirmed the end of its placement; a hub that says nothing yet ends nothing."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        former = carrier(vms, reports)
        vm = await started(former, reports)
        assert (await row(vms, vm)).placement == PLACEMENT
        world.now += timedelta(seconds=30)
        again = at_the_hub(ending=[HubRefusal(401, "unauthorized")])
        target = await restarted(world, former, again)
        found = await row(target.workvms, vm)
        assert (found.state, found.stopped_at, found.last_used_at) == ("stopped", world.now, world.now)
        assert list(world.instances.values()) == ["Stopped"]
        await told(target, order("running"))
        assert (again.life()[1:], target.kept, target.over) == (ENDED[:1], {PLACEMENT}, {})
        assert list(world.instances.values()) == ["Stopped"]
        await told(target, order("running"))
        assert again.life()[1:] == [ENDED[0], *ENDED]
        await nothing_left(world, target, vm)

    world.run(body)


@pytest.mark.parametrize("listed", ["stopped", "placed", "running"])
def test_a_vm_the_hub_stopped_while_its_runner_was_away_keeps_its_disk(world: World, listed: str) -> None:
    """The VM still ran when the runner restarted. The list says that the hub stopped it, or that its session resumed it
    since; one from before the stop is no word on it, the hub's answer is."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        former = carrier(vms, reports)
        vm = await started(former, reports)
        again = at_the_hub()
        target = await restarted(world, former, again)
        if listed == "running":
            again.script["ending"] = ["stopped"]
        if listed != "placed":
            await told(target, order("running") if listed == "running" else kept())
            asked = ENDED[:1] if listed == "running" else []
            assert (again.life()[1:], target.kept) == (asked, {PLACEMENT})
            assert (await row(target.workvms, vm)).state == "stopped"
        await runs_again(target, again)
        assert "delete" not in {name for name, _ in world.calls}
        assert [found.id for found in await records.live(vms.deps.db, "running")] == [vm.id]
        await told(target)
        await nothing_left(world, target, vm)

    world.run(body)


@pytest.mark.parametrize("confirmed", [True, False], ids=["stops-now", "still-runs"])
def test_a_vm_neither_stopped_nor_ended_by_force_keeps_its_disk_over_a_restart(world: World, confirmed: bool) -> None:
    """The hub counts it as stopped, and Lima failed at both. The restart stops it, or the next list does."""

    async def body(vms: WorkVms) -> None:
        vms.reconciled = True
        reports = Reports()
        former = carrier(vms, reports)
        vm = await started(former, reports)
        world.fail = {"stop", "halt"}
        reports.script["alive"] = ["stopped"]
        await over(former)
        assert (await row(vms, vm)).state == "running"
        world.fail = set() if confirmed else {"stop", "halt"}
        target = await restarted(world, former, at_the_hub())
        assert (await row(target.workvms, vm)).state == ("stopped" if confirmed else "running")
        world.fail = set()
        await told(target, kept())
        assert ((await row(target.workvms, vm)).state, target.kept) == ("stopped", {PLACEMENT})
        assert list(world.instances.values()) == ["Stopped"]
        assert "delete" not in {name for name, _ in world.calls}

    world.run(body)


async def idle(world: World, vms: WorkVms) -> tuple[PlacedTarget, WorkVm]:
    """A placement whose VM its device stopped as an idle one, which the hub does not know."""
    reports = Reports()
    former = carrier(vms, reports)
    vm = await started(former, reports)
    world.now += timedelta(seconds=world.settings.idle_seconds + 1)
    assert await vms.idle_pass() == [vm.id]
    return former, vm


@pytest.mark.parametrize("cut", [False, True], ids=["stopped", "stop-cut-off"])
def test_an_idle_stop_keeps_the_disk_over_a_restart(world: World, cut: bool) -> None:
    """The hub still lists the placement `running`. The new daemon serves no call under the key of before, so it tells
    the hub that the VM is stopped, and the session resumes the same disk."""

    async def body(vms: WorkVms) -> None:
        former, vm = await idle(world, vms)
        if cut:
            await records.update(vms.deps.db, vm.id, state="stopping", stopped_at=None)
            world.instances[vm.lima_name] = "Running"
        again = at_the_hub()
        target = await restarted(world, former, again)
        await told(target, order("running"))
        assert again.life()[1:] == [("stopped", "restart")]
        assert ((await row(target.workvms, vm)).state, target.kept, target.over) == ("stopped", {PLACEMENT}, {})
        await runs_again(target, again)
        assert [found.id for found in await records.live(vms.deps.db, "running")] == [vm.id]
        assert "delete" not in {name for name, _ in world.calls}
        await told(target)
        await nothing_left(world, target, vm)

    world.run(body)


async def unended(world: World, vms: WorkVms, cause: str) -> tuple[PlacedTarget, Reports, WorkVm, dict[str, Any]]:
    """A VM that was stopped for its session before Lima could not end it any more, and the hub's list that says
    `running`: a resume the hub counted while its target heard a refusal, or an idle stop that a restart cut off."""
    if cause == "resume":
        reports = Reports()
        target, vm = await stopped(vms, reports)
        world.now += timedelta(hours=1)
        world.fail = {"stop", "halt"}
        reports.script["started"] = [AWAY, HubRefusal(401, "unauthorized")]
        reports.script["refused"] = [HubRefusal(400, "request_invalid")]  # a running VM is never refused
        await told(target, kept("placed", FIRST))
        reports.seen = [seen for seen in reports.seen if seen["event"] == "started"][:1]
        return target, reports, vm, {**order("running"), "resumed_at": FIRST}
    former, vm = await idle(world, vms)
    await records.update(vms.deps.db, vm.id, state="stopping", stopped_at=None)
    world.instances[vm.lima_name] = "Broken" if cause == "broken" else "Running"
    world.fail = {"stop", "halt"}
    world.fail_list = {vm.slot} if cause == "unlisted" else set()
    reports = at_the_hub()
    return await restarted(world, former, reports), reports, vm, order("running")


@pytest.mark.parametrize("end", ["confirmed", "keep-time", "withdrawn"])
@pytest.mark.parametrize("cause", ["resume", "stop-fails", "broken", "unlisted"])
def test_a_kept_disk_whose_vm_lima_cannot_end_stays(world: World, cause: str, end: str) -> None:
    """The hub lists the placement `running`. Neither `stopped` nor `ended` is reported while the VM may still run, and
    every list asks for its end again. It is over with the confirmed end, after the device's own keep time, or once the
    placement is listed no more."""

    async def body(vms: WorkVms) -> None:
        target, reports, vm, listed = await unended(world, vms, cause)
        left = await row(target.workvms, vm)
        assert left.stopped_at not in (None, left.last_used_at)
        for _ in range(2):
            asked = [name for name, _ in world.calls].count("halt")
            await told(target, listed)
            assert (reports.life()[1:], target.kept, target.over) == ([], {PLACEMENT}, {})
            assert (await row(target.workvms, vm)).state in ("running", "stopping")
            assert [name for name, _ in world.calls].count("halt") > asked
        assert reports.seen[-1]["event"] == "alive"  # the lease holds
        assert "delete" not in {name for name, _ in world.calls}
        if end == "confirmed":
            world.fail, world.fail_list = set(), set()
            await told(target, listed)
            assert reports.life()[1:] == [("stopped", "restart")]
            found = await row(target.workvms, vm)
            assert (found.state, found.stopped_at, target.kept) == ("stopped", left.stopped_at, {PLACEMENT})
            assert list(world.instances.values()) == ["Stopped"]
            await runs_again(target, reports, SECOND)
            assert [found.id for found in await records.live(vms.deps.db, "running")] == [vm.id]
        elif end == "keep-time":
            assert left.stopped_at is not None
            world.now = left.stopped_at + timedelta(seconds=vms.deps.settings.keep_stopped_seconds - 1)
            await told(target, listed)
            assert (reports.life()[1:], target.kept) == ([], {PLACEMENT})
            world.now += timedelta(seconds=1)
            await told(target, listed)
            assert reports.life()[1:] == ENDED
        await told(target)
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_vm_that_ran_at_the_restart_ends_also_when_its_slot_cannot_be_listed(world: World) -> None:
    """The restart is its last use, whatever Lima says: it is no kept disk, and its placement ends."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        former = carrier(vms, reports)
        vm = await started(former, reports)
        world.fail_list = {vm.slot}
        world.now += timedelta(seconds=30)
        again = at_the_hub()
        target = await restarted(world, former, again)
        found = await row(target.workvms, vm)
        assert (found.state, found.stopped_at, found.last_used_at) == ("running", world.now, world.now)
        await told(target, order("running"))
        assert again.life()[1:] == ENDED
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_placement_withdrawn_during_the_report_of_its_stop_leaves_nothing(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        former, vm = await idle(world, vms)
        again = at_the_hub()
        target = await restarted(world, former, again)
        post = again.post

        async def withdrawn(path: str, body: Any) -> Any:
            if body["event"] == "stopped":
                target.follow([])
            return await post(path, body)

        target.post = withdrawn
        await told(target, order("running"))
        assert again.life()[1:] == [("stopped", "restart"), ("ended", "withdrawn")]
        await nothing_left(world, target, vm)

    world.run(body)


@pytest.mark.parametrize(
    "silence",
    [[AWAY] * REPORT_TRIES, [HubRefusal(403, "forbidden")], [HubRefusal(400, "request_invalid")], [RuntimeError("x")]],
    ids=["away", "refused", "older-hub", "unexpected"],
)
def test_a_disk_the_hub_did_not_judge_waits_for_the_next_list(world: World, silence: list[Exception]) -> None:
    async def body(vms: WorkVms) -> None:
        former, vm = await idle(world, vms)
        again = at_the_hub(stopped=silence)
        target = await restarted(world, former, again)
        await told(target, order("running"))
        asked = len(again.life())
        assert ((await row(target.workvms, vm)).state, target.kept, target.over) == ("stopped", {PLACEMENT}, {})
        await told(target, order("running"))
        assert again.life()[asked:] == [("stopped", "restart")]
        assert target.kept == {PLACEMENT}
        await told(target)
        await nothing_left(world, target, vm)

    world.run(body)


def test_without_the_hub_a_restart_deletes_nothing(world: World) -> None:
    """The hub counts the placement as running, or as stopped or resumed since, and named no time: neither the device's
    own keep time nor its room ends the disk before the hub was asked."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        former = carrier(vms, reports)
        vm = await started(former, reports)
        world.now += timedelta(seconds=30)
        again = at_the_hub(ending=[AWAY] * REPORT_TRIES)
        target = await restarted(world, former, again)
        world.now += timedelta(seconds=2 * vms.deps.settings.keep_stopped_seconds)
        for _ in range(2):  # before the first list, and after one whose question got no answer
            assert await target.workvms.idle_pass() == []
            assert not await target.workvms._drop_one_stopped()
            assert list(world.instances.values()) == ["Stopped"]
            await told(target, order("running"))
        assert again.life()[1:] == [ENDED[0]] * REPORT_TRIES + ENDED
        await nothing_left(world, target, vm)

    world.run(body)


@pytest.mark.parametrize("left", ["running", "stopped"])
def test_a_time_an_older_runner_left_in_the_row_deletes_nothing(world: World, left: str) -> None:
    """After a rollback a runner of before the column resumed the disk and left the time of the stop before it in the
    row. That time is over when the runner is updated again: neither the age nor a lack of room takes the disk before
    the first list, nor after a list whose question got no answer."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        former, vm = await stopped(vms, reports)
        stale = (await row(vms, vm)).kept_until
        assert stale is not None
        former.report_seconds = 60.0  # no renewal clears the time again: that runner knows no such column
        await runs_again(former, reports)
        await counted(vms, vm)
        world.now = stale + timedelta(minutes=1)
        if left == "stopped":
            assert await vms.idle_pass() == [vm.id]
        await records.update(vms.deps.db, vm.id, kept_until=stale)

        event = "ending" if left == "running" else "stopped"
        again = at_the_hub(**{event: [AWAY] * REPORT_TRIES})
        target = await restarted(world, former, again)
        assert (await row(target.workvms, vm)).kept_until == (None if left == "running" else stale)
        for _ in range(2):
            assert await target.workvms.idle_pass() == []
            assert not await target.workvms._drop_one_stopped()
            assert list(world.instances.values()) == ["Stopped"]
            await told(target, {**order("running"), "resumed_at": FIRST})
        if left == "running":
            assert again.life()[1:] == [ENDED[0]] * REPORT_TRIES + ENDED
        else:
            assert again.life()[1:] == [("stopped", "restart")] * (REPORT_TRIES + 1)
            assert (await row(target.workvms, vm)).kept_until == again.kept_until
            assert await target.workvms.idle_pass() == []
            await told(target)
        await nothing_left(world, target, vm)

    world.run(body)


async def out_of_reach(world: World, vms: WorkVms, vm: WorkVm, retired: frozenset[int] = frozenset()) -> None:
    """The VM lies in a slot the next daemon does not have."""
    await records.update(vms.deps.db, vm.id, slot=1)
    world.slot_of[vm.lima_name] = 1
    world.settings = dataclasses.replace(world.settings, slots=1, retired=retired)


async def short_of_its_slot(world: World, vms: WorkVms, ran: bool, reports: Reports) -> tuple[PlacedTarget, WorkVm]:
    """A placement whose VM ran, or was stopped by its session, when the runner restarts with one slot fewer: the VM
    lies in the slot the new daemon cannot act as."""
    before = Reports()
    if ran:
        vms.reconciled = True
        former = carrier(vms, before)
        vm = await started(former, before)
    else:
        former, vm = await stopped(vms, before)
    await out_of_reach(world, vms, vm)
    return await restarted(world, former, reports), vm


@pytest.mark.parametrize("end", ["slot-returns", "hub-ends"])
@pytest.mark.parametrize("ran", [True, False], ids=["ran", "stopped"])
def test_a_disk_in_a_slot_the_device_lost_goes_only_with_the_word_of_the_hub(world: World, ran: bool, end: str) -> None:
    """The slot was not retired, so the disk is there and only out of reach: the restart, the guard of the boundary and
    a refused resume leave it, and the hub never hears that it is gone. A daemon that has the slot again resumes it, or
    deletes it when the hub ended the placement meanwhile."""

    async def body(vms: WorkVms) -> None:
        whole, again = world.settings, at_the_hub(ending=["stopped"])
        target, vm = await short_of_its_slot(world, vms, ran, again)
        state, before = "stopping" if ran else "stopped", len(world.calls)
        assert (await row(target.workvms, vm)).state == state
        world.boundary = False
        await target.workvms.guard_pass()
        world.boundary = True
        await told(target, order("running") if ran else kept())
        assert again.life()[1:] == (ENDED[:1] if ran else [])
        await told(target, kept("placed", FIRST))
        assert again.life()[-1] == ("refused", "workvm_unavailable")
        found = await row(target.workvms, vm)
        assert (found.state, found.kept_until is None) == (state, False)
        assert (target.kept, target.over) == ({PLACEMENT}, {})
        assert [slot for _, slot in world.calls[before:] if slot == 1] == []  # Lima of that account is never asked

        if end == "hub-ends":
            await told(target)
            assert (await row(target.workvms, vm)).state == "deleting"
            assert vm.lima_name in world.instances
            world.settings = whole
            back = WorkVms(world.deps(vms.deps.db))
            await back.reconcile()
            assert world.instances == {}
            assert await records.live(vms.deps.db) == []
            return
        world.settings = whole
        later = at_the_hub()
        target = await restarted(world, target, later)
        assert (await row(target.workvms, vm)).state == "stopped"
        assert list(world.instances.values()) == ["Stopped"]
        assert "delete" not in {name for name, _ in world.calls}
        await runs_again(target, later, SECOND)
        assert [found.id for found in await records.live(vms.deps.db, "running")] == [vm.id]
        await told(target)
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_disk_in_a_retired_slot_is_gone(world: World) -> None:
    """`workvm install` ended that account, so the disk is no longer the device's: the hub hears it at once."""

    async def body(vms: WorkVms) -> None:
        _former, vm = await stopped(vms, Reports())
        await out_of_reach(world, vms, vm, frozenset({1}))
        fresh, again = WorkVms(world.deps(vms.deps.db)), Reports()
        await fresh.reconcile()
        assert await records.live(vms.deps.db) == []
        await told(carrier(fresh, again), kept())
        assert again.life() == [("ended", "disk_gone")]

    world.run(body)


@pytest.mark.parametrize("resumed", [False, True], ids=["stop", "stop-and-resume"])
def test_an_answer_of_before_a_stop_that_comes_late_deletes_no_disk(world: World, resumed: bool) -> None:
    """Review 2 of #3629: the runner restarted, and the hub accepts the stop of the source, and its resume, while the
    answer `running` to a report from before them is on its way. That answer deletes nothing: only the one to `ending`
    is a word on the end, and the hub gives it after the stop here. The resume starts the disk."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        former = carrier(vms, reports)
        vm = await started(former, reports)
        world.now += timedelta(seconds=30)
        again = at_the_hub()
        target = await restarted(world, former, again)
        accepted: list[str] = []
        post = again.post

        def stops() -> None:
            if not accepted:
                accepted.append("stop")
                if resumed:
                    target.follow([kept("placed", FIRST)])

        async def overtaken(path: str, body: Any) -> Any:
            if body["event"] == "ending":
                stops()
                again.script["ending"] = ["stopped"]
            answer = await post(path, body)
            if body["event"] == "alive":
                stops()  # the hub answered before it and accepts it before the answer arrives
            return answer

        target.post = overtaken
        target.follow([order("running")])
        if resumed:
            await until(lambda: again.life().count(("started", None)) == 2)
            assert attempts(again, "started") == [None, FIRST]
        else:
            await over(target)
            assert (await row(target.workvms, vm)).kept_until == again.kept_until
        assert "delete" not in {name for name, _ in world.calls}
        assert [found.id for found in await records.live(vms.deps.db)] == [vm.id]
        assert ("ended", "restart") not in again.life()
        await told(target)
        await nothing_left(world, target, vm)

    world.run(body)


def test_the_disk_outlives_the_keep_time_of_the_device_while_its_stop_is_reported(world: World) -> None:
    """Review 2 of #3629: the VM was idle and stopped here for almost its whole keep time when the runner restarts. The
    hub acknowledges `stopped` and counts its time from then on: the idle passes during the report and before the next
    list delete nothing, nor does a lack of room, also over another restart. At the hub's time the disk goes."""

    async def body(vms: WorkVms) -> None:
        former, vm = await idle(world, vms)
        again = at_the_hub()
        target = await restarted(world, former, again)
        keep = timedelta(seconds=vms.deps.settings.keep_stopped_seconds)
        stop = (await row(target.workvms, vm)).stopped_at
        assert stop is not None
        world.now = stop + keep - timedelta(seconds=1)
        post = again.post

        async def expires(path: str, body: Any) -> Any:
            answer = await post(path, body)
            if body["event"] == "stopped":
                world.now += timedelta(seconds=2)
                assert await target.workvms.idle_pass() == []
            return answer

        target.post = expires
        await told(target, order("running"))
        assert again.life()[1:] == [("stopped", "restart")]
        end = again.kept_until
        assert end is not None
        assert world.now < end
        fresh = WorkVms(world.deps(vms.deps.db))
        await fresh.reconcile()
        for daemon in (target.workvms, fresh):
            assert (await row(daemon, vm)).kept_until == end
            assert await daemon.idle_pass() == []
            assert not await daemon._drop_one_stopped()
        world.now = end - timedelta(seconds=1)
        assert await fresh.idle_pass() == []
        world.now = end
        assert await fresh.idle_pass() == []  # it followed no list yet
        await told(carrier(fresh, at_the_hub()), {**kept(), "kept_until": format_time(end)})
        assert await fresh.idle_pass() == [vm.id]
        assert world.instances == {}

    world.run(body)


def test_a_closed_task_ends_no_kept_disk_before_the_hub(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        target, vm = await stopped(vms, Reports())
        assert await vms.close_task(vm.task_id) == []
        assert (await row(vms, vm)).state == "stopped"
        await told(target)
        await nothing_left(world, target, vm)

    world.run(body)


def test_an_older_list_changes_nothing_after_a_resume(world: World) -> None:
    """A list made before the resume names the attempt before it: its time and its state say nothing any more."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target, vm = await stopped(vms, reports)
        reports.script["accepted"] = ["stopped"]
        await told(target, kept("placed", SECOND))
        seen, before = len(reports.seen), await row(vms, vm)
        for older in (kept(attempt=FIRST), kept(), order("running")):
            await told(target, older)
        assert (len(reports.seen), await row(vms, vm)) == (seen, before)
        assert target.attempts == {PLACEMENT: SECOND}

    world.run(body)


@pytest.mark.parametrize("answer", ["stopped", "ended", "away"])
def test_an_idle_vm_of_a_running_placement_goes_only_with_the_word_of_the_hub(world: World, answer: str) -> None:
    """Its device kept it stopped for the whole keep time. The source may have stopped it just then: the disk stays."""

    async def body(vms: WorkVms) -> None:
        vms.reconciled = True
        script: list[str | Exception] = [AWAY] * REPORT_TRIES if answer == "away" else [answer]
        reports = Reports(ending=script)
        target = carrier(vms, reports)
        vm = await started(target, reports)
        world.now += timedelta(seconds=world.settings.idle_seconds + 1)
        assert await vms.idle_pass() == [vm.id]
        world.now += timedelta(seconds=vms.deps.settings.keep_stopped_seconds)
        assert await vms.idle_pass() == []
        await over(target)
        if answer == "stopped":
            assert reports.life() == [*SERVED, ("ending", "idle")]
            found = await row(vms, vm)
            assert (found.state, found.kept_until, target.kept) == ("stopped", reports.kept_until, {PLACEMENT})
            await told(target)
        else:
            asked = REPORT_TRIES + 1 if answer == "away" else 1
            assert reports.life() == [*SERVED, *[("ending", "idle")] * asked, ("ended", "idle")]
        await nothing_left(world, target, vm)

    world.run(body)


@pytest.mark.parametrize("end", ["withdrawn", "begins"])
def test_what_is_left_of_a_start_that_never_served_goes(world: World, end: str) -> None:
    """The former daemon ended before the hub heard `started`: the hub says so, and the placement begins anew with a new
    VM. One withdrawn before the old VM was judged leaves nothing either."""

    async def body(vms: WorkVms) -> None:
        reached = asyncio.Event()

        async def hang(*_: Any) -> Any:
            reached.set()
            await asyncio.Event().wait()

        former = carrier(vms, Reports())
        former.post = hang
        former.report_seconds = 60.0
        former.follow([order()])
        await reached.wait()
        (left,) = await records.live(vms.deps.db)
        again = Reports(ending=["accepted"])
        target = await restarted(world, former, again)
        assert (await row(target.workvms, left)).state == "stopped"
        if end == "withdrawn":
            target.workvms.reconciled, target.workvms.left = False, None
            target.follow([order("accepted")])
            await until(lambda: PLACEMENT in target.asks)
        else:
            target.follow([order("accepted")])
            await until(lambda: again.life() == [ENDED[0], *SERVED])
            assert await records.delete_reason(vms.deps.db, left.id) == "restart"
            (made,) = await records.live(vms.deps.db)
            assert (made.id != left.id, made.placement) == (True, PLACEMENT)
        await told(target)
        assert again.life()[-1] == ("ended", "withdrawn")
        await nothing_left(world, target, left)

    world.run(body)


@pytest.mark.parametrize("answer", ["stopped", "running", "ended", "away"])
def test_what_is_left_of_a_start_the_hub_does_not_call_unstarted_stays(world: World, answer: str) -> None:
    """The list is from before the former daemon's `started`: the VM may have served, so its disk goes only when the
    hub says that the placement ended."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        former = carrier(vms, reports)
        vm = await started(former, reports)
        script: list[str | Exception] = [AWAY] * REPORT_TRIES if answer == "away" else [answer]
        # the hub counted the VM as running, and a running VM is never refused
        again = at_the_hub(ending=script, refused=[HubRefusal(400, "request_invalid")])
        target = await restarted(world, former, again)
        await told(target, order("accepted"))
        if answer != "ended":
            assert ((await row(target.workvms, vm)).state, target.kept) == ("stopped", {PLACEMENT})
            assert target.over == {}
            assert await target.workvms.idle_pass() == []
            assert "delete" not in {name for name, _ in world.calls}
            await told(target)
        await nothing_left(world, target, vm)
        assert [name for name, _ in world.calls].count("clone") == 1

    world.run(body)


@pytest.mark.parametrize("event", ["accepted", "started"])
@pytest.mark.parametrize(
    "failure",
    [HubRefusal(401, "unauthorized"), HubRefusal(403, "forbidden"), RuntimeError("secret")],
    ids=["401", "403", "unexpected"],
)
def test_a_refused_report_of_a_resume_leaves_the_disk(world: World, event: str, failure: Exception) -> None:
    """It says nothing about the placement: the VM stops, and a later attempt starts the same disk."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target, vm = await stopped(vms, reports)
        reports.script[event] = [failure]
        await told(target, kept("placed", FIRST))
        tried = SERVED[: 1 + (event == "started")]
        assert reports.life()[2:] == [*tried, ("refused", "failed")]
        assert ((await row(vms, vm)).state, target.kept, target.over) == ("stopped", {PLACEMENT}, {})
        assert (target.begun, target.owned) == (set(), {})
        await runs_again(target, reports, SECOND, times=1 + len(tried))
        assert [found.id for found in await records.live(vms.deps.db, "running")] == [vm.id]
        assert "delete" not in {name for name, _ in world.calls}
        await told(target)
        await nothing_left(world, target, vm)

    world.run(body)
    assert not any("secret" in line for line in world.logs)


@pytest.mark.parametrize(
    "script",
    [{"started": [AWAY, HubRefusal(401, "unauthorized")]}, {"accepted": ["running"]}],
    ids=["answer-lost", "already-counted"],
)
def test_a_resume_only_the_hub_counted_keeps_its_disk(world: World, script: dict[str, list[str | Exception]]) -> None:
    """The hub lists it `running`, and this device gave it up: it tells the hub that the VM is stopped."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target, vm = await stopped(vms, reports)
        world.now += timedelta(hours=1)
        reports.script.update(script)
        reports.script["refused"] = [HubRefusal(400, "request_invalid")]  # a running VM is never refused
        await told(target, kept("placed", FIRST))
        await told(target, {**order("running"), "resumed_at": FIRST})
        assert reports.life()[-2:] == [("refused", "failed"), ("stopped", "restart")]
        assert attempts(reports, "stopped") == [FIRST]
        assert ((await row(vms, vm)).state, target.kept, target.over) == ("stopped", {PLACEMENT}, {})

    world.run(body)


@pytest.mark.parametrize("event", ["accepted", "started"])
@pytest.mark.parametrize(
    ("end", "reason"),
    [(HubRefusal(404, "not_found"), "gone"), ("cancelled", "cancelled"), ("lost", "lost")],
    ids=["unknown", "cancelled", "lost"],
)
def test_a_real_end_during_a_resume_ends_the_disk(world: World, event: str, end: str | Exception, reason: str) -> None:
    async def body(vms: WorkVms) -> None:
        reports = Reports()
        target, vm = await stopped(vms, reports)
        reports.script[event] = [end]
        await told(target, kept("placed", FIRST))
        assert reports.life()[-1] == ("ended", reason)
        assert target.kept == set()
        await nothing_left(world, target, vm)

    world.run(body)
