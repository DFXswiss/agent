"""U-HUB-scheduler (rule E-113, ADR-5880): the hub names the VM of every session it places, and the next one when that
VM goes away. A device only carries it out."""

from __future__ import annotations

import secrets
from collections import Counter
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.agents.combinations import CLAUDE_CODE
from agent_hub.agents.combinations import CODEX as CODEX_PROGRAM
from agent_hub.scheduler import jobs, occupancy, sessionroom, sessionvms, vmnames
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.scheduler.test_capacity_refusal import refuse
from tests.platform.hub.scheduler.test_sessionvms import FOUR_GIB, ROOMY, report, vm_with
from tests.platform.hub.tasks.support import CODEX, Desk, hints


def alone(desk: Desk) -> Actor:
    """The one device, with room for new VMs."""
    desk.offline(desk.scene.other_device)
    device = desk.scene.device
    report(desk, device, ROOMY)
    return device


def name_of(desk: Desk, session: str) -> str | None:
    [(found,)] = desk.rows("SELECT named_vm_id FROM hub.session WHERE id = %s", session)
    return None if found is None else str(found)


def ask(desk: Desk, device: Actor, program: str = CLAUDE_CODE, **options: Any) -> vmnames.Named:
    options.setdefault("task_id", new_id())
    with desk.hub.pool.connection() as connection:
        return vmnames.name(connection, desk.wg, device.id, program, desk.hub.clock(), **options)


def exists(desk: Desk, vm: str) -> bool:
    return bool(desk.rows("SELECT 1 FROM hub.vm WHERE id = %s", vm))


def follow(desk: Desk, session: str) -> str | None:
    with desk.hub.pool.connection() as connection, connection.transaction():
        occupancy.lock(connection)
        return vmnames.follow(connection, session, desk.hub.clock())


def per_task(desk: Desk) -> None:
    desk.execute(
        "INSERT INTO hub.wg_vm_policy (wg_id, vm_per_task, set_by, set_at) VALUES (%s, true, %s, %s)",
        desk.wg,
        desk.scene.writer.id,
        desk.hub.clock(),
    )


def test_a_session_that_joins_a_running_vm_is_named_that_vm(desk: Desk) -> None:
    device = desk.scene.device
    vm = vm_with(desk, device)
    _task, session = desk.started()
    assert name_of(desk, session) == vm
    assert desk.rows("SELECT join_vm_id FROM hub.session WHERE id = %s", session) == [(vm,)]
    assert ask(desk, device) == vmnames.Named(vm, vm)


def test_sessions_that_wait_for_a_new_vm_share_its_name_until_it_is_full(desk: Desk) -> None:
    """The hub makes the ID, so as many sessions as a new VM takes wait for the same one; the next gets another, and a
    session of the other program never shares it."""
    alone(desk)
    most = sessionroom.burst(4, 8192)
    names = [name_of(desk, desk.started()[1]) for _ in range(most + 1)]
    assert len(set(names[:most])) == 1
    assert names[most] not in names[:most]
    assert all(name is not None and not exists(desk, name) for name in names)
    other = name_of(desk, desk.started(program=CODEX)[1])
    assert other not in names


def test_a_new_vm_nobody_made_in_time_is_named_for_no_further_session(desk: Desk) -> None:
    device = alone(desk)
    first = name_of(desk, desk.started()[1])
    assert ask(desk, device).vm_id == first
    desk.hub.clock.advance(sessionvms.AWAIT.total_seconds())
    assert ask(desk, device).vm_id != first


def test_a_stopped_vm_of_the_program_is_named_before_a_new_one(desk: Desk) -> None:
    device = alone(desk)
    stopped = desk.vm(device, "stopped")
    assert ask(desk, device) == vmnames.Named(stopped)
    # of another size, or with a suspended session of the other program: a new one
    desk.execute("UPDATE hub.vm SET cpus = 2 WHERE id = %s", stopped)
    assert ask(desk, device).vm_id != stopped
    desk.execute("UPDATE hub.vm SET cpus = 4, upgrade = '{}'::jsonb WHERE id = %s", stopped)
    assert ask(desk, device).vm_id != stopped  # a newer image is there: it is not started again
    desk.execute("UPDATE hub.vm SET upgrade = NULL WHERE id = %s", stopped)
    _task, session = desk.started(program=CODEX)
    assert name_of(desk, session) == stopped
    desk.execute("UPDATE hub.session SET vm_id = %s, state = 'suspended' WHERE id = %s", stopped, session)
    assert ask(desk, device).vm_id != stopped
    assert ask(desk, device, CODEX_PROGRAM) == vmnames.Named(stopped)


