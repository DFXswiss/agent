"""U-HUB-placement: choosing device and VM, the workgroup default, waiting reasons and the keys of devices assigned
to the whole organization (03-api.md sections 4.5, 4.6, 4.6.2, 6.1; ADR-075 sections 3, 5, 6, 7)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agent_hub.placement import service
from agent_hub.scheduler import jobs, load, settings
from agent_hub.scheduler.core import NoPlacement
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.kept import history
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.tasks.support import CAPACITY, Desk, audit_rows

PER_VM_ONE = {**CAPACITY, "sessions_per_vm": 1}
DERIVED = Path(__file__).parents[4] / "contracts/fixtures/api/workgroup-get.response/valid/derived.json"


@pytest.fixture(autouse=True)
def unbound_settings() -> Iterator[None]:
    settings.unbind()
    yield
    settings.unbind()


def create(desk: Desk, placement: dict[str, Any] | None, actor: Actor | None = None) -> Any:
    who = actor or desk.scene.writer
    task_id = new_id()
    body: dict[str, Any] = {"task_id": task_id, "wg_id": desk.wg, "events": desk.task_events(who, task_id)}
    if placement is not None:
        body["placement"] = placement
    # malformed choices are refused by the hub itself (the contract check of the test client is off for them)
    return who.browser.post("/v1/tasks", json=body, extensions={"contract": False})


def put_default(desk: Desk, device: str | None, vm: str | None, actor: Actor | None = None) -> Any:
    who = actor or desk.scene.writer
    body = {"device_id": device, "vm_id": vm}
    return who.browser.put(f"/v1/workgroups/{desk.wg}/placement", json=body, extensions={"contract": False})


def test_a_chosen_device_holds_for_the_task(desk: Desk) -> None:
    other = desk.scene.other_device.id
    response = create(desk, {"device_id": other})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["task"]["placement"] == {"device_id": other, "vm_id": None}
    assert body["session"]["device_id"] == other
    # rule E-66: the placement (sessions/lifecycle.place) replaced the session's unplaced state; kept in row_history
    session = body["session"]["session_id"]
    kept = [row for row in history(desk.hub.pool, "session") if row[1] == {"id": session}]
    assert [(row[2].get("device_id"), row[2].get("placed_at"), row[3], row[4]) for row in kept] == [
        (None, None, "session", session)
    ]


def test_a_chosen_vm_is_checked_and_named(desk: Desk) -> None:
    vm = desk.vm(desk.scene.other_device, "running")
    body = create(desk, {"device_id": desk.scene.other_device.id, "vm_id": vm}).json()
    assert body["task"]["placement"]["vm_id"] == vm
    assert body["session"]["device_id"] == desk.scene.other_device.id


@pytest.mark.parametrize(
    "case",
    [
        ({"device_id": "stranger"}, 403, "placement_forbidden", "/placement/device_id"),
        ({"device_id": "device", "vm_id": "vm-0000ffff"}, 409, "placement_invalid", "/placement/vm_id"),
        ({"device_id": "device", "vm_id": "vm-1"}, 400, "request_invalid", "/placement/vm_id"),
        ({"device_id": "not-a-uuid"}, 400, "request_invalid", "/placement/device_id"),
    ],
)
def test_nobody_chooses_a_device_that_is_not_assigned(
    desk: Desk, world: World, case: tuple[dict[str, str], int, str, str]
) -> None:
    placement, status, error, pointer = case
    ids = {"stranger": world.device().id, "device": desk.scene.device.id, "not-a-uuid": "nope"}
    chosen = {**placement, "device_id": ids[placement["device_id"]]}
    response = create(desk, chosen)
    assert response.status_code == status
    assert response.json() == {"error": error, "detail": {"pointers": [pointer]}}


AUTOMATIC = {"placement": None, "effective_placement": None, "default_stale": False}


def served(desk: Desk) -> list[dict[str, Any]]:
    """The default as both reads serve it: `placement`, `effective_placement` and `default_stale`."""
    reader = desk.scene.reader.browser
    keys = tuple(AUTOMATIC)
    answers = (reader.get(f"/v1/workgroups/{desk.wg}/placement").json(), reader.get(f"/v1/workgroups/{desk.wg}").json())
    return [{key: answer[key] for key in keys} for answer in answers]


def test_the_workgroup_default_applies_to_new_tasks(desk: Desk) -> None:
    """The default as new tasks get it is the one the reads serve as `effective_placement` (KONZEPT E-58): the hub
    decides it once, `default_stale` says that the stored default no longer holds as stored."""
    other = desk.scene.other_device.id
    found = desk.scene.reader.browser.get(f"/v1/workgroups/{desk.wg}/placement").json()
    assert found == {**AUTOMATIC, "vm_per_task": False}
    vm = desk.vm(desk.scene.other_device, "running")
    stored = put_default(desk, other, vm).json()
    pin = {"device_id": other, "vm_id": vm}
    assert stored == {"placement": pin, "effective_placement": pin, "default_stale": False, "vm_per_task": False}
    assert served(desk) == [{"placement": pin, "effective_placement": pin, "default_stale": False}] * 2
    assert len(audit_rows(desk, "wg.placement")) == 1
    body = create(desk, None).json()
    assert body["task"]["placement"] == pin
    # the VM is gone: the device alone counts
    desk.execute("UPDATE hub.vm SET state = 'deleted' WHERE id = %s", vm)
    alone = {"device_id": other, "vm_id": None}
    assert create(desk, None).json()["task"]["placement"] == alone
    assert served(desk) == [{"placement": pin, "effective_placement": alone, "default_stale": True}] * 2
    # the device is no longer assigned: automatic
    desk.execute("UPDATE hub.wg_device SET unassigned_seq = 99 WHERE device_id = %s", other)
    assert "placement" not in create(desk, None).json()["task"]
    assert served(desk) == [{"placement": pin, "effective_placement": None, "default_stale": True}] * 2
    desk.execute("UPDATE hub.wg_device SET unassigned_seq = NULL WHERE device_id = %s", other)
    assert put_default(desk, None, None).json() == {**AUTOMATIC, "vm_per_task": False}
    assert "placement" not in create(desk, None).json()["task"]
    # rule E-66: the removed default is kept in row_history (by the workgroup); the reads serve automatic
    [(op, key, old, kind, sel)] = history(desk.hub.pool, "wg_placement", "delete")
    assert (op, key, old["device_id"], old["vm_id"], kind, sel) == (
        "delete",
        {"wg_id": desk.wg},
        other,
        vm,
        "wg",
        desk.wg,
    )
    assert served(desk)[0]["placement"] is None


def test_automatic_over_a_default_is_one_request(desk: Desk) -> None:
    """`placement: "automatic"` of `POST /v1/tasks`: the scheduler chooses and the default does not apply - no second
    request; a repetition with the same choice is replayed, one naming another choice is `409 id_conflict`; any other
    text is refused."""
    other = desk.scene.other_device.id
    put_default(desk, other, None)
    task_id = new_id()
    body = {"task_id": task_id, "wg_id": desk.wg, "events": desk.task_events(desk.scene.writer, task_id)}
    browser = desk.scene.writer.browser
    first = browser.post("/v1/tasks", json={**body, "placement": "automatic"})
    assert first.status_code == 200, first.text
    assert "placement" not in first.json()["task"]
    assert not audit_rows(desk, "task.placement")
    again = browser.post("/v1/tasks", json={**body, "placement": "automatic"})
    assert again.json()["replayed"] is True
    assert browser.post("/v1/tasks", json={**body, "placement": {"device_id": other}}).status_code == 409
    assert browser.post("/v1/tasks", json=body).json()["replayed"] is True  # none named: not compared
    fresh = new_id()
    other_text = {"task_id": fresh, "wg_id": desk.wg, "events": desk.task_events(desk.scene.writer, fresh)}
    refused = browser.post("/v1/tasks", json={**other_text, "placement": "anywhere"}, extensions={"contract": False})
    assert refused.status_code == 400


def test_automatic_repeated_over_a_chosen_device_is_a_conflict(desk: Desk) -> None:
    """A task created on a chosen device and repeated with `"automatic"` names another choice: `409 id_conflict`."""
    other = desk.scene.other_device.id
    task_id = new_id()
    body = {"task_id": task_id, "wg_id": desk.wg, "events": desk.task_events(desk.scene.writer, task_id)}
    browser = desk.scene.writer.browser
    assert browser.post("/v1/tasks", json={**body, "placement": {"device_id": other}}).status_code == 200
    assert browser.post("/v1/tasks", json={**body, "placement": "automatic"}).status_code == 409


def test_the_shared_fixture_holds_what_the_hub_serves(desk: Desk) -> None:
    """E-58 (`contracts/fixtures/api/workgroup-get.response/valid/derived.json`, which the web client renders and the
    agent tool prints as well): a default whose VM is gone is served as the fixture's - the device alone, stale."""
    fixture = json.loads(DERIVED.read_text())
    other = desk.scene.other_device.id
    vm = desk.vm(desk.scene.other_device, "running")
    put_default(desk, other, vm)
    desk.execute("UPDATE hub.vm SET state = 'deleted' WHERE id = %s", vm)
    found = served(desk)[1]
    assert found["default_stale"] is fixture["default_stale"] is True
    assert fixture["effective_placement"] == {"device_id": fixture["placement"]["device_id"], "vm_id": None}
    assert found["effective_placement"] == {"device_id": found["placement"]["device_id"], "vm_id": None}
    assert fixture["placement"]["vm_id"] is not None
    assert found["placement"]["vm_id"] == vm


