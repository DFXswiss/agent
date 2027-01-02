"""U-HUB-vmswitch: the switch of workgroup VMs to the newest golden (ADR-093 sections 3-5; 03-api.md sections 4.5,
6.1): the status a device reports with `vm_state`, the workgroup view, the request by hand of a member with
administration rights, the desired state's `vm_switch`, a member's VM choice that follows the switch and the restored
session's `context_reason`."""

from __future__ import annotations

import json
from importlib.resources import files
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_hub.outbox.bodies import VmStateBody
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.vmswitch.service import shown as shown_status
from agent_hub.workgroups import read
from agent_hub.workgroups import totals as list_totals
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.kept import history
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.outbox.support import Outbox, new_vm

SESSION = "01930003-0000-7000-8000-000000000001"
DERIVED = Path(__file__).parents[4] / "contracts/fixtures/api/workgroup-get.response/valid/derived.json"
KEPT, SHOWN = "20261210092540_row_history", "20261229181000_vm_upgrade_shown"
"""The migrations of the row history and of what the hub derives from the reported status."""


def migration(stem: str) -> str:
    return files("agent_hub.db").joinpath("migrations", f"{stem}.sql").read_text(encoding="utf-8")


def numbers(holds: int, sessions: int, without: int) -> dict[str, int]:
    return {"holds_total": holds, "sessions_total": sessions, "without_state_total": without}


def upgrade(outbox: Outbox, *holds: dict[str, Any], state: str = "waiting") -> dict[str, Any]:
    return {
        "golden_version": "golden-2",
        "golden_built_at": outbox.now(-60),
        "state": state,
        "holds": list(holds),
        "sessions": [SESSION],
    }


def stored(outbox: Outbox, vm: str) -> tuple[Any, ...]:
    [row] = outbox.desk.rows(
        "SELECT upgrade, replaced_by, switch_requested_at, switch_requested_by FROM hub.vm WHERE id = %s", vm
    )
    return tuple(row)


def view_vms(outbox: Outbox, actor: Actor) -> list[dict[str, Any]]:
    response = actor.browser.get(f"/v1/workgroups/{outbox.desk.wg}")
    assert response.status_code == 200, response.text
    return [vm for device in response.json()["devices"] for vm in device["vms"]]


def switch(outbox: Outbox, actor: Actor, vm: str, wg: str | None = None) -> Any:
    return actor.browser.post(
        f"/v1/workgroups/{wg or outbox.desk.wg}/vms/{vm}/switch", json={}, extensions={"contract": False}
    )


def desired(fleet: Fleet, device: Actor) -> dict[str, Any]:
    response = fleet.client(device).get("/v1/device/state")
    assert response.status_code == 200, response.text
    return dict(response.json())


def test_the_reported_status_is_stored_shown_kept_and_cleared(outbox: Outbox) -> None:
    vm = new_vm()
    hold = {"reason": "session_active", "session_id": SESSION, "since": outbox.now(-30)}
    status = upgrade(outbox, hold)
    assert outbox.statuses(outbox.vm(1, vm, upgrade=status)) == [(1, "ok", None)]
    assert stored(outbox, vm)[0] == status
    [shown] = view_vms(outbox, outbox.scene.reader)
    served = {**status, "status": "held", "without_state": [], **numbers(1, 1, 0)}
    assert (shown["vm_id"], shown["golden_version"], shown["upgrade"]) == (vm, "golden-1", served)
    # a report without the field leaves the status as it was
    assert outbox.statuses(outbox.vm(2, vm, state="stopped")) == [(2, "ok", None)]
    assert stored(outbox, vm)[0] == status
    # null: the VM is current
    assert outbox.statuses(outbox.vm(3, vm, state="stopped", upgrade=None)) == [(3, "ok", None)]
    assert stored(outbox, vm)[0] is None
    assert view_vms(outbox, outbox.scene.reader)[0]["upgrade"] is None