def test_a_vm_its_device_could_not_use_is_not_named_again_for_a_while(desk: Desk) -> None:
    """The device only reports that the VM did not take the session; the next attempt is named another one."""
    device = alone(desk)
    stopped = desk.vm(device, "stopped")
    _task, session = desk.started()
    assert name_of(desk, session) == stopped
    refuse(desk, session)
    assert ask(desk, device).vm_id != stopped
    desk.hub.clock.advance(sessionvms.REFUSED_FOR.total_seconds() + 1)
    assert ask(desk, device).vm_id == stopped


def test_a_draining_vm_is_named_only_where_the_device_holds_no_new_one(desk: Desk) -> None:
    device = desk.scene.device
    vm = vm_with(desk, device)
    desk.execute("UPDATE hub.vm SET upgrade = '{}'::jsonb WHERE id = %s", vm)
    assert not exists(desk, ask(desk, device).vm_id)
    report(desk, device, FOUR_GIB)
    assert ask(desk, device) == vmnames.Named(vm)  # booked as before: it joins nothing
    desk.execute("DELETE FROM hub.wg_device WHERE device_id = %s", device.id)
    assert ask(desk, device).vm_id != vm  # a device that is no candidate any more


def test_every_task_of_a_test_workgroup_has_a_vm_of_its_own(desk: Desk) -> None:
    device = alone(desk)
    per_task(desk)
    task, session = desk.started()
    first = name_of(desk, session)
    assert first is not None
    assert ask(desk, device).vm_id != first
    assert ask(desk, device, task_id=task) == vmnames.Named(first)
    vm = desk.vm(device, "running")
    desk.execute("UPDATE hub.session SET vm_id = %s, state = 'working' WHERE id = %s", vm, session)
    assert ask(desk, device, task_id=task) == vmnames.Named(vm)
    assert ask(desk, device, task_id=task, parent_vm=vm) == vmnames.Named(vm, vm)
    assert ask(desk, device).vm_id != vm


def test_a_device_without_a_class_shares_no_new_vm(desk: Desk) -> None:
    """Without a class the size of a new VM is not known, so nothing says how many sessions it takes."""
    device = alone(desk)
    first = name_of(desk, desk.started()[1])
    desk.execute("UPDATE hub.device SET vm_class = NULL WHERE id = %s", device.id)
    assert ask(desk, device).vm_id != first


def test_the_id_of_a_new_vm_was_never_used(desk: Desk, monkeypatch: Any) -> None:
    """Neither by a VM nor as the name of an open session, and not by another placement that runs at the same time."""
    alone(desk)
    named = str(name_of(desk, desk.started()[1]))
    used = desk.vm(desk.scene.device, "deleted")
    drawn = iter([used.removeprefix("vm-"), named.removeprefix("vm-"), "0123abcd", "0123abcd", "89abcdef"])
    monkeypatch.setattr(secrets, "token_hex", lambda _size: next(drawn))
    with desk.hub.pool.connection() as one, one.transaction(), desk.hub.pool.connection() as other:
        assert vmnames.new_id(one) == "vm-0123abcd"
        assert vmnames.new_id(other) == "vm-89abcdef"


def test_the_order_names_an_existing_vm_or_the_size_of_a_new_one() -> None:
    size = vmnames.sized(4, "M6", None)
    assert size == {"cpus": 4, "memory_mib": 8192, "disk_gib": 60}
    assert vmnames.order("vm-0a1b2c3d", True, size) == {"id": "vm-0a1b2c3d", "create": None}
    assert vmnames.order("vm-0a1b2c3d", False, size) == {
        "id": "vm-0a1b2c3d",
        "create": {**size, "image": vmnames.IMAGE},
    }
    assert vmnames.order("vm-0a1b2c3d", True, None) == {"id": "vm-0a1b2c3d", "create": None}
    assert vmnames.order("vm-0a1b2c3d", False, vmnames.sized(4, None, None)) is None
    assert vmnames.order(None, False, size) is None


