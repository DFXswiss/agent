"""U-HUB-outbox (session VM): `session.vm_id` (02-data-model.md section 2.4) follows the VM the device reports for the
session's workgroup. The contract carries no VM in `session_transition` (03-api.md section 6.1); a device runs one VM
per workgroup (05-runner.md section 3), so the hub links the open sessions of a device and workgroup to the VM that
`vm_state` reports as `assigning`/`running` there, whichever of the two items arrives first."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.outbox.handlers_session import NOT_ORDERED
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.outbox.support import Outbox, new_vm
from tests.platform.hub.placement.test_placement import grant_operator
from tests.platform.hub.tasks.support import audit_rows


def _vm_of(outbox: Outbox, session: str) -> str | None:
    rows = outbox.desk.rows("SELECT vm_id FROM hub.session WHERE id = %s", session)
    return None if rows[0][0] is None else str(rows[0][0])


def test_vm_state_links_the_open_sessions_of_its_workgroup(outbox: Outbox) -> None:
    _task, session = outbox.session()
    assert _vm_of(outbox, session) is None
    pool, vm = new_vm(), new_vm()
    outbox.ok(outbox.vm(1, pool, "pool", wg=None))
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


def test_a_pool_vm_a_session_takes_is_reserved_from_the_take(outbox: Outbox) -> None:
    """Review 1 of #1855 at 464e126: a ready pool VM is reported when the pool is filled, so the device's measurement
    holds it as the pool's and its stale `pool_ready` still offers it after a session took it. The take gives it its
    workgroup (`taken_at`), and the disk reservations count it from then until a measurement holds it - never from its
    first report, which lies before that measurement."""
    from agent_hub.scheduler import diskroom  # noqa: PLC0415 - only this test

    device = str(outbox.scene.device.id)

    def taken_disk() -> int:
        with outbox.desk.hub.pool.connection() as connection:
            return diskroom.reservations(connection, [device], outbox.hub.clock())[device].session_mib

    def taken_at(vm: str) -> object:
        return outbox.desk.rows("SELECT taken_at FROM hub.vm WHERE id = %s", vm)[0][0]

    pool = new_vm()
    outbox.ok(outbox.vm(1, pool, "pool", wg=None))
    assert taken_at(pool) is None
    # filled five minutes ago, measured one minute ago: the measurement holds it as the pool's
    now = outbox.hub.clock()
    outbox.desk.execute("UPDATE hub.vm SET created_at = %s WHERE id = %s", now - timedelta(minutes=5), pool)
    measured = now - timedelta(minutes=1)
    outbox.desk.execute(
        "UPDATE hub.device SET updated_at = %s, capacity = coalesce(capacity, '{}'::jsonb)"
        " || jsonb_build_object('disk_measured_s', %s::bigint) WHERE id = %s",
        measured,
        int(measured.timestamp()),
        device,
    )
    assert taken_disk() == 0
    outbox.ok(outbox.vm(2, pool, "assigning"))  # a session of the workgroup took it, before the pool heartbeat
    first = taken_at(pool)
    assert first is not None
    assert taken_disk() == diskroom.START_MIB
    outbox.ok(outbox.vm(3, pool, "running"))  # the same workgroup again: the take keeps its time
    assert taken_at(pool) == first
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


def _named(outbox: Outbox, session: str) -> str | None:
    """The VM the hub names for the session (`hub.session.named_vm_id`, rule E-113)."""
    rows = outbox.desk.rows("SELECT named_vm_id FROM hub.session WHERE id = %s", session)
    return None if rows[0][0] is None else str(rows[0][0])


def _woken(published: MemoryPublisher) -> list[str]:
    """The devices told to read their device state now."""
    return [str(item.audience.id) for item in published.items() if item.frame == "reconcile"]


def test_the_name_follows_the_vm_an_older_runner_took_and_the_deletion_of_it(
    outbox: Outbox, published: MemoryPublisher
) -> None:
    """A runner before ADR-5880 chooses a VM itself: the hub names that one from then on. Once the device reports it
    deleted the hub names the next one, and a late report of the deleted VM does not take that back."""
    _choose_vms(outbox)
    scheduler_signals.bind(outbox.hub.app.state.hub)
    _task, session = outbox.session()
    vm = new_vm()
    outbox.ok(outbox.vm(1, vm, "running"), outbox.transition(2, session, "idle", vm_id=vm))
    assert _named(outbox, session) == vm
    published.clear()
    outbox.ok(outbox.vm(3, vm, "deleted"))
    scheduler_signals.wait()
    following = _named(outbox, session)
    assert following not in (None, vm)
    assert _woken(published) == [outbox.scene.device.id]
    outbox.ok(outbox.transition(4, session, "suspended", "vm_lost", vm_id=vm))
    assert (_vm_of(outbox, session), _named(outbox, session)) == (vm, following)
    # a deleted VM nobody is named for wakes nobody
    published.clear()
    outbox.ok(outbox.vm(5, new_vm(), "deleted"))
    scheduler_signals.wait()
    assert _woken(published) == []


def test_the_report_of_a_deleted_vm_waits_for_no_audit_lock(outbox: Outbox, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another transaction holds the global audit lock: the push is answered, whether the hub named the VM for an open
    session or not, and only the named one leaves work for the scheduler's thread, which names the next VM after it."""
    _choose_vms(outbox)
    scheduler_signals.bind(outbox.hub.app.state.hub)
    passes: list[str] = []
    real = scheduler_signals.follow_vms

    def follow_vms(where: str, params: tuple[object, ...]) -> None:
        passes.append("pass")
        real(where, params)

    monkeypatch.setattr(scheduler_signals, "follow_vms", follow_vms)
    _task, session = outbox.session()
    vm = new_vm()
    outbox.ok(outbox.vm(1, vm, "running"), outbox.transition(2, session, "idle", vm_id=vm))
    with ThreadPoolExecutor(max_workers=1) as pusher, outbox.hub.pool.connection() as holder:
        with holder.transaction():
            holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
            pusher.submit(outbox.ok, outbox.vm(3, new_vm(), "deleted")).result(20)
            assert passes == []
            pusher.submit(outbox.ok, outbox.vm(4, vm, "deleted")).result(20)
            assert _named(outbox, session) == vm
        scheduler_signals.wait()
    assert passes == ["pass"]
    assert _named(outbox, session) not in (None, vm)


