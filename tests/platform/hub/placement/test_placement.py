"""U-HUB-placement: choosing device and VM, the workgroup without a default device, waiting reasons and the keys of
devices assigned to the whole organization (03-api.md sections 4.5, 4.6, 4.6.2, 6.1; ADR-075 sections 3, 5, 6, 7 as
rules E-78 and E-79 change section 6: only a platform operator places a single task by hand, a chosen device is a
preference, a workgroup has no default device)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agent_hub.agents import orchestrator
from agent_hub.device.features import LOG_POLICY
from agent_hub.placement import service
from agent_hub.scheduler import jobs, load, settings
from agent_hub.scheduler.core import NoPlacement, Placement
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.kept import history
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.tasks.support import CAPACITY, Desk, audit_rows

NO_FREE_RAM = {**CAPACITY, "memory_measured_free_mib": 0, "memory_free_mib": 0}
"""A device that is full by the rule of ADR-2928 (point 2): its measured free RAM holds no new session VM (8192 MiB on
the M6 of the scene, `full(memory …)`). No count of free slots or pool VMs makes a device full (point 5)."""
DERIVED = Path(__file__).parents[4] / "contracts/fixtures/api/workgroup-get.response/valid/derived.json"


@pytest.fixture(autouse=True)
def unbound_settings() -> Iterator[None]:
    settings.unbind()
    yield
    settings.unbind()


def grant_operator(desk: Desk, fleet: Fleet, user: Actor, role: str = "operator") -> None:
    """The root grants `user` a platform role (every device announced `log.policy`, ADR-079)."""
    desk.execute("UPDATE hub.device SET features = array_append(features, %s)", LOG_POLICY)
    fleet.platform.ensure_root()
    fleet.platform.post({"type": "role_grant", "subject": user.id, "role": role})


def operator_choice(desk: Desk, fleet: Fleet, task: str, device: str) -> None:
    """The workgroup's writer, made a platform operator, chooses `device` for `task` (`PUT /v1/tasks/{task}/placement`:
    the stored choice and its `task.placement` row, which `load.task_pin` reads)."""
    grant_operator(desk, fleet, desk.scene.writer)
    response = desk.scene.writer.browser.put(f"/v1/tasks/{task}/placement", json={"device_id": device, "vm_id": None})
    assert response.status_code == 200, response.text
    with desk.hub.pool.connection() as connection:
        assert load.task_pin(connection, task) == load.Pin(device)


@pytest.fixture
def operator(desk: Desk, fleet: Fleet) -> Desk:
    """The desk whose writer is also a platform operator (rule E-78 point 6)."""
    grant_operator(desk, fleet, desk.scene.writer)
    return desk


def create(desk: Desk, placement: dict[str, Any] | str | None, actor: Actor | None = None) -> Any:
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


def store_default(desk: Desk, device: str, vm: str | None = None) -> None:
    """A default stored before rule E-78 (no route stores one any more)."""
    desk.execute(
        "INSERT INTO hub.wg_placement (wg_id, device_id, vm_id, set_by, set_at) VALUES (%s, %s, %s, %s, now())",
        desk.wg,
        device,
        vm,
        desk.scene.writer.id,
    )


FORBIDDEN = {"error": "placement_forbidden", "detail": {"pointers": ["/placement/device_id"]}}


def test_only_a_platform_operator_chooses_a_device(desk: Desk, fleet: Fleet) -> None:
    """Rule E-78 point 6 and E-79 point 4: a member, an org admin and an `inviter` choose no device, also not for their
    own task; "automatic" stays open to them. A platform operator does."""
    other = desk.scene.other_device.id
    for who in (desk.scene.writer, desk.scene.admin):
        refused = create(desk, {"device_id": other}, who)
        assert (refused.status_code, refused.json()) == (403, FORBIDDEN)
    inviter = desk.scene.writer
    grant_operator(desk, fleet, inviter, "inviter")
    assert create(desk, {"device_id": other}, inviter).status_code == 403
    task, _ = desk.started()
    browser = desk.scene.writer.browser
    chosen = browser.put(f"/v1/tasks/{task}/placement", json={"device_id": other, "vm_id": None})
    assert (chosen.status_code, chosen.json()["error"]) == (403, "placement_forbidden")
    assert browser.put(f"/v1/tasks/{task}/placement", json={"device_id": None, "vm_id": None}).status_code == 200
    assert create(desk, "automatic").status_code == 200
    assert not [row for row in audit_rows(desk, "task.placement") if row[3]["device_id"] is not None]
    grant_operator(desk, fleet, desk.scene.writer)
    # both devices with room to spare, so the sessions placed above leave neither strained (whatever the ID order)
    for device in (desk.scene.device, desk.scene.other_device):
        desk.online(device, {**CAPACITY, "pool_ready": 4})
    response = create(desk, {"device_id": other})
    body = desk.placed(response)
    assert body["task"]["placement"] == {"device_id": other, "vm_id": None}
    assert body["session"]["device_id"] == other
    # rule E-66: the placement (sessions/lifecycle.place) replaced the session's unplaced state; kept in row_history
    session = body["session"]["session_id"]
    kept = [row for row in history(desk.hub.pool, "session") if row[1] == {"id": session}]
    assert [(row[2].get("device_id"), row[2].get("placed_at"), row[3], row[4]) for row in kept] == [
        (None, None, "session", session)
    ]
    with desk.hub.pool.connection() as connection:
        assert not service.is_candidate(connection, desk.wg, new_id())


def test_a_start_of_a_task_prefers_the_device_that_keeps_its_parked_orchestrator(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-940 section 7 (amendment of 2026-12-24): every placement of a task's session prefers the device that keeps
    the sealed state of its parked orchestrator, whichever it is; it is never the only candidate (rule E-78 point 6),
    and a start without a task asks nothing."""
    task, _ = desk.started()
    devices = [desk.scene.device, desk.scene.other_device]
    for device in devices:
        desk.online(device, {**CAPACITY, "pool_ready": 4})
    owner, kept = desk.scene.writer.id, [devices[0].id]
    asked: list[tuple[str, str]] = []

    def parked(_connection: Any, of: Any, by: Any, _now: Any) -> str:
        asked.append((str(of), str(by)))
        return kept[0]

    monkeypatch.setattr(orchestrator, "parked_device", parked)
    with desk.hub.pool.connection() as connection, connection.transaction():
        now = desk.hub.clock()
        for device in devices:
            kept[0] = device.id
            decision = load.decide(connection, desk.wg, now, 60, owner=owner, task=task)
            assert isinstance(decision, Placement)
            assert decision.device_id == device.id
        assert set(asked) == {(task, owner)}
        asked.clear()
        assert isinstance(load.decide(connection, desk.wg, now, 60, owner=owner), Placement)
        assert asked == []
    desk.execute(
        "UPDATE hub.device SET placement_paused_at = now(), placement_paused_by = %s,"
        " placement_pause_reason = 'maintenance' WHERE id = %s",
        owner,
        devices[1].id,
    )
    with desk.hub.pool.connection() as connection, connection.transaction():
        decision = load.decide(connection, desk.wg, now, 60, owner=owner, task=task)
        assert isinstance(decision, Placement)
        assert decision.device_id == devices[0].id  # the device with the state takes nothing: the other one