# --- a VM that went away ---


MOST = sessionroom.burst(4, 8192)
"""The sessions a new VM of the workgroup's size takes."""


def rest(desk: Desk, vm: str, *sessions: str) -> None:
    """The sessions rest suspended on the VM the hub named for them."""
    desk.execute(
        "UPDATE hub.session SET vm_id = %s, named_vm_id = %s, join_vm_id = NULL, state = 'suspended', placed_at = %s"
        " WHERE id = ANY(%s::uuid[])",
        vm,
        vm,
        desk.hub.clock() - timedelta(hours=1),
        list(sessions),
    )


def made(desk: Desk, device: Actor, vm: str | None, state: str) -> None:
    """The device made the VM the hub named."""
    desk.execute("UPDATE hub.vm SET id = %s WHERE id = %s", vm, desk.vm(device, state))


def retire(desk: Desk, vm: str, successor: str | None = None) -> None:
    desk.execute("UPDATE hub.vm SET state = 'deleted', replaced_by = %s WHERE id = %s", successor, vm)


def test_the_sessions_of_a_deleted_vm_are_named_the_next_one(desk: Desk, published: MemoryPublisher) -> None:
    """One VM for both of one program, another for the other program; the device is woken once."""
    device = alone(desk)
    sessions = [desk.started()[1] for _ in range(2)]
    other = desk.started(program=CODEX)[1]
    vm = desk.vm(device, "running")
    rest(desk, vm, *sessions, other)
    assert vmnames.follow_all(desk.hub.app.state.hub) == 0
    retire(desk, vm)
    published.clear()
    assert vmnames.follow_all(desk.hub.app.state.hub) == 3
    named = {name_of(desk, session) for session in sessions}
    assert len(named) == 1
    assert named.isdisjoint({None, vm})
    assert name_of(desk, other) not in {None, vm, *named}
    assert len(hints(published, device, "reconcile")) == 1
    assert vmnames.follow_all(desk.hub.app.state.hub) == 0
    assert follow(desk, other) is None
    assert len(hints(published, device, "reconcile")) == 1


def test_the_next_vm_is_named_within_its_room_and_later_placements_count_it(desk: Desk) -> None:
    device = alone(desk)
    sessions = [desk.started()[1] for _ in range(MOST + 1)]
    gone = desk.vm(device, "deleted")
    rest(desk, gone, *sessions)
    assert vmnames.follow_all(desk.hub.app.state.hub) == MOST + 1
    counts = Counter(name_of(desk, session) for session in sessions)
    assert sorted(counts.values()) == [1, MOST]
    assert gone not in counts
    full, single = (vm for vm, _count in counts.most_common())
    assert ask(desk, device) == vmnames.Named(str(single))
    assert full != single


def test_sessions_that_follow_to_a_running_vm_take_its_room_once_they_work_again(desk: Desk) -> None:
    """A resting one takes none for an ordinary placement, as on the VM it rests on, and gives the VM its program."""
    device = alone(desk)
    sessions = [desk.started()[1] for _ in range(MOST + 1)]
    gone, vm = desk.vm(device, "deleted"), desk.vm(device, "running")
    rest(desk, gone, *sessions)
    assert vmnames.follow_all(desk.hub.app.state.hub) == MOST + 1
    assert sorted(Counter(name_of(desk, session) == vm for session in sessions).items()) == [(False, 1), (True, MOST)]
    assert ask(desk, device) == vmnames.Named(vm, vm)
    assert ask(desk, device, CODEX_PROGRAM).vm_id != vm
    desk.execute("UPDATE hub.session SET state = 'resuming' WHERE id = ANY(%s::uuid[])", sessions)
    assert ask(desk, device).vm_id != vm


