"""U-HUB-tasks (local sessions, E-47, ADR-308): `POST /v1/tasks` with `local: true` on the caller's own Mac, the
device-state section `local_sessions`, `POST /v1/sessions/{session}/input` with the event kind `session.input`, and the
prompts a live local session refuses."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.agents.own import own_agent
from tests.platform.hub.device.support import Fleet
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
    assert audit_rows(desk, "task.create")[-1][3] == {
        "origin": "browser",
        "local": True,
        "urgency": "normal",
        "assignee_id": None,
        "topic_id": None,
    }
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


def test_a_local_task_is_never_the_hosted_orchestrator(desk: Desk) -> None:
    # the hosted orchestrator runs on a VM (ADR-320); a local session is never one: refused before anything is stored
    writer = desk.scene.writer
    task = new_id()
    body = {
        "task_id": task,
        "wg_id": desk.wg,
        "events": desk.task_events(writer, task)[:1],
        "placement": {"device_id": desk.scene.device.id},
        "local_session": True,
        "orchestrator": True,
    }
    response = writer.browser.post("/v1/tasks", json=body)
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["pointers"] == ["/orchestrator"]
    assert desk.rows("SELECT count(*) FROM hub.task WHERE id = %s", task) == [(0,)]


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


def test_the_starters_own_agent_types_as_the_starter_does(desk: Desk) -> None:
    """An agent is never more and never less than its user (11-agent-access.md section 6): the starter's own-identity
    agent writes to the local session; the agent of another writer does not, as that writer does not."""
    task, session = _started(desk)
    own = own_agent(desk.hub, desk.scene.writer, [desk.scene.draft])
    event = _input(desk, own.actor, task, session)
    response = own.actor.browser.post(f"/v1/sessions/{session}/input", json={"event": event})
    assert response.status_code == 200, response.text
    assert desk.rows("SELECT kind, author_id::text FROM hub.event WHERE id = %s", event["header"]["id"]) == [
        ("session.input", own.actor.id)
    ]
    other = own_agent(desk.hub, desk.scene.admin, [desk.scene.draft])
    response = other.actor.browser.post(
        f"/v1/sessions/{session}/input", json={"event": _input(desk, other.actor, task, session)}
    )
    assert (response.status_code, response.json()["error"]) == (403, "input_forbidden")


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