def test_a_test_workgroup_runs_every_task_in_a_vm_of_its_own(desk: Desk) -> None:
    """ADR-112: `vm_per_task` with the workgroup default (absent: unchanged), shown wherever the default is, audited
    with it; a writer only."""
    other = desk.scene.other_device.id
    target = f"/v1/workgroups/{desk.wg}/placement"
    marked = desk.scene.writer.browser.put(target, json={"device_id": None, "vm_id": None, "vm_per_task": True})
    assert marked.json() == {**AUTOMATIC, "vm_per_task": True}
    assert desk.scene.reader.browser.get(target).json() == {**AUTOMATIC, "vm_per_task": True}
    assert desk.scene.reader.browser.get(f"/v1/workgroups/{desk.wg}").json()["vm_per_task"] is True
    # a change of the default device alone keeps the mark
    kept = put_default(desk, other, None).json()
    pin = {"device_id": other, "vm_id": None}
    assert kept == {"placement": pin, "effective_placement": pin, "default_stale": False, "vm_per_task": True}
    off = desk.scene.writer.browser.put(target, json={"device_id": other, "vm_id": None, "vm_per_task": False})
    assert off.json()["vm_per_task"] is False
    details = [row[3]["vm_per_task"] for row in audit_rows(desk, "wg.placement")]
    assert details == [True, True, False]
    # rule E-66: every replaced policy is kept in row_history (by the workgroup); the reads serve the newest
    kept = [row[2].get("vm_per_task") for row in history(desk.hub.pool, "wg_vm_policy")]
    assert kept[-1] is True
    assert {(row[3], row[4]) for row in history(desk.hub.pool, "wg_vm_policy")} == {("wg", desk.wg)}
    assert desk.scene.reader.browser.get(target).json()["vm_per_task"] is False
    refused = desk.scene.reader.browser.put(target, json={"device_id": None, "vm_id": None, "vm_per_task": True})
    assert refused.status_code == 403
    wrong = desk.scene.writer.browser.put(
        target, json={"device_id": None, "vm_id": None, "vm_per_task": "maybe"}, extensions={"contract": False}
    )
    assert wrong.status_code == 400


