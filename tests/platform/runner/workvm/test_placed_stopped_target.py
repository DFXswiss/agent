"""The device a placed work VM runs on keeps the disk of a stopped one and starts it again from it (ML-18,
`agent_runner.workvm.placed_target`, "A stop keeps the disk"), over the kit's fake Lima with real PostgreSQL.

The hub's side is `Reports` of `test_placed_vm.py`; an order with `kept_until` is one of a kept disk. The session's side
is `test_placed_stopped_source.py`.
"""

from __future__ import annotations

import asyncio
import dataclasses
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.workvm import reconcile, records
from agent_runner.workvm.manager import WorkVms
from agent_runner.workvm.placed_target import PlacedTarget
from agent_runner.workvm.records import WorkVm

from .kit import World
from .test_placed_vm import OTHER, Reports, carrier, nothing_left, order, over, started, until, world
from .test_remote_calls_stream import ORG, PLACEMENT

__all__ = ["world"]

SERVED = [("accepted", None), ("started", None)]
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
        assert await vms.delete(vm, reason="idle")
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
        assert await vms.delete(vm, reason="idle")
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
        await told(target, order("running"))
        assert reports.life() == SERVED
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


def test_the_disk_goes_after_the_keep_time_of_the_device_without_the_hub(world: World) -> None:
    """The keep time begins at the hub's stop, also for a VM that was idle and stopped long before."""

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
        assert (await row(vms, vm)).stopped_at == world.now
        world.now += timedelta(seconds=vms.deps.settings.keep_stopped_seconds - 1)
        assert await vms.idle_pass() == []
        world.now += timedelta(seconds=2)
        assert await vms.idle_pass() == [vm.id]
        assert world.instances == {}
        await told(target, kept())
        assert reports.life()[-1] == ("ended", "disk_gone")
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


@pytest.mark.parametrize("left", ["stopping", "starting"])
def test_a_stop_or_start_a_crash_cut_off_is_no_running_vm_for_the_next_attempt(world: World, left: str) -> None:
    """The restart takes the VM up as running, and its session resumed it meanwhile: it stops before it serves."""

    async def body(vms: WorkVms) -> None:
        _former, vm = await stopped(vms, Reports())
        await records.update(vms.deps.db, vm.id, state=left)
        world.instances[vm.lima_name] = "Running"
        fresh = WorkVms(world.deps(vms.deps.db))
        await fresh.reconcile()
        assert (await row(fresh, vm)).state == "running"
        reports, before = Reports(), len(world.calls)
        target = carrier(fresh, reports)
        await runs_again(target, reports, times=1)
        assert ends_then_starts(world, before)
        assert attempts(reports, "started") == [FIRST]
        await told(target)
        await nothing_left(world, target, vm)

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


@pytest.mark.parametrize("end", ["stopped", "withdrawn"])
def test_a_placement_that_ends_waits_for_no_reconciliation(world: World, end: str) -> None:
    """Stopped its disk stays for the next list, withdrawn it goes."""

    async def body(vms: WorkVms) -> None:
        _former, vm = await stopped(vms, Reports())
        fresh = WorkVms(world.deps(vms.deps.db))
        reports = Reports()
        target = carrier(fresh, reports)
        target.follow([kept("placed", FIRST)])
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
    """The placement ended while the runner was down, so the list is empty or missing: the reconcile step judges what
    was left all the same, and a device without anything left builds no target."""

    async def body(vms: WorkVms) -> None:
        _former, vm = await stopped(vms, Reports())
        fresh = WorkVms(world.deps(vms.deps.db))
        target, built = carrier(fresh, Reports()), []

        def build(context: Any) -> PlacedTarget:
            built.append(context)
            return target

        monkeypatch.setattr(reconcile, "existing", lambda _context: fresh)
        monkeypatch.setattr(reconcile, "placed_target_for", build)
        run = cast(Any, SimpleNamespace(desired={}, context=SimpleNamespace()))
        await reconcile.placements_step(run)
        assert built == []
        await fresh.reconcile()
        assert fresh.placed_left
        await reconcile.placements_step(run)
        assert len(built) == 1
        await over(target)
        assert await records.delete_reason(vms.deps.db, vm.id) == "placement_ended"
        await nothing_left(world, target, vm)

    world.run(body)


def test_a_running_vm_goes_with_the_restart_of_the_runner_also_when_its_placement_is_named(world: World) -> None:
    """13-work-vm.md section 12.2d: which calls ran was known to the former daemon only."""

    async def body(vms: WorkVms) -> None:
        reports = Reports()
        vm = await started(carrier(vms, reports), reports)
        assert (await row(vms, vm)).placement == PLACEMENT
        fresh = WorkVms(world.deps(vms.deps.db))
        await fresh.reconcile()
        assert await records.delete_reason(vms.deps.db, vm.id) == "restart"
        assert not fresh.placed_left

    world.run(body)
    assert world.instances == {}