@pytest.mark.parametrize("state", ["running", "stopped", "assigning"])
def test_the_sessions_of_a_switched_vm_follow_to_its_successor_within_its_room(desk: Desk, state: str) -> None:
    device = alone(desk)
    sessions = [desk.started()[1] for _ in range(MOST + 1)]
    old, new = desk.vm(device, "running"), desk.vm(device, state)
    rest(desk, old, *sessions)
    desk.execute("UPDATE hub.vm SET replaced_by = %s WHERE id = %s", new, old)  # replaced, and still there
    assert vmnames.follow_all(desk.hub.app.state.hub) == MOST + 1
    counts = Counter(name_of(desk, session) for session in sessions)
    assert counts[new] == MOST
    assert counts[old] == 0
    assert len(counts) == 2


def test_a_successor_the_device_could_not_use_or_of_the_other_program_is_not_named(desk: Desk) -> None:
    device = alone(desk)
    _task, session = desk.started()
    old = desk.full_vm(device)
    rest(desk, old, session)
    new = desk.vm(device, "stopped")
    _task, second = desk.started()
    assert name_of(desk, second) == new
    refuse(desk, second)
    retire(desk, old, new)
    assert follow(desk, session) == device.id
    assert name_of(desk, session) not in (None, old, new)
    other = desk.started(program=CODEX)[1]
    taken, held = desk.vm(device, "running"), desk.vm(device, "assigning")
    rest(desk, held, other)
    rest(desk, taken, session)
    retire(desk, taken, held)
    assert follow(desk, session) == device.id
    assert name_of(desk, session) not in (None, taken, held)


@pytest.mark.parametrize("foreign", ["device", "workgroup"])
def test_a_successor_of_another_device_or_workgroup_is_never_named(desk: Desk, foreign: str) -> None:
    device = alone(desk)
    _task, session = desk.started()
    old = desk.vm(device, "running")
    rest(desk, old, session)
    elsewhere = (desk.scene.other_device, None) if foreign == "device" else (device, new_id())
    new = desk.vm(elsewhere[0], "running", elsewhere[1])
    retire(desk, old, new)
    assert follow(desk, session) == device.id
    assert name_of(desk, session) not in (None, old, new)


@pytest.mark.parametrize("foreign", ["device", "workgroup"])
def test_a_named_vm_that_turns_out_to_be_foreign_is_named_no_longer(desk: Desk, foreign: str) -> None:
    """Another device reported a VM under the ID the hub made for this one's: nobody shares it, and the session gets
    another one, also when the foreign VM names a successor."""
    device = alone(desk)
    _task, session = desk.started()
    first = name_of(desk, session)
    elsewhere = (desk.scene.other_device, None) if foreign == "device" else (device, new_id())
    there = desk.vm(elsewhere[0], "running", elsewhere[1])
    desk.execute("UPDATE hub.vm SET id = %s WHERE id = %s", first, there)
    assert ask(desk, device).vm_id != first
    desk.execute("UPDATE hub.vm SET replaced_by = %s WHERE id = %s", desk.vm(elsewhere[0], "stopped"), first)
    assert follow(desk, session) == device.id
    assert name_of(desk, session) not in (None, first)


def test_a_pending_session_is_named_another_vm_than_its_own_deleted_one(desk: Desk) -> None:
    """Also a second one that waits for the same VM, and the one a session was to join."""
    device = alone(desk)
    (_, first), (_, second) = desk.started(), desk.started()
    own = name_of(desk, first)
    assert name_of(desk, second) == own
    made(desk, device, own, "deleted")
    assert ask(desk, device).vm_id != own
    assert follow(desk, first) == device.id
    following = name_of(desk, first)
    assert following not in (None, own)
    assert follow(desk, second) == device.id
    assert name_of(desk, second) == following

    def joins() -> tuple[str | None, str | None]:
        [row] = desk.rows("SELECT named_vm_id, join_vm_id FROM hub.session WHERE id = %s", first)
        return row[0], row[1]

    made(desk, device, following, "deleted")
    running = desk.vm(device, "running")
    follow(desk, first)
    assert joins() == (running, running)
    retire(desk, running)
    follow(desk, first)
    assert joins()[0] not in (None, own, following, running)
    assert joins()[1] is None


