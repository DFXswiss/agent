"""A work VM that has done its work is deleted completely (ADR-5898 step 3, rule E-112): after the end of its agent, a
release and the idle time of the hub no instance, disk, slot, scratch file or live row is left; a VM an older runner
left stopped goes after the start of this one; and a deletion that fails is counted, logged and repeated until it is
done. Over the kit's fake Lima with real PostgreSQL; the VMs of a placement are in `test_placed_vm.py` and
`test_placed_stopped_target.py`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import timedelta
from pathlib import Path

import pytest

from agent_runner.workvm import records
from agent_runner.workvm.manager import WorkVms
from agent_runner.workvm.records import WorkVm

from .kit import World, session

NONE = {"work_vms_stopped": 0, "work_vms_stopped_bytes": 0}
GIB = 1024**3


@pytest.fixture
def world(migrated_dsn: str, tmp_path: Path) -> World:
    return World(dsn=migrated_dsn, tmp=tmp_path)


async def obtained(vms: WorkVms, scope: str) -> WorkVm:
    """A running VM of the scope, which holds a slot."""
    if scope == "browser":
        vm = await vms.obtain(session(), scope="browser", cpus=1)
    else:
        await vms.request(session(), {"cpus": 1, "scope": scope})
        (vm,) = await records.live(vms.deps.db)
    assert vm.state == "running"
    assert await records.used_slots(vms.deps.db) == {vm.slot}
    return vm


async def nothing_left(world: World, vms: WorkVms) -> None:
    assert world.instances == {}
    assert await records.live(vms.deps.db) == []
    assert await records.used_slots(vms.deps.db) == set()
    assert list(world.tmp.iterdir()) == []
    state = await vms.slot_state()
    assert (state.held, state.stopped) == (0, 0)
    assert await vms.stopped_figures() == NONE


async def ends(world: World, vms: WorkVms, vm: WorkVm, end: str) -> None:
    if end == "agent-ended":
        await vms.session_ended(session())
    elif end == "released":
        await vms.release(session(), {"scope": vm.scope})
    else:
        world.now += timedelta(seconds=world.settings.idle_seconds)
        await vms.idle_pass()


@pytest.mark.parametrize("scope", ["task", "session"])
@pytest.mark.parametrize(
    ("end", "reason"), [("agent-ended", "session_ended"), ("released", "released"), ("idle", "idle")]
)
def test_each_end_leaves_nothing_of_the_work_vm(world: World, end: str, reason: str, scope: str) -> None:
    async def body(vms: WorkVms) -> None:
        vm = await obtained(vms, scope)
        await ends(world, vms, vm, end)
        assert await records.delete_reason(vms.deps.db, vm.id) == reason
        await nothing_left(world, vms)
        again = await vms.request(session(), {"cpus": 1, "scope": scope})  # the next command gets a fresh one
        assert (again["created"], again["workvm_id"] != vm.id) == (True, True)

    world.run(body)


@pytest.mark.parametrize("state", ["stopped", "stopping"])
@pytest.mark.parametrize("scope", ["task", "session", "browser"])
def test_a_vm_an_older_runner_left_stopped_is_gone_after_the_start(world: World, scope: str, state: str) -> None:
    """The runner starts and finds a stopped VM of a session and a task its store does not know."""

    async def body(vms: WorkVms) -> None:
        vm = await obtained(vms, scope)
        assert await vms.stop(vm, reason="idle")
        await records.update(vms.deps.db, vm.id, state=state)
        assert list(world.instances.values()) == ["Stopped"]
        fresh = WorkVms(world.deps(vms.deps.db))
        await fresh.reconcile()
        assert fresh.reconciled
        await fresh.idle_pass()
        await nothing_left(world, fresh)

    world.run(body)


@pytest.mark.parametrize("end", ["agent-ended", "released", "idle", "start-of-the-runner"])
def test_a_deletion_that_fails_is_counted_and_repeated_until_it_is_done(world: World, end: str) -> None:
    """Its disk is still there, so the device counts the VM as left over, in the metric and in the heartbeat's
    capacity (the alert `agent-runner-workvm-stopped`); the log names every failure, and the sweep deletes it."""

    async def body(vms: WorkVms) -> None:
        vm = await obtained(vms, "task")
        if end == "start-of-the-runner":
            assert await vms.stop(vm, reason="idle")
            vms = WorkVms(world.deps(vms.deps.db))
            await vms.reconcile()
        world.fail = {"delete"}
        await ends(world, vms, vm, end)
        for failures in (1, 2):
            (left,) = await records.live(vms.deps.db)
            assert (left.id, left.state, list(world.instances)) == (vm.id, "deleting", [vm.lima_name])
            failed = f"runner.workvm delete_failed workvm_id={vm.id} "
            assert sum(line.startswith(failed) for line in world.logs) == failures
            assert (await vms.slot_state()).stopped == 1
            assert await vms.stopped_figures() == {
                "work_vms_stopped": 1,
                "work_vms_stopped_bytes": vm.disk_gib * GIB,
            }
            if failures == 1:
                assert await vms.sweep() == 0
        world.fail = set()
        assert await vms.sweep() == 1
        await nothing_left(world, vms)

    world.run(body)


def test_a_deletion_under_way_is_not_counted_and_the_held_bytes_are_the_measured_ones(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        vm = await obtained(vms, "task")
        assert await vms.stopped_figures() == NONE  # it works
        await records.update(vms.deps.db, vm.id, state="deleting")
        async with vms._lock(vm.id):
            assert await vms._left_over() == []
        assert [left.id for left in await vms._left_over()] == [vm.id]

        async def measured(found: Sequence[WorkVm]) -> Mapping[str, int | None]:
            return dict.fromkeys([left.id for left in found], 7)

        vms.deps.allocated = measured
        assert await vms.stopped_figures() == {"work_vms_stopped": 1, "work_vms_stopped_bytes": 7}

    world.run(body)