def test_the_hub_derives_the_status_and_the_sessions_without_state(outbox: Outbox) -> None:
    """`status` and `without_state` (KONZEPT E-58, `vmswitch.service.shown`): switching, moves (waiting without holds)
    or held; without state the `checkpoint_impossible` holds that name a session, with their save (null: fresh); and the
    numbers of all. The workgroup view and the switch preview serve the same, from the row (KONZEPT E-101)."""
    vm = new_vm()
    impossible = {"reason": "checkpoint_impossible", "session_id": SESSION, "since": outbox.now(-30)}
    saved = {**impossible, "session_id": new_id(), "checkpoint_at": outbox.now(-90)}
    unnamed = {"reason": "checkpoint_impossible", "since": outbox.now(-20)}
    other = {"reason": "capacity", "since": outbox.now(-10)}
    cases = [
        (upgrade(outbox), "moves", []),
        (upgrade(outbox, other, state="switching"), "switching", []),
        (
            upgrade(outbox, impossible, saved, unnamed, other),
            "held",
            [
                {"session_id": SESSION, "checkpoint_at": None},
                {"session_id": saved["session_id"], "checkpoint_at": saved["checkpoint_at"]},
            ],
        ),
    ]
    for seq, (status, expected, without) in enumerate(cases, start=1):
        outbox.ok(outbox.vm(seq, vm, state="stopped", upgrade=status))
        [shown] = view_vms(outbox, outbox.scene.reader)
        totals = numbers(len(status["holds"]), 1, len(without))
        assert shown["upgrade"] == {**status, "status": expected, "without_state": without, **totals}
        preview = switch(outbox, outbox.scene.admin, vm).json()["upgrade"]
        assert preview == shown["upgrade"]
        assert derived(outbox, vm) == {"status": expected, "without_state": without, **totals}


def derived(outbox: Outbox, vm: str) -> Any:
    [(found,)] = outbox.desk.rows("SELECT upgrade_shown FROM hub.vm WHERE id = %s", vm)
    return found


def test_no_writer_sets_what_the_hub_derives(outbox: Outbox) -> None:
    """The trigger of `20261229181000_vm_upgrade_shown` derives the fields for every writer: a value sent for them is
    ignored, with a report and without one, and a report without lists counts none."""
    vm = new_vm()
    outbox.ok(outbox.vm(1, vm, state="stopped", upgrade=upgrade(outbox)))
    moves = {"status": "moves", "without_state": [], **numbers(0, 1, 0)}
    sent = "UPDATE hub.vm SET upgrade_shown = jsonb_build_object('status', 'held') WHERE id = %s"
    outbox.desk.execute(sent, vm)
    assert derived(outbox, vm) == moves
    outbox.desk.execute("UPDATE hub.vm SET upgrade = '{}'::jsonb WHERE id = %s", vm)
    assert derived(outbox, vm) == {**moves, **numbers(0, 0, 0)}
    outbox.desk.execute("UPDATE hub.vm SET upgrade = NULL WHERE id = %s", vm)
    assert derived(outbox, vm) is None
    outbox.desk.execute(sent, vm)
    assert derived(outbox, vm) is None


@pytest.mark.parametrize("bumped", [True, False])
def test_the_migration_derives_the_stored_reports_without_a_version(
    outbox: Outbox, owner: psycopg.Connection[Any], bumped: bool
) -> None:
    """The migration `SHOWN` itself over reports the hub before it stored: each gets its fields, nothing else of the
    row moves and no history version is kept. Without the column among the bump columns of the history trigger
    (`bumped` false) the same fill keeps a version of every report, so this test sees one."""
    owner.execute("DROP TRIGGER vm_upgrade_shown ON hub.vm")
    owner.execute("DROP FUNCTION hub.vm_upgrade_shown()")
    owner.execute("DROP TRIGGER vm_history ON hub.vm")
    owner.execute("ALTER TABLE hub.vm DROP COLUMN upgrade_shown")
    kept = "CREATE TRIGGER vm_history "
    owner.execute(kept + migration(KEPT).split(kept, 1)[1].split(";", 1)[0])
    impossible = {"reason": "checkpoint_impossible", "session_id": SESSION, "since": outbox.now(-30)}
    held, moving, current = (new_vm() for _ in range(3))
    outbox.ok(outbox.vm(1, held, state="stopped", upgrade=upgrade(outbox, impossible)))
    outbox.ok(outbox.vm(2, moving, state="stopped", upgrade=upgrade(outbox)))
    outbox.ok(outbox.vm(3, current, state="stopped"))

    def rows() -> tuple[Any, int]:
        found = owner.execute("SELECT to_jsonb(v) - 'upgrade_shown' FROM hub.vm v ORDER BY id").fetchall()
        return found, len(history(outbox.desk.hub.pool, "vm"))

    before = rows()
    text = migration(SHOWN)
    listed = ", 'upgrade_shown');"
    assert text.count(listed) == 1
    owner.execute(text if bumped else text.replace(listed, ");"))
    assert rows() == (before[0], before[1] + (0 if bumped else 2))
    without = [{"session_id": SESSION, "checkpoint_at": None}]
    assert derived(outbox, held) == {"status": "held", "without_state": without, **numbers(1, 1, 1)}
    assert derived(outbox, moving) == {"status": "moves", "without_state": [], **numbers(0, 1, 0)}
    assert derived(outbox, current) is None


