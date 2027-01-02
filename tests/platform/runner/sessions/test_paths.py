"""U-RUN-sessions: every start path of 05-runner.md section 6.1 step 1 with the real `VmManager` of VM-02.

Lima is the fake of `vm/guests.py` whose instances run real guest control processes (GST-01): the VM manager
clones, starts, assigns and restarts them, and step 2 of the start asks the real guest for its health. The session
calls of steps 4-5 (`POST /v1/sessions`, credential) go to the fake guest, because the guest's session sandbox needs
Linux (covered by the integration run on the runner device).
"""

from __future__ import annotations

import asyncio
from types import TracebackType
from typing import Any

import pytest

from agent_runner.guestlink.client import GuestClient, Health
from agent_runner.prompts.resume import Resumer
from agent_runner.sessions.service import SessionService
from agent_runner.sessions.start import Starter
from agent_runner.vm import records as vm_records
from agent_runner.vm.lifecycle import UNHEALTHY_LIMIT, VmManager
from agent_runner.vm.records import VmRow

from ..reconcile.rig import Rig, standard_world
from .kit import OTHER_VM, FakeGuest, deciding, desired, kit, wire


class Composite:
    """Health from the real guest, every session call from the fake one."""

    def __init__(self, real: GuestClient, fake: FakeGuest) -> None:
        self.real = real
        self.fake = fake

    async def __aenter__(self) -> Composite:
        return self

    async def __aexit__(
        self, kind: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        await self.real.aclose()

    async def health(self, *, timeout: float | None = None) -> Health:
        return await self.real.health(timeout=timeout)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.fake, name)


class PathVms:
    def __init__(self, manager: VmManager, fake: FakeGuest) -> None:
        self.manager = manager
        self.fake = fake

    async def ensure_vm(self, org_id: str, wg_id: str, **order: Any) -> VmRow:
        return await self.manager.ensure_vm(org_id, wg_id, **order)

    def arrived(self, session_id: str) -> None:
        self.manager.arrived(session_id)

    async def client(self, row: VmRow) -> Any:
        return Composite(await self.manager.client(row), self.fake)

    async def touch(self, vm_id: str) -> None:
        await self.manager.touch(vm_id)

    async def wait_reconciled(self) -> None:
        await self.manager.wait_reconciled()

    def handles_unhealthy(self, vm_id: str) -> bool:
        return self.manager.handles_unhealthy(vm_id)


def run(rig: Rig, harness: Any, body: Any) -> None:
    async def main() -> None:
        async with rig.env(standard_world()) as env:
            harness.add_golden()
            manager = VmManager(harness.env(env.pool))
            await manager.reconcile()
            found = await kit(env)
            found.session_env.vms = PathVms(manager, found.guest)
            await body(env, found, manager, Starter(found.session_env))

    asyncio.run(main())


def test_a_new_vm_beside_the_pool_then_the_running_path(rig: Rig, harness: Any) -> None:
    """A warm VM has an ID of the device's own, so no order names it: the session's VM is made under its ordered ID."""

    async def body(env: Any, found: Any, manager: VmManager, starter: Starter) -> None:
        await manager.refill()
        first = await starter.start(desired(1))
        # once red in a loaded series, not reproduced since (FIX-01): the VM log and the runner log name the cause
        assert (first.started, first.path) == (True, "clone"), (harness.logs, found.env.log())
        second = await starter.start(desired(2))
        assert (second.started, second.path) == (True, "running")
        local = await found.stored(desired(1).session_id)
        assert local.vm_id == (await found.stored(desired(2).session_id)).vm_id
        transitions = await found.of_kind("session_transition")
        assert transitions[2]["agent_version"] == "2.1.330"

    run(rig, harness, body)


def test_clone_path_with_an_empty_pool(rig: Rig, harness: Any) -> None:
    async def body(env: Any, found: Any, manager: VmManager, starter: Starter) -> None:
        report = await starter.start(desired(1))
        assert (report.started, report.path) == (True, "clone")
        assert [argv[0] for argv, _ in harness.fake.calls].count("clone") == 1

    run(rig, harness, body)