def test_a_chosen_vm_is_checked_and_named(operator: Desk) -> None:
    desk = operator
    vm = desk.vm(desk.scene.other_device, "running")
    body = desk.placed(create(desk, {"device_id": desk.scene.other_device.id, "vm_id": vm}))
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
    operator: Desk, world: World, case: tuple[dict[str, str], int, str, str]
) -> None:
    desk = operator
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


def test_a_workgroup_has_no_default_device(operator: Desk) -> None:
    """Rule E-78 point 6: no route stores a default device, not for an operator either; one stored before is served as
    stale and never applied; clearing it is audited and kept in row_history (E-66)."""
    desk = operator
    other = desk.scene.other_device.id
    found = desk.scene.reader.browser.get(f"/v1/workgroups/{desk.wg}/placement").json()
    assert found == {**AUTOMATIC, "vm_per_task": False, "session_vm_cpus": 4}
    refused = put_default(desk, other, None)
    assert (refused.status_code, refused.json()) == (
        403,
        {"error": "placement_forbidden", "detail": {"pointers": ["/device_id"]}},
    )
    assert not audit_rows(desk, "wg.placement")
    vm = desk.full_vm(desk.scene.other_device)
    store_default(desk, other, vm)
    pin = {"device_id": other, "vm_id": vm}
    assert served(desk) == [{"placement": pin, "effective_placement": None, "default_stale": True}] * 2
    # never applied: the new task is placed automatically, on the device with the lowest score
    desk.online(desk.scene.device, load=(1, 1))
    desk.online(desk.scene.other_device, load=(90, 90))
    body = desk.placed(create(desk, None))
    assert "placement" not in body["task"]
    assert body["session"]["device_id"] == desk.scene.device.id
    assert put_default(desk, None, None).json() == {**AUTOMATIC, "vm_per_task": False, "session_vm_cpus": 4}
    assert len(audit_rows(desk, "wg.placement")) == 1
    [(op, key, old, kind, sel)] = history(desk.hub.pool, "wg_placement", "delete")
    assert (op, key, old["device_id"], old["vm_id"], kind, sel) == (
        "delete",
        {"wg_id": desk.wg},
        other,
        vm,
        "wg",
        desk.wg,
    )
    assert served(desk) == [AUTOMATIC] * 2


