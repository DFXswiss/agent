"""U-HUB-tasks (local sessions, E-47, ADR-308): `POST /v1/tasks` with `local: true` on the caller's own Mac, the
device-state section `local_sessions`, `POST /v1/sessions/{session}/input` with the event kind `session.input`, and the
prompts a live local session refuses."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from agent_hub.db.migrate import default_directory
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.device.support import Fleet, new_device
from tests.platform.hub.events.support import Json
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import Desk, audit_rows, hints


def _enrolled_by(desk: Desk, device: Actor, user: Actor) -> None:
    """The device's enrollment through a device invitation `user` created (ADR-074)."""
    invite = "inv-" + new_id()
    now = desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.invite (id, scope, kind, org_id, log_seq, created_by, created_at, expires_at)"
        " VALUES (%s, 'org', 'device', %s, 1, %s, %s, %s)",
        invite,
        desk.org,
        user.id,
        now,
        now + timedelta(hours=1),
    )
    desk.execute(
        "INSERT INTO hub.device_enrollment (invite_id, device_id, request, created_at) VALUES (%s, %s, '{}', %s)",
        invite,
        device.id,
        now,
    )


def _local(desk: Desk, actor: Actor, *, task: str | None = None, device: Actor | None = None, **extra: Any) -> Any:
    task_id = task or new_id()
    meta = desk.scene.wg_event(actor, "task.meta", task=task_id, scope_id=desk.wg, wg=desk.wg)
    body = {
        "task_id": task_id,
        "wg_id": desk.wg,
        "events": [meta],
        "placement": {"device_id": (device or desk.scene.device).id},
        "local_session": True,
        **extra,
    }
    return actor.browser.post("/v1/tasks", json=body), meta


def _started(desk: Desk) -> tuple[str, str]:
    _enrolled_by(desk, desk.scene.device, desk.scene.writer)
    response, _ = _local(desk, desk.scene.writer)
    assert response.status_code == 200, response.text
    body = response.json()
    return body["task"]["task_id"], body["session"]["session_id"]


def _input(desk: Desk, actor: Actor, task: str, session: str, **extra: Any) -> Json:
    fields = {"task": task, "session": session, "scope_id": desk.wg, "wg": desk.wg, **extra}
    return desk.scene.wg_event(actor, "session.input", **fields)


def test_a_local_task_starts_its_session_on_the_own_mac(desk: Desk, published: MemoryPublisher) -> None:
    _enrolled_by(desk, desk.scene.device, desk.scene.writer)
    published.clear()
    response, meta = _local(desk, desk.scene.writer)
    assert response.status_code == 200, response.text
    body = response.json()
    session = body["session"]
    assert (session["state"], session["device_id"]) == ("requested", desk.scene.device.id)
    row = desk.session(session["session_id"])
    assert (row["local_session"], row["triggered_by"]) == (True, desk.scene.writer.id)
    assert hints(published, desk.scene.device, "session.start") == [
        {"type": "session.start", "session_id": session["session_id"]}
    ]
    assert audit_rows(desk, "task.create")[-1][3] == {"origin": "browser", "local": True}
    # no placement is kept on the task: a later platform session is placed as for every task
    task = body["task"]["task_id"]
    assert desk.rows("SELECT placement_device_id FROM hub.task WHERE id = %s", task) == [(None,)]
    # the same request again answers the task; another device or no `local` is a conflict
    again = desk.scene.writer.browser.post(
        "/v1/tasks",
        json={
            "task_id": task,
            "wg_id": desk.wg,
            "events": [meta],
            "placement": {"device_id": desk.scene.device.id},
            "local_session": True,
        },
    )
    assert (again.status_code, again.json()["replayed"]) == (200, True)
    other = desk.scene.writer.browser.post(
        "/v1/tasks",
        json={
            "task_id": task,
            "wg_id": desk.wg,
            "events": [meta],
            "placement": {"device_id": desk.scene.other_device.id},
            "local_session": True,
        },
    )
    assert (other.status_code, other.json()) == (409, {"error": "id_conflict"})
    plain = desk.scene.writer.browser.post("/v1/tasks", json={"task_id": task, "wg_id": desk.wg, "events": [meta]})
    assert (plain.status_code, plain.json()) == (409, {"error": "id_conflict"})


def test_a_platform_task_replayed_as_local_is_a_conflict(desk: Desk) -> None:
    desk.online(desk.scene.device)
    task = new_id()
    created = desk.create(desk.scene.writer, task)
    assert created.status_code == 200, created.text
    _enrolled_by(desk, desk.scene.device, desk.scene.writer)
    response, _ = _local(desk, desk.scene.writer, task=task)
    assert (response.status_code, response.json()) == (409, {"error": "id_conflict"})