def test_restart_path_for_a_stopped_vm_also_on_an_older_golden(rig: Rig, harness: Any) -> None:
    async def body(env: Any, found: Any, manager: VmManager, starter: Starter) -> None:
        first = await starter.start(desired(1))
        assert first.path == "clone"
        vm_id = (await found.stored(desired(1).session_id)).vm_id
        assert vm_id is not None
        await manager.stop_vm(vm_id)
        again = await starter.start(desired(2))
        assert (again.started, again.path) == (True, "restart")
        assert (await found.stored(desired(2).session_id)).vm_id == vm_id
        # a newer golden: the named VM is started as it is; the golden switch replaces it in its own pass
        await manager.stop_vm(vm_id)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'stopped' WHERE vm_id = %s", (vm_id,))
        harness.add_golden("g2", minute=5)
        older = await starter.start(desired(3))
        assert (older.started, older.path) == (True, "restart")
        assert (await found.stored(desired(3).session_id)).vm_id == vm_id

    run(rig, harness, body)


def wired(found: Any, manager: VmManager, env: Any) -> SessionService:
    """The session service with the callbacks the daemon gives the VM manager (`sessions.service.service_for`)."""
    service = SessionService(found.session_env, sleep=env.clock.sleep)
    manager.on_unreachable = service.vm_unreachable
    manager.on_lost = service.vm_lost
    return service


def lose(harness: Any, row: VmRow) -> None:
    """The instance is moved away outside the runner: its guest stops answering, Lima knows it no more."""
    harness.fake.farm.halt(row.lima_name)
    harness.fake.instances.pop(row.lima_name)


async def state_of(env: Any, session_id: str) -> str:
    async with env.pool.connection() as conn:
        cursor = await conn.execute("SELECT state FROM runner.session WHERE id = %s", (session_id,))
        row = await cursor.fetchone()
    assert row is not None
    return str(row[0])


def test_a_missing_instance_found_by_the_probe_lets_the_sessions_continue(rig: Rig, harness: Any) -> None:
    """HOT-38 (review): the health probe finds the instance gone - the real `vm_lost` of the session area suspends
    the idle and working main sessions, leaves the suspended one alone and fails only the one still starting; the VM
    is deleted and rebuilt, no `guest_unreachable` for a session that can continue."""

    async def body(env: Any, found: Any, manager: VmManager, starter: Starter) -> None:
        wired(found, manager, env)
        for n in (1, 2, 3, 4):
            assert (await starter.start(desired(n))).started
        ids = [desired(n).session_id for n in (1, 2, 3, 4)]
        vm_id = (await found.stored(ids[0])).vm_id
        assert vm_id is not None
        assert {(await found.stored(sid)).vm_id for sid in ids} == {vm_id}
        async with env.pool.connection() as conn:
            for sid, state in zip(ids[:3], ("suspended", "idle", "working"), strict=True):
                await conn.execute("UPDATE runner.session SET state = %s WHERE id = %s", (state, sid))
        row = await vm_records.get(env.pool, vm_id)
        assert row is not None
        lose(harness, row)
        for _ in range(UNHEALTHY_LIMIT * 2):
            await manager.health_pass()
        assert [await state_of(env, sid) for sid in ids] == ["suspended", "suspended", "suspended", "failed"]
        assert ((await vm_records.get(env.pool, vm_id)) or row).state == "deleted"
        assert [name for name, _ in harness.logs].count("vm.instance_missing") == 1
        assert "vm.unhealthy_restart" not in [name for name, _ in harness.logs]  # never restarted, never looped
        assert len(await manager.rebuild_pass()) == 1

    run(rig, harness, body)