def test_automatic_is_one_request(operator: Desk) -> None:
    """`placement: "automatic"` of `POST /v1/tasks`: the scheduler chooses - no second request; a repetition with the
    same choice is replayed, one naming another choice is `409 id_conflict`; any other text is refused."""
    desk = operator
    other = desk.scene.other_device.id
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


def test_automatic_repeated_over_a_chosen_device_is_a_conflict(operator: Desk) -> None:
    """A task created on a chosen device and repeated with `"automatic"` names another choice: `409 id_conflict`."""
    desk = operator
    other = desk.scene.other_device.id
    task_id = new_id()
    body = {"task_id": task_id, "wg_id": desk.wg, "events": desk.task_events(desk.scene.writer, task_id)}
    browser = desk.scene.writer.browser
    assert browser.post("/v1/tasks", json={**body, "placement": {"device_id": other}}).status_code == 200
    assert browser.post("/v1/tasks", json={**body, "placement": "automatic"}).status_code == 409


def test_the_shared_fixture_holds_what_the_hub_serves(desk: Desk) -> None:
    """E-58 (`contracts/fixtures/api/workgroup-get.response/valid/derived.json`, which the web client renders and the
    agent tool prints as well): a stored default is served as the fixture's - never applied, stale."""
    fixture = json.loads(DERIVED.read_text())
    other = desk.scene.other_device.id
    vm = desk.full_vm(desk.scene.other_device)
    store_default(desk, other, vm)
    found = served(desk)[1]
    assert found["default_stale"] is fixture["default_stale"] is True
    assert found["effective_placement"] is fixture["effective_placement"] is None
    assert fixture["placement"]["vm_id"] is not None
    assert found["placement"] == {"device_id": other, "vm_id": vm}


def test_a_test_workgroup_runs_every_task_in_a_vm_of_its_own(desk: Desk) -> None:
    """ADR-112: `vm_per_task` with the placement route (absent: unchanged), shown wherever the placement is, audited;
    a writer only."""
    target = f"/v1/workgroups/{desk.wg}/placement"
    marked = desk.scene.writer.browser.put(target, json={"device_id": None, "vm_id": None, "vm_per_task": True})
    assert marked.json() == {**AUTOMATIC, "vm_per_task": True, "session_vm_cpus": 4}
    assert desk.scene.reader.browser.get(target).json() == {**AUTOMATIC, "vm_per_task": True, "session_vm_cpus": 4}
    assert desk.scene.reader.browser.get(f"/v1/workgroups/{desk.wg}").json()["vm_per_task"] is True
    # without the switch the mark is kept
    assert put_default(desk, None, None).json()["vm_per_task"] is True
    off = desk.scene.writer.browser.put(target, json={"device_id": None, "vm_id": None, "vm_per_task": False})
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
    # a device refused with the switch: nothing of the request is kept
    both = desk.scene.writer.browser.put(
        target, json={"device_id": desk.scene.device.id, "vm_id": None, "vm_per_task": True}
    )
    assert both.status_code == 403
    assert desk.scene.reader.browser.get(target).json()["vm_per_task"] is False


@pytest.mark.parametrize(
    "case",
    [
        (None, "vm-0000000a", 400, "request_invalid"),
        ("stranger", None, 403, "placement_forbidden"),
        ("device", None, 403, "placement_forbidden"),
        ("device", "vm-0000ffff", 403, "placement_forbidden"),
        ("device", "vm-x", 400, "request_invalid"),
    ],
)
def test_a_default_is_refused(operator: Desk, world: World, case: tuple[str | None, str | None, int, str]) -> None:
    desk = operator
    device, vm, status, error = case
    ids = {"stranger": world.device().id, "device": desk.scene.device.id}
    response = put_default(desk, None if device is None else ids[device], vm)
    assert response.status_code == status
    assert response.json()["error"] == error