@pytest.mark.parametrize(
    "change",
    [
        {"events": "two"},
        {"placement": None},
        {"placement": {"vm_id": "vm-0000abcd"}},
        {"analysis": {"scope": "wg"}},
    ],
)
def test_a_local_task_refuses_other_forms(desk: Desk, change: dict[str, Any]) -> None:
    writer = desk.scene.writer
    task = new_id()
    body: dict[str, Any] = {
        "task_id": task,
        "wg_id": desk.wg,
        "events": desk.task_events(writer, task)[:1],
        "placement": {"device_id": desk.scene.device.id},
        "local_session": True,
    }
    if change.get("events") == "two":
        body["events"] = desk.task_events(writer, task)
    elif "placement" in change and change["placement"] is None:
        del body["placement"]
    elif "placement" in change:
        body["placement"] = {"device_id": desk.scene.device.id, **change["placement"]}
    else:
        body.update(change)
    response = writer.browser.post("/v1/tasks", json=body, extensions={"contract": False})
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["pointers"] == ["/local"]


def test_a_local_task_runs_only_on_a_device_the_caller_enrolled(desk: Desk) -> None:
    # not enrolled through an invitation at all, enrolled by somebody else, not assigned, not active
    response, _ = _local(desk, desk.scene.writer)
    assert (response.status_code, response.json()["error"]) == (403, "placement_forbidden")
    _enrolled_by(desk, desk.scene.other_device, desk.scene.admin)
    response, _ = _local(desk, desk.scene.writer, device=desk.scene.other_device)
    assert (response.status_code, response.json()["error"]) == (403, "placement_forbidden")
    _enrolled_by(desk, desk.scene.device, desk.scene.writer)
    desk.execute("UPDATE hub.wg_device SET unassigned_seq = 999 WHERE device_id = %s", desk.scene.device.id)
    response, _ = _local(desk, desk.scene.writer)
    assert (response.status_code, response.json()["error"]) == (403, "placement_forbidden")


def _mac_added(desk: Desk, fleet: Fleet) -> tuple[Actor, str]:
    """The path of `agent-platform device add --this-computer` (ADR-074): the person creates the device invitation of
    the workgroup, the Mac enrolls with it through `POST /v1/device/enroll` (org) - no row is written by hand."""
    mac = new_device()
    found = fleet.org_invite(desk.scene.draft, {desk.wg: "device"})
    enrolled = fleet.enroll_org(desk.scene.draft, mac, found)
    assert enrolled.status_code == 200, enrolled.text
    return mac, found.invite_id


def test_a_mac_added_as_a_device_takes_the_local_session_of_the_person_who_added_it(desk: Desk, fleet: Fleet) -> None:
    mac, invite = _mac_added(desk, fleet)
    rows = desk.rows(
        "SELECT invite_id, request->>'os', request->>'arch', certified_at IS NOT NULL FROM hub.device_enrollment"
        " WHERE device_id = %s",
        mac.id,
    )
    assert rows == [(invite, "linux", "arm64", True)]
    # the invitation's creator (the org's founder in this scene) starts the local session: accepted
    response, _ = _local(desk, desk.scene.admin, device=mac)
    assert response.status_code == 200, response.text
    assert response.json()["session"]["device_id"] == mac.id
    # another person of the workgroup may not run a local session on it
    response, _ = _local(desk, desk.scene.writer, device=mac)
    assert (response.status_code, response.json()["error"]) == (403, "placement_forbidden")
    # an org enrollment row never reaches the platform's certification list
    assert desk.rows("SELECT count(*) FROM hub.device_enrollment WHERE certified_at IS NULL") == [(0,)]


def test_the_migration_adds_the_enrollment_of_a_mac_added_before(desk: Desk, fleet: Fleet) -> None:
    mac, invite = _mac_added(desk, fleet)
    desk.execute("DELETE FROM hub.device_enrollment WHERE device_id = %s", mac.id)  # as the older hub left it
    response, _ = _local(desk, desk.scene.admin, device=mac)
    assert (response.status_code, response.json()["error"]) == (403, "placement_forbidden")
    text = default_directory().joinpath("0052_org_device_enrollment.sql").read_text(encoding="utf-8")
    desk.execute(text)
    desk.execute(text)  # a second run changes nothing
    rows = desk.rows(
        "SELECT invite_id, request->>'kind', request->>'os', created_at = certified_at FROM hub.device_enrollment"
        " WHERE device_id = %s",
        mac.id,
    )
    assert rows == [(invite, "org", "linux", True)]
    response, _ = _local(desk, desk.scene.admin, device=mac)
    assert response.status_code == 200, response.text