def test_a_guest_that_answers_no_more_restarts_the_vm_and_fails_no_suspended_session(rig: Rig, harness: Any) -> None:
    """2027-01-01: the health probe fails while Lima still knows the instance - the real `vm_unreachable` of the
    session area leaves the suspended session alone and fails the idle one, the working one and the one still
    starting; the VM is stopped and started again, never deleted, and the real `Resumer` continues the suspended
    session on that same VM."""

    async def body(env: Any, found: Any, manager: VmManager, starter: Starter) -> None:
        wired(found, manager, env)
        for n in (1, 2, 3, 4):
            assert (await starter.start(desired(n))).started
        ids = [desired(n).session_id for n in (1, 2, 3, 4)]
        vm_id = (await found.stored(ids[0])).vm_id
        assert vm_id is not None
        assert {(await found.stored(sid)).vm_id for sid in ids} == {vm_id}
        async with env.pool.connection() as conn:
            for sid, state in zip(ids[:3], ("suspended", "idle", "working"), strict=True):
                await conn.execute("UPDATE runner.session SET state = %s WHERE id = %s", (state, sid))
        rested = len(await found.transitions(ids[0]))
        row = await vm_records.get(env.pool, vm_id)
        assert row is not None
        harness.fake.farm.halt(row.lima_name)  # the guest stops answering; Lima still knows the instance
        for _ in range(UNHEALTHY_LIMIT):
            await manager.health_pass()
        assert [await state_of(env, sid) for sid in ids] == ["suspended", "failed", "failed", "failed"]
        assert len(await found.transitions(ids[0])) == rested  # nothing was reported of the suspended session
        for sid in ids[1:]:
            assert (await found.transitions(sid))[-1] == ("failed", "guest_unreachable")
        again = await vm_records.get(env.pool, vm_id)
        assert again is not None
        assert again.state == "running"
        names = [name for name, _ in harness.logs]
        assert names.count("vm.unhealthy_restart") == 1
        assert "vm.instance_missing" not in names
        # the hub lists the suspended session with its access order: the resume provisions that order
        found.session_env.desired = deciding({"sessions": [wire(desired(1, state="suspended"))]})
        outcome = await Resumer(found.session_env).resume(await found.stored(ids[0]))
        assert outcome == "resumed"
        resumed = await found.stored(ids[0])
        assert (resumed.vm_id, resumed.state) == (vm_id, "resuming")

    run(rig, harness, body)


def resumed_after_the_report(manager: VmManager, env: Any, sids: list[str]) -> None:
    """The sessions `sids` work right after the next report of the VM, before it is stopped."""
    report = manager.on_unreachable
    waiting = list(sids)

    async def on_unreachable(row: VmRow) -> None:
        await report(row)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'working' WHERE id = ANY(%s)", (waiting,))
        waiting.clear()

    manager.on_unreachable = on_unreachable


@pytest.mark.parametrize("resumed", ["before the report", "after the report"])
def test_a_vm_left_stopped_after_a_second_failure_leaves_no_turn_waiting(rig: Rig, harness: Any, resumed: str) -> None:
    """The guest fails its probes again after the one restart, so the VM stays stopped and no guest reports anything of
    its sessions any more: the two sessions that run have failed (the hub repeats a turn), also a main session and a
    child that were still suspended when the failure was reported and ran before the VM was stopped. The suspended
    main session and the suspended child are as they were, and the child's next instruction starts the stopped VM
    again, where both are resumed."""

    async def body(env: Any, found: Any, manager: VmManager, starter: Starter) -> None:
        wired(found, manager, env)
        for n in (1, 2, 3, 4):
            assert (await starter.start(desired(n))).started
        ids = [desired(n).session_id for n in (1, 2, 3, 4)]
        vm_id = (await found.stored(ids[0])).vm_id
        assert vm_id is not None
        assert {(await found.stored(sid)).vm_id for sid in ids} == {vm_id}
        row = await vm_records.get(env.pool, vm_id)
        assert row is not None
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'suspended' WHERE id = ANY(%s)", (ids,))
            await conn.execute("UPDATE runner.session SET depth = 1, parent_id = %s WHERE id = %s", (ids[0], ids[3]))

        async def fails() -> None:
            harness.fake.farm.halt(row.lima_name)
            for _ in range(UNHEALTHY_LIMIT):
                await manager.health_pass()

        await fails()
        assert [await state_of(env, sid) for sid in ids] == ["suspended"] * 4
        assert ((await vm_records.get(env.pool, vm_id)) or row).state == "running"  # restarted once
        # two of them are resumed on the VM that runs again, before or while its second failure is handled
        if resumed == "before the report":
            async with env.pool.connection() as conn:
                for sid, state in zip(ids[1:3], ("idle", "working"), strict=True):
                    await conn.execute("UPDATE runner.session SET state = %s WHERE id = %s", (state, sid))
        else:
            async with env.pool.connection() as conn:
                await conn.execute(
                    "UPDATE runner.session SET depth = 1, parent_id = %s WHERE id = %s", (ids[0], ids[2])
                )
            resumed_after_the_report(manager, env, ids[1:3])
        before = {sid: len(await found.transitions(sid)) for sid in ids}
        await fails()
        stopped = await vm_records.get(env.pool, vm_id)
        assert stopped is not None
        assert stopped.state == "stopped"
        assert ("vm.unhealthy_stopped", {"vm_id": vm_id}) in harness.logs
        assert [name for name, _ in harness.logs].count("vm.unhealthy_restart") == 1
        assert [await state_of(env, sid) for sid in ids] == ["suspended", "failed", "failed", "suspended"]
        for rested in (ids[0], ids[3]):
            assert len(await found.transitions(rested)) == before[rested]
        for ran in ids[1:3]:
            assert (await found.transitions(ran))[before[ran] :] == [("failed", "guest_unreachable")]
        # the hub lists the suspended sessions with their access orders: the resume provisions that order
        child = desired(4, state="suspended", depth=1, parent_session_id=ids[0])
        found.session_env.desired = deciding({"sessions": [wire(desired(1, state="suspended")), wire(child)]})
        resumer = Resumer(found.session_env)
        assert await resumer.resume(await found.stored(ids[3])) == "resumed"
        assert ((await vm_records.get(env.pool, vm_id)) or stopped).state == "running"
        assert await resumer.resume(await found.stored(ids[0])) == "resumed"
        for sid in (ids[0], ids[3]):
            assert (await found.stored(sid)).vm_id == vm_id

    run(rig, harness, body)