def test_the_name_follows_a_switched_vm_to_its_successor(outbox: Outbox) -> None:
    _choose_vms(outbox)
    scheduler_signals.bind(outbox.hub.app.state.hub)
    _task, session = outbox.session()
    old, new = new_vm(), new_vm()
    outbox.ok(outbox.vm(1, old, "running"), outbox.transition(2, session, "idle", vm_id=old))
    outbox.ok(outbox.vm(3, new, "running"), outbox.vm(4, old, "deleted", replaced_by=new))
    scheduler_signals.wait()
    assert _named(outbox, session) == new


def _ordered(outbox: Outbox, session: str) -> str:
    """The device announced `vm.named`, and the hub ordered a VM for the session."""
    vm = new_vm()
    outbox.desk.execute("UPDATE hub.device SET features = '{vm.choice,vm.named}' WHERE id = %s", outbox.device.id)
    outbox.desk.execute("UPDATE hub.session SET named_vm_id = %s WHERE id = %s", vm, session)
    return vm


def test_a_runner_that_obeys_the_order_only_confirms_the_vm(outbox: Outbox) -> None:
    _task, session = outbox.session()
    vm = _ordered(outbox, session)
    outbox.ok(outbox.vm(1, vm, "running"), outbox.transition(2, session, "idle", vm_id=vm))
    assert (_vm_of(outbox, session), _named(outbox, session)) == (vm, vm)
    assert audit_rows(outbox.desk, NOT_ORDERED) == []


def test_another_vm_than_the_ordered_one_is_shown_once_and_the_order_stays(outbox: Outbox) -> None:
    _task, session = outbox.session()
    vm, other = _ordered(outbox, session), new_vm()
    outbox.ok(outbox.vm(1, other, "running"), outbox.transition(2, session, "idle", vm_id=other))
    outbox.ok(outbox.transition(3, session, "working", vm_id=other))
    assert (_vm_of(outbox, session), _named(outbox, session)) == (other, vm)
    [(kind, actor, _target, detail)] = audit_rows(outbox.desk, NOT_ORDERED)
    assert (kind, str(actor)) == ("device", str(outbox.device.id))
    assert detail == {"ordered_vm_id": vm, "reported_vm_id": other}


def _not_ordered(outbox: Outbox) -> list[tuple[str, str]]:
    """The ordered and the reported VM of every row `session.vm_not_ordered`."""
    return [
        (detail["ordered_vm_id"], detail["reported_vm_id"])
        for _kind, _actor, _target, detail in audit_rows(outbox.desk, NOT_ORDERED)
    ]