def test_the_device_state_lists_local_sessions_apart(desk: Desk, fleet: Fleet) -> None:
    task, session = _started(desk)
    # bound to the org as an org enrollment stores it, so that it passes the device resolver
    desk.execute("UPDATE hub.device SET owner_org = %s WHERE id = %s", desk.org, desk.scene.device.id)
    state = fleet.client(desk.scene.device).get("/v1/device/state")
    assert state.status_code == 200, state.text
    body = state.json()
    assert all(item["session_id"] != session for item in body["sessions"])
    assert body["local_sessions"] == [
        {
            "session_id": session,
            "task_id": task,
            "org_id": desk.org,
            "wg_id": desk.wg,
            "state": "requested",
            "owner_id": desk.scene.writer.id,
        }
    ]
    desk.transition(session, "working")
    desk.transition(session, "stopped")
    assert fleet.client(desk.scene.device).get("/v1/device/state").json()["local_sessions"] == []


def test_the_starter_types_into_a_live_local_session(desk: Desk) -> None:
    task, session = _started(desk)
    event = _input(desk, desk.scene.writer, task, session)
    response = desk.scene.writer.browser.post(f"/v1/sessions/{session}/input", json={"event": event})
    assert response.status_code == 200, response.text
    seq = response.json()["scope_seq"]
    assert desk.rows("SELECT kind FROM hub.event WHERE id = %s", event["header"]["id"]) == [("session.input",)]
    again = desk.scene.writer.browser.post(f"/v1/sessions/{session}/input", json={"event": event})
    assert (again.status_code, again.json()["scope_seq"]) == (200, seq)


def test_input_is_refused_to_others_and_to_other_sessions(desk: Desk) -> None:
    task, session = _started(desk)
    # another writer of the workgroup: read-only for the local session
    admin = desk.scene.admin
    response = admin.browser.post(f"/v1/sessions/{session}/input", json={"event": _input(desk, admin, task, session)})
    assert (response.status_code, response.json()["error"]) == (403, "input_forbidden")
    # a reader may not write at all
    reader = desk.scene.reader
    response = reader.browser.post(f"/v1/sessions/{session}/input", json={"event": _input(desk, reader, task, session)})
    assert response.status_code == 403
    # the header must name the session's task and session
    wrong = _input(desk, desk.scene.writer, new_id(), session)
    response = desk.scene.writer.browser.post(f"/v1/sessions/{session}/input", json={"event": wrong})
    assert (response.status_code, response.json()["detail"]["pointers"]) == (400, ["/event/header/task"])
    bad = {"header": "x", "ct": "", "sig": ""}
    response = desk.scene.writer.browser.post(
        f"/v1/sessions/{session}/input", json={"event": bad}, extensions={"contract": False}
    )
    assert (response.status_code, response.json()["detail"]["pointers"]) == (400, ["/event/header"])
    # an unknown session
    response = desk.scene.writer.browser.post(
        f"/v1/sessions/{new_id()}/input", json={"event": _input(desk, desk.scene.writer, task, session)}
    )
    assert response.status_code == 404
    # a platform session takes no keys
    desk.online(desk.scene.device)
    other_task, other_session = desk.started()
    event = _input(desk, desk.scene.writer, other_task, other_session)
    response = desk.scene.writer.browser.post(f"/v1/sessions/{other_session}/input", json={"event": event})
    assert (response.status_code, response.json()["error"]) == (403, "input_forbidden")
    # an ended local session takes no keys either
    desk.transition(session, "working")
    desk.transition(session, "stopped")
    event = _input(desk, desk.scene.writer, task, session)
    response = desk.scene.writer.browser.post(f"/v1/sessions/{session}/input", json={"event": event})
    assert (response.status_code, response.json()["error"]) == (409, "session_ended")


def test_keys_never_come_through_the_generic_events_route(desk: Desk) -> None:
    task, session = _started(desk)
    event = _input(desk, desk.scene.writer, task, session)
    response = desk.scene.writer.browser.post(
        "/v1/events", json={"events": [{"event": {"header": "x"}}, {"event": event}]}, extensions={"contract": False}
    )
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["pointers"] == ["/events/1/event/header/kind"]


def test_a_live_local_session_takes_no_prompts(desk: Desk) -> None:
    task, session = _started(desk)
    response = desk.prompt(desk.scene.writer, task)
    assert (response.status_code, response.json()["error"]) == (409, "session_local")
    desk.transition(session, "working")
    desk.transition(session, "stopped")
    desk.online(desk.scene.device)
    response = desk.prompt(desk.scene.writer, task)
    assert response.status_code == 200, response.text
    assert response.json()["session_id"] != session


def test_a_live_local_session_takes_no_vm_slot(desk: Desk) -> None:
    # the Mac has room for one more VM and no ready pool VM; the other device is away
    desk.offline(desk.scene.other_device)
    room = {"vm_memory_budget_mib": 65536, "vm_memory_used_mib": 0, "vm_slots_total": 8, "vm_slots_free": 1}
    desk.set_capacity(desk.scene.device, {**room, "pool_ready": 0})
    _, session = _started(desk)
    desk.transition(session, "working")
    # a platform task still finds the free slot: the local session needs no VM
    response = desk.create(desk.scene.writer)
    assert response.status_code == 200, response.text
    assert response.json()["session"]["device_id"] == desk.scene.device.id