def test_a_row_reads_the_first_outdated_vms_with_their_number(outbox: Outbox) -> None:
    """`outdated` (LISTS-ADMIN): the first outdated VMs alone, at most as many holds and sessions of each, the numbers
    of all, and neither a current VM nor a member."""
    impossible = [
        {"reason": "checkpoint_impossible", "session_id": new_id(), "since": outbox.now(-30)} for _ in range(3)
    ]
    held, moving, current = sorted(new_vm() for _ in range(3))
    outbox.ok(outbox.vm(1, held, state="stopped", upgrade=upgrade(outbox, *impossible)))
    outbox.ok(outbox.vm(2, moving, state="stopped", upgrade=upgrade(outbox)))
    outbox.ok(outbox.vm(3, current, state="stopped"))
    reader, path = outbox.scene.reader, f"/v1/workgroups/{outbox.desk.wg}"
    whole = reader.browser.get(path).json()
    assert "outdated_total" not in whole
    # the whole answer names every device of the workgroup, also those without a VM
    [listed] = [device["vms"] for device in whole["devices"] if device["vms"]]
    assert len(listed) == 3
    assert "outdated_more" not in whole
    uncounted = reader.browser.get(f"{path}?outdated=1").json()
    # not stored yet: counted from the VMs the request read, all of them and not the one it names
    assert (uncounted["outdated_total"], uncounted["outdated_more"]) == (2, True)
    assert reader.browser.get(f"{path}?outdated=2").json()["outdated_more"] is False
    list_totals.count(outbox.desk.hub.pool)
    first = reader.browser.get(f"{path}?outdated=1").json()
    [device] = first["devices"]
    [vm] = device["vms"]
    status = listed[0]["upgrade"]
    assert (first["outdated_total"], first["members"], vm["vm_id"]) == (2, [], held)
    assert vm["upgrade"] == {
        **status,
        "holds": status["holds"][:1],
        "without_state": status["without_state"][:1],
        **numbers(3, 1, 3),
    }
    # what the row says beside the VMs is that of the whole answer
    beside = set(whole) - {"devices", "members"}
    assert {name: first[name] for name in beside} == {name: whole[name] for name in beside}
    both = reader.browser.get(f"{path}?outdated=50").json()
    assert [vm["vm_id"] for vm in both["devices"][0]["vms"]] == [held, moving]
    # no VM is outdated: no device is named
    outbox.ok(outbox.vm(4, held, state="stopped", upgrade=None))
    outbox.ok(outbox.vm(5, moving, state="stopped", upgrade=None))
    list_totals.count(outbox.desk.hub.pool)
    none = reader.browser.get(f"{path}?outdated=10").json()
    assert (none["outdated_total"], none["outdated_more"], none["devices"]) == (0, False, [])


def test_the_first_outdated_vms_say_whether_there_are_more() -> None:
    """`outdated_more` without a database: more on a listed device, on a device the answer no longer reaches, or none;
    a device whose VMs do not fit is left out."""

    def device(name: str, *vms: str) -> dict[str, Any]:
        upgrade: dict[str, Any] = {"holds": [], "sessions": [], "without_state": []}
        return {"device_id": name, "vms": [{"vm_id": vm, "upgrade": upgrade} for vm in vms]}

    devices = [device("a", "1", "2"), device("b"), device("c", "3")]

    def named(most: int) -> tuple[list[list[str]], bool]:
        answer = read._first_outdated(devices, most)
        return [[vm["vm_id"] for vm in item["vms"]] for item in answer["devices"]], answer["outdated_more"]

    assert named(1) == ([["1"]], True)
    assert named(2) == ([["1", "2"]], True)
    assert named(3) == named(4) == ([["1", "2"], ["3"]], False)
    assert read._first_outdated([], 1) == {"devices": [], "outdated_more": False}
    # the number of all of them: the stored one, and while a change waits for its count that of the rows (Review 2 of
    # #4444: a web client of an earlier release leads to all of them by this number alone)
    assert [read._outdated_total(stored, devices) for stored in (None, 0, 7)] == [3, 0, 7]
    assert read._outdated_total(None, []) == 0