def test_a_suspended_child_of_a_vm_set_aside_ends_at_its_next_instruction(rig: Rig, harness: Any) -> None:
    """The restart after the failed probes does not come up, so the VM is set aside (HOT-34) and never started again:
    the suspended child, whose conversation exists only there, is left as it is and ends `vm_set_aside` when its next
    instruction resumes it on the VM the hub still names, instead of waiting for that VM. A main session and a child
    resumed after the failure was reported and before the VM was stopped fail `guest_unreachable`: no guest reports
    their end."""

    async def body(env: Any, found: Any, manager: VmManager, starter: Starter) -> None:
        wired(found, manager, env)
        for n in (1, 2, 3):
            assert (await starter.start(desired(n))).started
        ids = [desired(n).session_id for n in (1, 2, 3)]
        sid = ids[0]
        vm_id = (await found.stored(sid)).vm_id
        assert vm_id is not None
        assert {(await found.stored(other)).vm_id for other in ids} == {vm_id}
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'suspended' WHERE id = ANY(%s)", (ids,))
            await conn.execute("UPDATE runner.session SET depth = 1 WHERE id = ANY(%s)", ([sid, ids[2]],))
        row = await vm_records.get(env.pool, vm_id)
        assert row is not None
        resumed_after_the_report(manager, env, ids[1:])
        harness.fake.farm.halt(row.lima_name)
        harness.fake.dead.add(row.lima_name)  # its guest never answers again
        for _ in range(UNHEALTHY_LIMIT):
            await manager.health_pass()
        assert ((await vm_records.get(env.pool, vm_id)) or row).state == "stopped"
        assert await vm_records.is_broken(env.pool, vm_id)
        assert [await state_of(env, other) for other in ids] == ["suspended", "failed", "failed"]
        for ran in ids[1:]:
            assert (await found.transitions(ran))[-1] == ("failed", "guest_unreachable")
        found.session_env.desired = deciding({"sessions": [wire(desired(1, state="suspended", depth=1))]})
        assert await Resumer(found.session_env).resume(await found.stored(sid)) == "vm_set_aside"
        assert (await found.transitions(sid))[-1] == ("failed", "vm_set_aside")

    run(rig, harness, body)