@pytest.mark.parametrize(
    "case",
    [
        (None, "vm-0000000a", 400, "request_invalid"),
        ("stranger", None, 403, "placement_forbidden"),
        ("device", "vm-0000ffff", 409, "placement_invalid"),
        ("device", "vm-x", 400, "request_invalid"),
    ],
)
def test_a_default_is_checked(desk: Desk, world: World, case: tuple[str | None, str | None, int, str]) -> None:
    device, vm, status, error = case
    ids = {"stranger": world.device().id, "device": desk.scene.device.id}
    response = put_default(desk, None if device is None else ids[device], vm)
    assert response.status_code == status
    assert response.json()["error"] == error


def test_readers_cannot_set_a_default(desk: Desk) -> None:
    response = put_default(desk, desk.scene.device.id, None, desk.scene.reader)
    assert response.status_code == 403


def test_a_chosen_device_that_is_offline_or_full_waits_and_can_be_released(desk: Desk) -> None:
    other = desk.scene.other_device
    desk.offline(other)
    body = create(desk, {"device_id": other.id}).json()
    task = body["task"]["task_id"]
    assert (body["task"]["state"], body["task"]["state_reason"]) == ("scheduling", "placement_offline")
    # the step the countdown offers comes from the hub (contracts/changes/ATTENTION-STATE.md)
    assert body["task"]["waiting_action"] == "automatic"
    desk.online(other, {**CAPACITY, "vm_slots_free": 0, "pool_ready": 0})
    response = desk.scene.writer.browser.put(f"/v1/tasks/{task}/placement", json={"device_id": other.id, "vm_id": None})
    assert response.json()["task"]["state_reason"] == "placement_full"
    assert len(audit_rows(desk, "task.placement")) == 1
    released = desk.scene.writer.browser.put(f"/v1/tasks/{task}/placement", json={"device_id": None, "vm_id": None})
    assert released.status_code == 200
    detail = released.json()["task"]
    assert detail["state"] == "starting"
    assert "placement" not in detail
    assert "waiting_action" not in detail
    session = desk.rows("SELECT device_id FROM hub.session WHERE task_id = %s", task)[0][0]
    assert str(session) == desk.scene.device.id