@pytest.mark.parametrize("outdated", ["0", "51", "07", "x", ""])
def test_a_number_of_outdated_vms_that_does_not_fit_is_refused(outbox: Outbox, outdated: str) -> None:
    answer = outbox.scene.reader.browser.get(
        f"/v1/workgroups/{outbox.desk.wg}?outdated={outdated}", extensions={"contract": False}
    )
    assert (answer.status_code, answer.json()["detail"]) == (400, {"pointers": ["/outdated"]})


def test_the_shared_fixture_holds_what_the_hub_serves(outbox: Outbox) -> None:
    """E-58 (`contracts/fixtures/api/workgroup-get.response/valid/derived.json`, which the web client renders and the
    agent tool prints as well): the switch status the fixture's device reported is served with exactly the fixture's
    `status`, `without_state` and numbers."""
    vm_row = json.loads(DERIVED.read_text())["devices"][0]["vms"][0]
    own = {"status", "without_state", *numbers(0, 0, 0)}
    reported = {key: value for key, value in vm_row["upgrade"].items() if key not in own}
    vm = new_vm()
    outbox.ok(outbox.vm(1, vm, state="stopped", upgrade=reported))
    [shown] = view_vms(outbox, outbox.scene.reader)
    assert shown["upgrade"] == vm_row["upgrade"]
    assert shown_status(None, None) is None


def test_a_member_with_administration_rights_asks_for_the_switch(
    outbox: Outbox, fleet: Fleet, published: MemoryPublisher
) -> None:
    scene = outbox.scene
    vm = new_vm()
    outbox.ok(outbox.vm(1, vm, state="stopped", upgrade=upgrade(outbox)))
    assert desired(fleet, scene.device)["vm_switch"] == []
    # a member without administration rights, a stranger, an unknown VM and a malformed ID
    assert switch(outbox, scene.writer, vm).status_code == 403
    assert switch(outbox, scene.stranger, vm).status_code == 404
    assert switch(outbox, scene.admin, new_vm()).status_code == 404
    assert switch(outbox, scene.admin, "vm-x").status_code == 404
    published.clear()
    response = switch(outbox, scene.admin, vm)
    assert response.status_code == 200, response.text
    answer = response.json()
    assert answer["requested"] is True
    assert answer["upgrade"]["sessions"] == [SESSION]
    assert (answer["vm_id"], answer["device_id"], answer["golden_version"]) == (vm, scene.device.id, "golden-1")
    first = answer["requested_at"]
    assert [str(entry.audience.id) for entry in published.items() if entry.frame == "reconcile"] == [scene.device.id]
    [audit] = outbox.desk.rows(
        "SELECT actor_id, detail, wg_id FROM hub.audit WHERE action = 'vm.switch_requested' ORDER BY seq"
    )
    assert (str(audit[0]), str(audit[2])) == (scene.admin.id, outbox.desk.wg)
    assert audit[1] == {"vm_id": vm, "device_id": scene.device.id, "requested": True}
    state = desired(fleet, scene.device)
    assert (state["vm_switch"], state["vm_switch_at"], state["vm_upgrade_version"]) == ([vm], {vm: first}, 3)
    assert desired(fleet, scene.other_device)["vm_switch"] == []
    # asked again: the newest time counts - it confirms the holds shown now (HOT-24)
    outbox.hub.clock.advance(5)
    again = switch(outbox, scene.admin, vm).json()["requested_at"]
    assert again > first
    assert desired(fleet, scene.device)["vm_switch_at"] == {vm: again}
    # the VM is current: the request ends
    outbox.ok(outbox.vm(2, vm, state="stopped", upgrade=None))
    assert stored(outbox, vm)[2:] == (None, None)
    assert desired(fleet, scene.device)["vm_switch"] == []


def test_a_current_vm_stores_no_request(outbox: Outbox, published: MemoryPublisher) -> None:
    vm = new_vm()
    outbox.ok(outbox.vm(1, vm))
    published.clear()
    answer = switch(outbox, outbox.scene.admin, vm).json()
    assert (answer["requested"], answer["requested_at"], answer["upgrade"]) == (False, None, None)
    assert [entry for entry in published.items() if entry.frame == "reconcile"] == []
    assert [row[0]["requested"] for row in outbox.desk.rows(
        "SELECT detail FROM hub.audit WHERE action = 'vm.switch_requested'"
    )] == [False]  # fmt: skip


