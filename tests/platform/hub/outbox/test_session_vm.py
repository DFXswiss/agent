"""U-HUB-outbox (session VM): `session.vm_id` (02-data-model.md section 2.4) follows the VM the device reports for the
session's workgroup. The contract carries no VM in `session_transition` (03-api.md section 6.1); a device runs one VM
per workgroup (05-runner.md section 3), so the hub links the open sessions of a device and workgroup to the VM that
`vm_state` reports as `assigning`/`running` there, whichever of the two items arrives first."""

from __future__ import annotations

from datetime import timedelta

from tests.platform.hub.outbox.support import Outbox, new_vm


def _vm_of(outbox: Outbox, session: str) -> str | None:
    rows = outbox.desk.rows("SELECT vm_id FROM hub.session WHERE id = %s", session)
    return None if rows[0][0] is None else str(rows[0][0])


def test_vm_state_links_the_open_sessions_of_its_workgroup(outbox: Outbox) -> None:
    _task, session = outbox.session()
    assert _vm_of(outbox, session) is None
    spare, vm = new_vm(), new_vm()
    outbox.ok(outbox.vm(1, spare, "pool", wg=None))
    assert _vm_of(outbox, session) is None
    outbox.ok(outbox.vm(2, vm, "assigning"))
    assert _vm_of(outbox, session) == vm
    outbox.ok(outbox.vm(3, vm, "stopped"))
    assert _vm_of(outbox, session) == vm  # a stopped VM keeps the link until another VM runs the workgroup
    replacement = new_vm()
    outbox.ok(outbox.vm(4, replacement, "running"))
    assert _vm_of(outbox, session) == replacement


def test_ended_sessions_and_other_devices_keep_their_vm(outbox: Outbox) -> None:
    _task, ended = outbox.session()
    _task2, foreign = outbox.session(outbox.scene.other_device)
    outbox.desk.execute("UPDATE hub.session SET ended_at = now() WHERE id = %s", ended)
    outbox.ok(outbox.vm(1, new_vm(), "running"))
    assert (_vm_of(outbox, ended), _vm_of(outbox, foreign)) == (None, None)


def test_a_transition_takes_the_running_vm_of_its_workgroup(outbox: Outbox) -> None:
    stopped, vm = new_vm(), new_vm()
    outbox.ok(outbox.vm(1, stopped, "stopped"))
    _task, session = outbox.session()
    outbox.ok(outbox.transition(2, session, "idle"))
    assert _vm_of(outbox, session) is None  # no running VM of the workgroup yet
    outbox.ok(outbox.vm(3, vm, "running"))
    outbox.desk.execute("UPDATE hub.session SET vm_id = NULL WHERE id = %s", session)
    outbox.ok(outbox.transition(4, session, "working"))
    assert _vm_of(outbox, session) == vm


def test_a_reserve_vm_of_an_older_runner_is_reserved_from_the_take(outbox: Outbox) -> None:
    """Review 1 of #1855 at 464e126: an older runner reports a VM it keeps in reserve (the state `pool`, which the hub
    still accepts, contracts/changes/ADR-5856.md) when it is cloned, so the device's measurement holds it already when
    a session takes it. The take gives it its workgroup (`taken_at`), and the disk reservations count it from then
    until a measurement holds it - never from its first report, which lies before that measurement."""
    from agent_hub.scheduler import diskroom  # noqa: PLC0415 - only this test

    device = str(outbox.scene.device.id)

    def taken_disk() -> int:
        with outbox.desk.hub.pool.connection() as connection:
            return diskroom.reservations(connection, [device], outbox.hub.clock())[device].session_mib

    def taken_at(vm: str) -> object:
        return outbox.desk.rows("SELECT taken_at FROM hub.vm WHERE id = %s", vm)[0][0]

    spare = new_vm()
    outbox.ok(outbox.vm(1, spare, "pool", wg=None))
    assert taken_at(spare) is None
    # cloned five minutes ago, measured one minute ago: the measurement holds the unassigned VM
    now = outbox.hub.clock()
    outbox.desk.execute("UPDATE hub.vm SET created_at = %s WHERE id = %s", now - timedelta(minutes=5), spare)
    measured = now - timedelta(minutes=1)
    outbox.desk.execute(
        "UPDATE hub.device SET updated_at = %s, capacity = coalesce(capacity, '{}'::jsonb)"
        " || jsonb_build_object('disk_measured_s', %s::bigint) WHERE id = %s",
        measured,
        int(measured.timestamp()),
        device,
    )
    assert taken_disk() == 0
    outbox.ok(outbox.vm(2, spare, "assigning"))  # a session of the workgroup took it, before the next heartbeat
    first = taken_at(spare)
    assert first is not None
    assert taken_disk() == diskroom.START_MIB
    outbox.ok(outbox.vm(3, spare, "running"))  # the same workgroup again: the take keeps its time
    assert taken_at(spare) == first
    cold = new_vm()
    outbox.ok(outbox.vm(4, cold, "running"))  # first reported with a workgroup: taken at that report
    assert taken_at(cold) is not None