def test_alternating_reports_show_each_other_vm_once(outbox: Outbox) -> None:
    _task, session = outbox.session()
    vm, other, third = _ordered(outbox, session), new_vm(), new_vm()
    outbox.ok(*(outbox.vm(seq, one, "running") for seq, one in enumerate((vm, other, third), start=1)))
    for seq, (state, reported) in enumerate(
        (("idle", other), ("working", vm), ("idle", other), ("working", third), ("idle", other)), start=4
    ):
        outbox.ok(outbox.transition(seq, session, state, vm_id=reported))
    assert (_vm_of(outbox, session), _named(outbox, session)) == (other, vm)
    assert _not_ordered(outbox) == [(vm, other), (vm, third)]
    _task, second = outbox.session()  # the same VM for another session is another defect
    outbox.desk.execute("UPDATE hub.session SET named_vm_id = %s WHERE id = %s", vm, second)
    outbox.ok(outbox.transition(9, second, "idle", vm_id=other))
    assert len(_not_ordered(outbox)) == 3


def test_a_report_of_a_vm_that_went_away_is_no_defect(outbox: Outbox) -> None:
    _task, session = outbox.session()
    vm, gone = _ordered(outbox, session), new_vm()
    outbox.ok(outbox.vm(1, gone, "deleted"), outbox.transition(2, session, "idle", vm_id=gone))
    assert (_vm_of(outbox, session), _named(outbox, session)) == (gone, vm)
    assert _not_ordered(outbox) == []


def _chosen(outbox: Outbox, task: str, seq: int) -> str:
    """A VM of the device a platform operator chose for the task."""
    vm = new_vm()
    outbox.ok(outbox.vm(seq, vm, "running"))
    body = {"device_id": outbox.device.id, "vm_id": vm}
    response = outbox.scene.writer.browser.put(f"/v1/tasks/{task}/placement", json=body)
    assert response.status_code == 200, response.text
    return vm


def test_the_vm_an_operator_chose_is_the_order_the_report_is_compared_with(outbox: Outbox) -> None:
    """The device state orders it while the session has no VM: its report is no defect, and the one of the VM the hub
    named before is one. In a test workgroup it is no order."""
    grant_operator(outbox.desk, outbox.fleet, outbox.scene.writer)
    task, session = outbox.session()
    _ordered(outbox, session)
    chosen = _chosen(outbox, task, 1)
    outbox.ok(outbox.transition(2, session, "idle", vm_id=chosen))
    assert (_vm_of(outbox, session), _named(outbox, session)) == (chosen, chosen)
    assert _not_ordered(outbox) == []
    task, second = outbox.session()
    superseded = _ordered(outbox, second)
    chosen = _chosen(outbox, task, 3)
    outbox.ok(outbox.vm(4, superseded, "running"), outbox.transition(5, second, "idle", vm_id=superseded))
    assert (_vm_of(outbox, second), _named(outbox, second)) == (superseded, chosen)
    assert _not_ordered(outbox) == [(chosen, superseded)]
    task, third = outbox.session()
    vm = _ordered(outbox, third)
    chosen = _chosen(outbox, task, 6)
    outbox.desk.execute(
        "INSERT INTO hub.wg_vm_policy (wg_id, vm_per_task, set_by, set_at) VALUES (%s, true, %s, now())",
        outbox.desk.wg,
        outbox.scene.writer.id,
    )
    outbox.ok(outbox.transition(7, third, "idle", vm_id=chosen))
    assert _named(outbox, third) == vm
    assert _not_ordered(outbox)[1:] == [(vm, chosen)]


def test_a_chosen_vm_without_an_operators_choice_is_no_order(outbox: Outbox) -> None:
    task, session = outbox.session()
    vm, chosen = _ordered(outbox, session), new_vm()
    outbox.ok(outbox.vm(1, chosen, "running"))
    outbox.desk.execute(
        "UPDATE hub.task SET placement_device_id = %s, placement_vm_id = %s WHERE id = %s",
        outbox.device.id,
        chosen,
        task,
    )
    outbox.ok(outbox.transition(2, session, "idle", vm_id=chosen))
    assert (_vm_of(outbox, session), _named(outbox, session)) == (chosen, vm)
    assert _not_ordered(outbox) == [(vm, chosen)]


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