def test_readers_cannot_set_a_placement(desk: Desk) -> None:
    response = put_default(desk, None, None, desk.scene.reader)
    assert response.status_code == 403


def test_a_chosen_device_that_cannot_take_the_task_is_left(operator: Desk) -> None:
    """Rule E-78 point 6: an offline or full chosen device keeps nothing waiting; the task starts on another device and
    keeps its choice for a later session."""
    desk = operator
    other = desk.scene.other_device
    desk.offline(other)
    body = desk.placed(create(desk, {"device_id": other.id}))
    task = body["task"]["task_id"]
    assert body["task"]["state"] == "starting"
    assert body["task"]["placement"] == {"device_id": other.id, "vm_id": None}
    assert "waiting_action" not in body["task"]
    assert body["session"]["device_id"] == desk.scene.device.id
    desk.online(other, NO_FREE_RAM)
    full = desk.placed(create(desk, {"device_id": other.id}))
    assert full["session"]["device_id"] == desk.scene.device.id
    response = desk.scene.writer.browser.put(f"/v1/tasks/{task}/placement", json={"device_id": other.id, "vm_id": None})
    assert response.status_code == 200
    # the two creations with a device and the change: each a `task.placement` row (the row `load.task_pin` reads)
    assert len(audit_rows(desk, "task.placement")) == 3
    released = desk.scene.writer.browser.put(f"/v1/tasks/{task}/placement", json={"device_id": None, "vm_id": None})
    assert released.status_code == 200
    assert "placement" not in released.json()["task"]


def test_a_task_choice_is_checked(operator: Desk, world: World) -> None:
    desk = operator
    task, _ = desk.started()
    browser = desk.scene.writer.browser
    assert (
        browser.put(f"/v1/tasks/{task}/placement", json={"device_id": None, "vm_id": "vm-0000000a"}).status_code == 400
    )
    stranger = world.device().id
    assert browser.put(f"/v1/tasks/{task}/placement", json={"device_id": stranger, "vm_id": None}).status_code == 403
    reader = desk.scene.reader.browser
    assert reader.put(f"/v1/tasks/{task}/placement", json={"device_id": None, "vm_id": None}).status_code == 403


def test_a_workgroup_gets_a_second_and_a_third_vm_and_no_number_of_vms_bounds_it(desk: Desk) -> None:
    device, other = desk.scene.device, desk.scene.other_device
    desk.offline(other)
    desk.online(device, CAPACITY)
    vm = desk.vm(device, "running")
    task, session = desk.started()
    desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", vm, session)
    # a second session on the same device
    second_task, second = desk.started()
    assert desk.session(second)["device_id"] == device.id
    desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", desk.vm(device, "running"), second)
    # no fixed number of VMs per workgroup (ADR-075 addendum 2): a third VM while the device has the room
    body = desk.placed(create(desk, None))
    assert body["task"]["state"] == "starting"
    assert body["session"]["device_id"] == device.id
    assert {task, second_task}


def test_the_device_state_names_the_chosen_vm_and_never_forbids_a_new_vm(world: World, fleet: Fleet) -> None:
    desk = Desk(org_device_scene(world))
    grant_operator(desk, fleet, desk.scene.writer)
    device = desk.scene.device
    desk.online(device)
    vm = desk.full_vm(device)  # not a VM the hub names on its own (ADR-3028)
    body = create(desk, {"device_id": device.id, "vm_id": vm}).json()
    sessions = fleet.client(device).get("/v1/device/state").json()["sessions"]
    assert sessions[0]["session_id"] == body["session"]["session_id"]
    assert sessions[0]["vm_id_pref"] == vm
    assert "vm_new_allowed" not in sessions[0]
    # the operator's role revoked: the stored VM counts as no choice any more (rule E-78, `load.task_pin`)
    fleet.platform.post({"type": "role_revoke", "subject": desk.scene.writer.id, "role": "operator"})
    sessions = fleet.client(device).get("/v1/device/state").json()["sessions"]
    assert "vm_id_pref" not in sessions[0]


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
    desk.online(desk.scene.other_device, NO_FREE_RAM)
    desk.online(device)
    body = desk.placed(create(desk, None))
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
    state = desk.rows("SELECT state FROM hub.session WHERE id = %s", session)[0][0]
    stand = {
        "golden_version": "golden-1",
        "outdated": False,
        "sessions": {state: 1},
        "stopped_at": None,
        "disk_used_bytes": None,
        "holds": [],
    }
    assert found[desk.scene.device.id]["vms"] == [
        {"vm_id": vm, "state": "running", "sessions": 1, "stand": stand, "golden_version": "golden-1", "upgrade": None}
    ]
    devices = desk.scene.writer.browser.get(f"/v1/orgs/{desk.org}/devices").json()["devices"]
    listed = {item["device_id"]: item for item in devices}
    assert listed[device.id]["assigned_org"] is True
    assert listed[desk.scene.device.id]["vms"] == [
        {"vm_id": vm, "wg_id": desk.wg, "state": "running", "sessions": 1, "stand": stand}
    ]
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