def test_a_stopped_vm_an_occupying_session_names_is_reserved_until_a_measurement_holds_its_restart(
    outbox: Outbox,
) -> None:
    """Review 2 of #1855 at bbb33c6: a stopped session VM is out of the measured figures. While an occupying session
    names it (placed onto it, or resumed) the hub reserves its disk (`Reserved.restarts`); once it runs again it counts
    from its restart (`taken_at`) until a measurement holds it - also when it was created long before."""
    from agent_hub.scheduler import diskroom  # noqa: PLC0415 - only this test

    device = str(outbox.scene.device.id)

    def reserved() -> diskroom.Reserved:
        with outbox.desk.hub.pool.connection() as connection:
            return diskroom.reservations(connection, [device], outbox.hub.clock())[device]

    vm = new_vm()
    outbox.ok(outbox.vm(1, vm, "stopped"))
    _task, session = outbox.session()
    now = outbox.hub.clock()
    measured = now - timedelta(minutes=1)
    created = now - timedelta(hours=1)
    outbox.desk.execute("UPDATE hub.vm SET created_at = %s, taken_at = NULL WHERE id = %s", created, vm)
    outbox.desk.execute(
        "UPDATE hub.device SET updated_at = %s, capacity = coalesce(capacity, '{}'::jsonb)"
        " || jsonb_build_object('disk_measured_s', %s::bigint) WHERE id = %s",
        measured,
        int(measured.timestamp()),
        device,
    )
    outbox.desk.execute("UPDATE hub.session SET vm_id = NULL, state = 'suspended' WHERE id = %s", session)
    assert reserved().restarts == ()  # a resting session's stopped VM: nothing promised
    outbox.desk.execute("UPDATE hub.session SET vm_id = %s, state = 'requested' WHERE id = %s", vm, session)
    found = reserved()
    [(restarted, disk, _ram)] = found.restarts  # named by an occupying session: its restart is reserved
    assert (restarted, disk) == (vm, diskroom.START_MIB)
    outbox.ok(outbox.vm(2, vm, "running"))  # restarted, before a measurement holds it
    found = reserved()
    assert (found.restarts, found.session_mib) == ((), diskroom.START_MIB)


def _choose_vms(outbox: Outbox) -> None:
    """The device announced the feature `vm.choice` (several VMs per workgroup, ADR-075)."""
    outbox.desk.execute(
        "UPDATE hub.device SET features = '{vm.choice}' WHERE id = %s",
        outbox.scene.device.id,
    )


def test_a_device_that_chooses_vms_names_the_vm_of_each_session(outbox: Outbox) -> None:
    _choose_vms(outbox)
    _task, session = outbox.session()
    _task2, second = outbox.session()
    first_vm, second_vm = new_vm(), new_vm()
    outbox.ok(outbox.vm(1, first_vm, "running"))
    assert (_vm_of(outbox, session), _vm_of(outbox, second)) == (None, None)  # no workgroup-wide link
    outbox.ok(outbox.transition(2, session, "idle"))
    assert _vm_of(outbox, session) is None
    outbox.ok(outbox.transition(3, session, "working", vm_id=first_vm))
    outbox.ok(outbox.vm(4, second_vm, "running"))
    outbox.ok(outbox.transition(5, second, "idle", vm_id=second_vm))
    assert (_vm_of(outbox, session), _vm_of(outbox, second)) == (first_vm, second_vm)


def test_a_named_vm_of_another_device_or_workgroup_is_ignored(outbox: Outbox) -> None:
    _choose_vms(outbox)
    _task, session = outbox.session()
    foreign = new_vm()
    outbox.desk.execute(
        "INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib, created_at,"
        " state_at) VALUES (%s, %s, %s, 'running', 'golden-1', 4, 8192, 20, now(), now())",
        foreign,
        outbox.scene.other_device.id,
        outbox.desk.wg,
    )
    outbox.ok(outbox.transition(1, session, "idle", vm_id=foreign))
    assert _vm_of(outbox, session) is None