def test_a_task_choice_is_checked(desk: Desk, world: World) -> None:
    task, _ = desk.started()
    browser = desk.scene.writer.browser
    assert (
        browser.put(f"/v1/tasks/{task}/placement", json={"device_id": None, "vm_id": "vm-0000000a"}).status_code == 400
    )
    stranger = world.device().id
    assert browser.put(f"/v1/tasks/{task}/placement", json={"device_id": stranger, "vm_id": None}).status_code == 403
    reader = desk.scene.reader.browser
    assert reader.put(f"/v1/tasks/{task}/placement", json={"device_id": None, "vm_id": None}).status_code == 403


def test_a_full_vm_of_the_workgroup_gets_a_second_vm_and_no_number_of_vms_bounds_it(desk: Desk) -> None:
    device, other = desk.scene.device, desk.scene.other_device
    desk.offline(other)
    desk.online(device, PER_VM_ONE)
    vm = desk.vm(device, "running")
    task, session = desk.started()
    desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", vm, session)
    # the VM is full (an older runner's one session per VM): a second VM on the same device
    second_task, second = desk.started()
    assert desk.session(second)["device_id"] == device.id
    desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", desk.vm(device, "running"), second)
    # no fixed number of VMs per workgroup (ADR-075 addendum 2): a third VM while the device has a free slot
    body = create(desk, None).json()
    assert body["task"]["state"] == "starting"
    assert desk.session(body["session"]["session_id"])["device_id"] == device.id
    assert {task, second_task}


def test_the_device_state_names_the_chosen_vm_and_never_forbids_a_new_vm(world: World, fleet: Fleet) -> None:
    desk = Desk(org_device_scene(world))
    device = desk.scene.device
    desk.online(device)
    vm = desk.vm(device, "running")
    body = create(desk, {"device_id": device.id, "vm_id": vm}).json()
    sessions = fleet.client(device).get("/v1/device/state").json()["sessions"]
    assert sessions[0]["session_id"] == body["session"]["session_id"]
    assert sessions[0]["vm_id_pref"] == vm
    assert "vm_new_allowed" not in sessions[0]