@pytest.mark.parametrize("case", ["reconcile", "instance lost"])
def test_nobody_suspends_a_session_that_runs_while_its_unhealthy_vm_is_handled(
    rig: Rig, harness: Any, case: str
) -> None:
    """A main session and a child resumed after the first report of the failed probes fail `guest_unreachable`, also
    when a reconcile looks for the sessions of stopped VMs between the stop and the second report, or when the
    instance goes before the stop: suspended, their accepted prompt would stay unanswered. The session still suspended
    stays, and after the handling a reconcile suspends what runs in the stopped VM as before."""

    async def body(env: Any, found: Any, manager: VmManager, starter: Starter) -> None:
        service = wired(found, manager, env)
        for n in (1, 2, 3):
            assert (await starter.start(desired(n))).started
        ids = [desired(n).session_id for n in (1, 2, 3)]
        vm_id = (await found.stored(ids[0])).vm_id
        assert vm_id is not None
        assert {(await found.stored(sid)).vm_id for sid in ids} == {vm_id}
        row = await vm_records.get(env.pool, vm_id)
        assert row is not None
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'suspended' WHERE id = ANY(%s)", (ids,))
            await conn.execute("UPDATE runner.session SET depth = 1, parent_id = %s WHERE id = %s", (ids[0], ids[2]))
        seen: list[str] = []

        async def on_unreachable(reported: VmRow) -> None:
            seen.append(reported.state)
            if reported.state == "stopped":
                await service.vms_stopped()  # the reconcile's last step, before the second report
            await service.vm_unreachable(reported)
            if len(seen) == 1:
                async with env.pool.connection() as conn:
                    for sid, state in zip(ids[1:], ("working", "idle"), strict=True):
                        await conn.execute("UPDATE runner.session SET state = %s WHERE id = %s", (state, sid))
                if case == "instance lost":
                    harness.fake.instances.pop(row.lima_name)

        manager.on_unreachable = on_unreachable
        manager._recovered.add(vm_id)  # it was restarted once already: it stays stopped now
        harness.fake.farm.halt(row.lima_name)
        for _ in range(UNHEALTHY_LIMIT):
            await manager.health_pass()
        lost = case == "instance lost"
        assert seen == (["running"] if lost else ["running", "stopped"])
        assert ((await vm_records.get(env.pool, vm_id)) or row).state == ("deleted" if lost else "stopped")
        assert [await state_of(env, sid) for sid in ids] == ["suspended", "failed", "failed"]
        for sid in ids[1:]:
            assert (await found.transitions(sid))[-1] == ("failed", "guest_unreachable")
        if not lost:
            async with env.pool.connection() as conn:
                await conn.execute("UPDATE runner.session SET state = 'working' WHERE id = %s", (ids[0],))
            assert await service.vms_stopped() == 1
            assert (await found.transitions(ids[0]))[-1] == ("suspended", "device_restart")

    run(rig, harness, body)


def test_a_resume_whose_stopped_vm_lost_its_instance_tells_the_hub(rig: Rig, harness: Any) -> None:
    """HOT-38, rule E-110: `_restart` finds the instance of the named VM gone. The row is deleted and the resume fails
    with that fact; no other VM is made for it here. A new VM the hub names then is made, and the session continues
    there (from its checkpoint; this one has none: the reported emergency path)."""

    async def body(env: Any, found: Any, manager: VmManager, starter: Starter) -> None:
        wired(found, manager, env)
        assert (await starter.start(desired(1))).started
        sid = desired(1).session_id
        old = (await found.stored(sid)).vm_id
        assert old is not None
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'suspended' WHERE id = %s", (sid,))
        await manager.stop_vm(old)
        row = await vm_records.get(env.pool, old)
        assert row is not None
        harness.fake.instances.pop(row.lima_name)  # moved aside while the VM was stopped
        # the hub lists the suspended session with its access order: the resume provisions that order
        found.session_env.desired = deciding({"sessions": [wire(desired(1, state="suspended"))]})
        clones = [argv[0] for argv, _ in harness.fake.calls].count("clone")
        assert await Resumer(found.session_env).resume(await found.stored(sid)) == "vm_start_failed"
        assert [argv[0] for argv, _ in harness.fake.calls].count("clone") == clones
        assert ((await vm_records.get(env.pool, old)) or row).state == "deleted"
        # the hub's next decision for a session still suspended: a new VM
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET state = 'suspended', ended_at = NULL WHERE id = %s", (sid,))
        found.session_env.desired = deciding({"sessions": [wire(desired(1, state="suspended", vm=OTHER_VM))]})
        assert await Resumer(found.session_env).resume(await found.stored(sid)) == "resumed"
        moved = await found.stored(sid)
        assert (moved.vm_id, moved.state) == (OTHER_VM.id, "resuming")
        assert ("vm.instance_missing", {"vm_id": old, "lima_name": row.lima_name}) in harness.logs

    run(rig, harness, body)


def test_unhealthy_guest_after_the_vm_fails_with_guest_unreachable(rig: Rig, harness: Any) -> None:
    async def body(env: Any, found: Any, manager: VmManager, starter: Starter) -> None:
        first = await starter.start(desired(1))
        assert first.started
        # the guest dies while the VM row still says running: step 2 cannot reach it
        for name in list(harness.fake.farm.services):
            harness.fake.farm.halt(name)
        report = await starter.start(desired(2))
        assert (report.started, report.reason, report.path) == (False, "guest_unreachable", "running")

    run(rig, harness, body)