def test_a_task_of_a_test_workgroup_is_named_another_vm_than_its_deleted_one(desk: Desk) -> None:
    device = alone(desk)
    per_task(desk)
    task, session = desk.started()
    own = name_of(desk, session)
    made(desk, device, own, "deleted")
    assert ask(desk, device, task_id=task).vm_id != own
    follow(desk, session)
    following = name_of(desk, session)
    assert following not in (None, own)
    assert ask(desk, device, task_id=task) == vmnames.Named(str(following))
    # the VM that replaced it, and never the replaced one itself
    made(desk, device, following, "running")
    rest(desk, str(following), session)
    new = desk.vm(device, "running")
    desk.execute("UPDATE hub.vm SET replaced_by = %s WHERE id = %s", new, following)
    assert ask(desk, device, task_id=task).vm_id not in (following, new)
    follow(desk, session)
    assert name_of(desk, session) == new


def test_a_refused_vm_is_not_shared_with_a_session_that_still_waits_for_it(desk: Desk) -> None:
    """Two sessions wait for one VM and the device refuses the first: no third one is named it, whether it is a stopped
    VM or one still to be made."""
    device = alone(desk)
    (_, first), (_, second) = desk.started(), desk.started()
    new = name_of(desk, first)
    assert name_of(desk, second) == new
    assert ask(desk, device).vm_id == new
    refuse(desk, first)
    assert ask(desk, device).vm_id != new
    desk.execute("UPDATE hub.session SET state = 'stopped', ended_at = now() WHERE ended_at IS NULL")
    stopped = desk.vm(device, "stopped")
    (_, first), (_, second) = desk.started(), desk.started()
    assert {name_of(desk, first), name_of(desk, second)} == {stopped}
    refuse(desk, first)
    assert ask(desk, device).vm_id != stopped


def test_a_session_another_transaction_holds_waits_for_the_next_pass(desk: Desk) -> None:
    device = alone(desk)
    _task, session = desk.started()
    gone = desk.vm(device, "deleted")
    rest(desk, gone, session)
    with desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.session WHERE id = %s FOR UPDATE", (session,))
        assert vmnames.follow_all(desk.hub.app.state.hub) == 0
    assert name_of(desk, session) == gone
    assert vmnames.follow_all(desk.hub.app.state.hub) == 1


def test_a_session_that_fails_leaves_the_others_their_next_vm(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    device = alone(desk)
    sessions = [desk.started()[1] for _ in range(2)]
    gone = desk.vm(device, "deleted")
    rest(desk, gone, *sessions)
    real = vmnames.follow

    def broken(connection: Any, session: Any, now: Any) -> str | None:
        if str(session) == sessions[0]:
            raise RuntimeError("no name")
        return real(connection, session, now)

    monkeypatch.setattr(vmnames, "follow", broken)
    assert vmnames.follow_all(desk.hub.app.state.hub) == 1
    assert "scheduler.vm_follow_failed" in caplog.text
    assert name_of(desk, sessions[0]) == gone
    assert name_of(desk, sessions[1]) != gone


def test_the_job_names_the_next_vm_a_lost_signal_left(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    device = alone(desk)
    _task, session = desk.started()
    gone = desk.vm(device, "deleted")
    rest(desk, gone, session)
    context = desk.hub.app.state.hub

    def broken(_context: Any) -> int:
        raise RuntimeError("database gone")

    with monkeypatch.context() as patch:
        patch.setattr(vmnames, "follow_all", broken)
        jobs.sweep(context)
        scheduler_signals.wait()
    assert "the next VM of sessions could not be named" in caplog.text
    assert name_of(desk, session) == gone
    jobs.sweep(context)
    scheduler_signals.wait()
    assert name_of(desk, session) != gone
    monkeypatch.setattr(vmnames, "follow_all", broken)
    monkeypatch.setattr(scheduler_signals, "_context", {})
    scheduler_signals.follow_vms()  # no hub context is bound: nothing runs