def org_assigned(desk: Desk, world: World) -> Actor:
    """A device of the org that is assigned to the workgroup only through the organization (rows as the projection
    writes them for `device_assign_org`)."""
    device = world.device()
    world.join(desk.scene.draft, device)
    desk.execute(
        "INSERT INTO hub.org_device (org_id, device_id, assigned_seq, unassigned_seq) VALUES (%s, %s, 50, NULL)",
        desk.org,
        device.id,
    )
    desk.execute(
        "INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq, unassigned_seq) VALUES (%s, %s, 50, NULL)",
        desk.wg,
        device.id,
    )
    return device


def test_a_device_of_the_organization_needs_the_workgroup_key(desk: Desk, world: World) -> None:
    device = org_assigned(desk, world)
    desk.offline(desk.scene.device)
    desk.online(desk.scene.other_device, {**CAPACITY, "vm_slots_free": 0, "pool_ready": 0})
    desk.online(device)
    body = create(desk, None).json()
    assert body["task"]["state_reason"] == "keys_pending"

    def wrap(scope: str, scope_id: str, epoch: int) -> None:
        desk.execute(
            "INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, now())",
            scope,
            scope_id,
            epoch,
            device.id,
            b"w" * 80,
            desk.scene.admin.id,
            b"s" * 64,
        )

    def keys(owner: str | None) -> bool:
        with desk.hub.pool.connection() as connection:
            found = load.with_owner(connection, load.candidates(connection, desk.wg, desk.hub.clock(), 30), owner)
        return {item.device_id: item.keys for item in found}[device.id]

    current = "SELECT max(epoch) FROM hub.scope_epoch WHERE scope = %s AND scope_id = %s"
    wrap("wg", desk.wg, desk.rows(current, "wg", desk.wg)[0][0])
    assert keys(None) is False  # the org key is missing as well
    wrap("org", desk.org, desk.rows(current, "org", desk.org)[0][0])
    assert keys(None) is True
    owner = desk.scene.writer.id
    assert keys(owner) is False  # the owner's credential key has not reached the device
    cred = desk.rows("SELECT max(epoch) FROM hub.key_wrap WHERE scope = 'cred' AND scope_id = %s", owner)[0][0] or 1
    if cred == 1 and not desk.rows("SELECT 1 FROM hub.key_wrap WHERE scope = 'cred' AND scope_id = %s", owner):
        desk.execute(
            "INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)"
            " VALUES ('cred', %s, 1, %s, %s, %s, %s, now())",
            owner,
            owner,
            b"w" * 80,
            owner,
            b"s" * 64,
        )
    wrap("cred", owner, cred)
    assert keys(owner) is True
    # the sweep places the waiting task on the device now
    assert jobs.sweep(desk.hub.app.state.hub) == 1
    assert desk.task(body["task"]["task_id"])["state"] == "starting"


def test_the_lists_show_vms_sessions_and_the_organization_assignment(desk: Desk, world: World) -> None:
    device = org_assigned(desk, world)
    vm = desk.vm(desk.scene.device, "running")
    _, session = desk.started()
    desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", vm, session)
    body = desk.scene.reader.browser.get(f"/v1/workgroups/{desk.wg}").json()
    found = {item["device_id"]: item for item in body["devices"]}
    assert found[device.id]["assigned_via"] == "org"
    assert found[desk.scene.device.id]["vms"] == [
        {"vm_id": vm, "state": "running", "sessions": 1, "golden_version": "golden-1", "upgrade": None}
    ]
    devices = desk.scene.writer.browser.get(f"/v1/orgs/{desk.org}/devices").json()["devices"]
    listed = {item["device_id"]: item for item in devices}
    assert listed[device.id]["assigned_org"] is True
    assert listed[desk.scene.device.id]["vms"] == [{"vm_id": vm, "wg_id": desk.wg, "state": "running", "sessions": 1}]
    # a member who cannot read the workgroup sees no VMs of it
    outsider = world.user()
    world.join(desk.scene.draft, outsider)
    hidden = outsider.browser.get(f"/v1/orgs/{desk.org}/devices").json()["devices"]
    assert all(item["vms"] == [] for item in hidden)