def test_a_switched_vm_hands_the_members_choice_to_its_successor(outbox: Outbox, fleet: Fleet) -> None:
    desk, scene = outbox.desk, outbox.scene
    old, new = new_vm(), new_vm()
    outbox.ok(outbox.vm(1, old, state="stopped", upgrade=upgrade(outbox)))
    switch(outbox, scene.admin, old)
    desk.execute(
        "INSERT INTO hub.wg_placement (wg_id, device_id, vm_id, set_by, set_at) VALUES (%s, %s, %s, %s, now())",
        desk.wg,
        scene.device.id,
        old,
        scene.admin.id,
    )
    task = desk.create(scene.writer).json()["task"]["task_id"]
    desk.execute(
        "UPDATE hub.task SET placement_device_id = %s, placement_vm_id = %s WHERE id = %s", scene.device.id, old, task
    )
    outbox.ok(outbox.vm(2, new, state="running"), outbox.vm(3, old, state="deleted", replaced_by=new))
    assert stored(outbox, old) == (None, new, None, None)
    assert desk.rows("SELECT vm_id FROM hub.wg_placement WHERE wg_id = %s", desk.wg) == [(new,)]
    # rule E-66: the completed switch (the VM report, handlers_vm, and vmswitch.apply_report) is kept in row_history:
    # the old VM's state, its upgrade and the member's request, and the placement that named it
    changes = [row[2] for row in history(desk.hub.pool, "vm") if row[1] == {"id": old}]
    assert any(change.get("state") == "stopped" for change in changes)
    cleared = [change for change in changes if "switch_requested_by" in change]
    # the request (before: none) and its clearing at the completion (before: the member's request)
    assert [c["switch_requested_by"] for c in cleared] == [None, scene.admin.id]
    assert any(change.get("upgrade") is not None for change in changes)
    assert [row[2] for row in history(desk.hub.pool, "wg_placement")] == [{"vm_id": old}]
    assert desk.rows("SELECT placement_vm_id FROM hub.task WHERE id = %s", task) == [(new,)]
    assert desired(fleet, scene.device)["vm_switch"] == []


def test_malformed_reports_are_rejected() -> None:
    base = {
        "vm_id": "vm-0000000a",
        "wg_id": None,
        "state": "deleted",
        "golden_version": "g1",
        "cpus": 4,
        "memory_mib": 8192,
        "disk_gib": 20,
        "at": "2026-11-21T12:00:00.000Z",
    }
    VmStateBody.model_validate(base)
    # HOT-24: a session that can never be checkpointed, with the checkpoint it would continue from
    impossible = {"reason": "checkpoint_impossible", "session_id": SESSION, "since": "2026-11-21T12:00:00.000Z"}
    for hold in (impossible, {**impossible, "checkpoint_at": "2026-11-20T09:30:00.000Z"}):
        VmStateBody.model_validate(
            {**base, "upgrade": {"golden_version": "g2", "golden_built_at": None, "state": "waiting",
                                 "holds": [hold], "sessions": [SESSION]}}
        )  # fmt: skip
    for bad in (
        {"replaced_by": None},
        {"upgrade": {"golden_version": "g2", "golden_built_at": None, "state": "waiting", "holds": [
            {"reason": "session_active", "session_id": None, "since": "2026-11-21T12:00:00.000Z"}], "sessions": []}},
        {"upgrade": {"golden_version": "g2", "golden_built_at": None, "state": "waiting", "holds": [
            {**impossible, "checkpoint_at": None}], "sessions": []}},
    ):  # fmt: skip
        try:
            VmStateBody.model_validate({**base, **bad})
        except ValueError:
            continue
        raise AssertionError(bad)


def test_a_restore_after_a_switch_is_named_on_the_session(outbox: Outbox) -> None:
    _task, session = outbox.session()
    detail = {"object_id": new_id(), "workspace": "full", "stale": False, "moved": "golden"}
    assert outbox.statuses(
        outbox.audit(1, "session.context_restored", detail, session_id=session, target_id=session)
    ) == [(1, "ok", None)]
    assert outbox.desk.rows("SELECT context_restore, context_reason FROM hub.session WHERE id = %s", session) == [
        ("restored", "golden_switch")
    ]
    partial = {**detail, "workspace": "partial"}
    outbox.ok(outbox.audit(2, "session.context_restored", partial, session_id=session, target_id=session))
    assert outbox.desk.rows("SELECT context_reason FROM hub.session WHERE id = %s", session) == [("workspace_partial",)]