def test_a_central_executor_is_never_chosen(operator: Desk) -> None:
    """A device a central certificate names is no candidate (E-62, ADR-538 section 1), as for the scheduler: a choice of
    it is refused like any other non-candidate, also by an operator - for a new task and a task's choice."""
    desk = operator
    other = desk.scene.other_device
    task, _ = desk.started()
    certify(desk, other)
    refused = create(desk, {"device_id": other.id})
    assert (refused.status_code, refused.json()) == (403, FORBIDDEN)
    browser = desk.scene.writer.browser
    chosen = browser.put(f"/v1/tasks/{task}/placement", json={"device_id": other.id, "vm_id": None})
    assert (chosen.status_code, chosen.json()["error"]) == (403, "placement_forbidden")
    assert not audit_rows(desk, "task.placement")
    with desk.hub.pool.connection() as connection:
        assert not service.is_candidate(connection, desk.wg, other.id)
        assert service.is_candidate(connection, desk.wg, desk.scene.device.id)


def test_a_chosen_device_that_is_no_longer_assigned_counts_as_automatic(operator: Desk) -> None:
    desk = operator
    other = desk.scene.other_device
    body = desk.placed(create(desk, {"device_id": other.id}))
    assert body["session"]["device_id"] == other.id
    desk.execute("UPDATE hub.wg_device SET unassigned_seq = 99 WHERE device_id = %s", other.id)
    with desk.hub.pool.connection() as connection:
        found = load.candidates(connection, desk.wg, desk.hub.clock(), 30)
        pin = load.task_pin(connection, body["task"]["task_id"])
    assert pin == load.Pin(other.id)
    assert load.pinned(found, pin) == (found, None)


def test_only_a_choice_an_operator_stored_counts(desk: Desk, fleet: Fleet) -> None:
    """Rule E-79 point 4 for stored data: a device a member stored on a task before rule E-78 counts as no choice; a
    choice of an operator counts while that person holds the role (the newest `task.create`/`task.placement` row)."""
    other = desk.scene.other_device.id
    task, _session = desk.started()
    desk.execute("UPDATE hub.task SET placement_device_id = %s WHERE id = %s", other, task)  # a member's old choice

    def pin() -> load.Pin | None:
        with desk.hub.pool.connection() as connection:
            return load.task_pin(connection, task)

    assert pin() is None
    grant_operator(desk, fleet, desk.scene.writer)
    assert pin() is None  # the role now does not make the member's old choice the operator's
    put = desk.scene.writer.browser.put(f"/v1/tasks/{task}/placement", json={"device_id": other, "vm_id": None})
    assert put.status_code == 200, put.text
    assert pin() == load.Pin(other)
    fleet.platform.post({"type": "role_revoke", "subject": desk.scene.writer.id, "role": "operator"})
    assert pin() is None
    # a new task an operator created with a device counts from its creation
    grant_operator(desk, fleet, desk.scene.writer)
    created = create(desk, {"device_id": other}).json()["task"]["task_id"]
    with desk.hub.pool.connection() as connection:
        assert load.task_pin(connection, created) == load.Pin(other)


def test_a_chosen_device_is_one_candidate_among_all(operator: Desk) -> None:
    """`load.pinned` keeps every candidate and marks the chosen one (with its live VM only)."""
    desk = operator
    vm = desk.vm(desk.scene.other_device, "running")
    with desk.hub.pool.connection() as connection:
        found = load.candidates(connection, desk.wg, desk.hub.clock(), 30)
    marked, preferred = load.pinned(found, load.Pin(desk.scene.other_device.id, vm))
    assert preferred == desk.scene.other_device.id
    assert [item.device_id for item in marked] == [item.device_id for item in found]
    assert {item.device_id: item.pinned_vm for item in marked} == {
        item.device_id: (vm if item.device_id == preferred else None) for item in found
    }
    gone, _ = load.pinned(found, load.Pin(desk.scene.other_device.id, "vm-0000dead"))
    assert all(item.pinned_vm is None for item in gone)