def test_without_any_device_the_reason_names_who_can_help(desk: Desk, world: World) -> None:
    with desk.hub.pool.connection() as connection:
        assert load.without_device(connection, desk.wg) == NoPlacement("no_device")
        assert load.without_device(connection, new_id()) == NoPlacement("no_device")
        assert load.task_pin(connection, new_id()) is None
    desk.execute("UPDATE hub.device SET state = 'decertified' WHERE kind = 'org'")
    with desk.hub.pool.connection() as connection:
        assert load.without_device(connection, desk.wg) == NoPlacement("platform_access_required")
    desk.execute("UPDATE hub.org SET platform_access = true WHERE id = %s", desk.org)
    with desk.hub.pool.connection() as connection:
        assert load.without_device(connection, desk.wg) == NoPlacement("no_device")


def certify(desk: Desk, device: Actor) -> None:
    """A central certificate names `device` (`hub.central_certificate`; any row counts, valid or not)."""
    desk.execute(
        "INSERT INTO hub.central_certificate (device_id, seq, sig, created_at) VALUES (%s, 0, %s, %s)",
        device.id,
        bytes(64),
        desk.hub.clock(),
    )


def test_a_central_executor_is_never_chosen(desk: Desk) -> None:
    """A device a central certificate names is no candidate (E-62, ADR-538 section 1), as for the scheduler: a new
    choice of it is refused like any other non-candidate - for a new task, a task's choice and the default."""
    other = desk.scene.other_device
    task, _ = desk.started()
    certify(desk, other)
    refused = create(desk, {"device_id": other.id})
    assert refused.status_code == 403
    assert refused.json() == {"error": "placement_forbidden", "detail": {"pointers": ["/placement/device_id"]}}
    browser = desk.scene.writer.browser
    chosen = browser.put(f"/v1/tasks/{task}/placement", json={"device_id": other.id, "vm_id": None})
    assert (chosen.status_code, chosen.json()["error"]) == (403, "placement_forbidden")
    stored = put_default(desk, other.id, None)
    assert (stored.status_code, stored.json()["error"]) == (403, "placement_forbidden")
    assert not audit_rows(desk, "task.placement")
    assert not audit_rows(desk, "wg.placement")
    with desk.hub.pool.connection() as connection:
        assert not service.is_candidate(connection, desk.wg, other.id)
        assert service.is_candidate(connection, desk.wg, desk.scene.device.id)


def test_a_stored_default_naming_a_central_executor_is_ignored(desk: Desk) -> None:
    """A default stored before its device became a central executor no longer holds: new tasks are placed
    automatically, the reads serve it as stale, and sending it again is refused like a new choice."""
    other = desk.scene.other_device
    pin = {"device_id": other.id, "vm_id": None}
    assert put_default(desk, other.id, None).status_code == 200
    certify(desk, other)
    assert served(desk) == [{"placement": pin, "effective_placement": None, "default_stale": True}] * 2
    body = create(desk, None).json()
    assert "placement" not in body["task"]
    assert body["session"]["device_id"] == desk.scene.device.id
    assert put_default(desk, other.id, None).status_code == 403


def test_a_chosen_device_that_is_no_longer_assigned_counts_as_automatic(desk: Desk) -> None:
    other = desk.scene.other_device
    body = create(desk, {"device_id": other.id}).json()
    assert body["session"]["device_id"] == other.id
    desk.execute("UPDATE hub.wg_device SET unassigned_seq = 99 WHERE device_id = %s", other.id)
    with desk.hub.pool.connection() as connection:
        found = load.candidates(connection, desk.wg, desk.hub.clock(), 30)
        pin = load.task_pin(connection, body["task"]["task_id"])
    assert pin == load.Pin(other.id)
    assert load.pinned(found, pin) == (found, False)
