"""U-HUB-scheduler (rule E-110, ADR-5880): the hub names the VM of every session it places, and the next one when that
VM goes away. A device only carries it out."""

from __future__ import annotations

import secrets
from datetime import timedelta
from typing import Any

from agent_hub.agents.combinations import CLAUDE_CODE
from agent_hub.agents.combinations import CODEX as CODEX_PROGRAM
from agent_hub.scheduler import sessionroom, sessionvms, vmnames
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.scheduler.test_capacity_refusal import refuse
from tests.platform.hub.scheduler.test_sessionvms import FOUR_GIB, ROOMY, measure, report, vm_with
from tests.platform.hub.tasks.support import CODEX, Desk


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


def follow(desk: Desk, vm: str, device: Actor) -> bool:
    with desk.hub.pool.connection() as connection, connection.transaction():
        return vmnames.follow(connection, vm, device.id, desk.hub.clock())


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
    used = desk.vm(desk.scene.device, "deleted")
    drawn = iter([used.removeprefix("vm-"), "0123abcd"])
    monkeypatch.setattr(secrets, "token_hex", lambda _size: next(drawn))
    with desk.hub.pool.connection() as connection:
        assert vmnames.new_id(connection) == "vm-0123abcd"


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


def test_the_sessions_of_a_deleted_vm_are_named_the_next_one(desk: Desk) -> None:
    """One VM for all of them of one program, another for the other program."""
    device = desk.scene.device
    vm = vm_with(desk, device, state="suspended")
    sessions = [desk.started()[1] for _ in range(2)]
    other = desk.started(program=CODEX)[1]
    for session in [*sessions, other]:
        desk.execute(
            "UPDATE hub.session SET vm_id = %s, named_vm_id = %s, state = 'suspended', placed_at = %s WHERE id = %s",
            vm,
            vm,
            desk.hub.clock() - timedelta(hours=1),
            session,
        )
    desk.execute("UPDATE hub.vm SET state = 'deleted' WHERE id = %s", vm)
    assert follow(desk, vm, device)
    named = {name_of(desk, session) for session in sessions}
    assert len(named) == 1
    assert vm not in named
    assert name_of(desk, other) not in {vm, *named}
    assert not follow(desk, vm, device)


def test_the_sessions_of_a_switched_vm_follow_to_its_successor(desk: Desk) -> None:
    device = alone(desk)
    vm = desk.vm(device, "running")
    _task, session = desk.started()
    desk.execute("UPDATE hub.session SET named_vm_id = %s WHERE id = %s", vm, session)
    desk.execute("UPDATE hub.vm SET state = 'deleted', replaced_by = 'vm-0a1b2c3d' WHERE id = %s", vm)
    assert follow(desk, vm, device)
    assert name_of(desk, session) == "vm-0a1b2c3d"


def test_a_running_vm_with_room_is_named_after_a_deleted_one(desk: Desk) -> None:
    device = desk.scene.device
    vm = vm_with(desk, device)
    gone = desk.vm(device, "deleted")
    _task, session = desk.started()
    desk.execute(
        "UPDATE hub.session SET named_vm_id = %s, vm_id = %s, state = 'suspended' WHERE id = %s", gone, gone, session
    )
    measure(desk, device, vm, 6000)
    assert follow(desk, gone, device)
    assert name_of(desk, session) == vm
