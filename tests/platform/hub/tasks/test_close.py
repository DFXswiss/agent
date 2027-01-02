"""U-HUB-tasks (close and control): `POST /v1/tasks/{task}/close` and `POST /v1/sessions/{session}/control`
(03-api.md section 4.6, 6.2 `session.control`)."""

from __future__ import annotations

import json
import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.http.context import HubContext
from agent_hub.sessions import controls, job_end
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.tasks import service
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.outbox.support import Outbox
from tests.platform.hub.tasks.support import Desk, audit_rows, frames, hints

Json = dict[str, Any]
WAITING = (
    "SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND classid = %s AND NOT granted"
    " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
)
"""A backend of this database that waits for an advisory lock of the class."""


def test_close_stops_every_live_session(desk: Desk, published: MemoryPublisher) -> None:
    task, main = desk.started()
    desk.walk(main, "prompt_delivering", "working")
    # a child session on the device and an ended one, as HUB-12 stores them
    child, ended = new_id(), new_id()
    for session, state in ((child, "working"), (ended, "stopped")):
        desk.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
            " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, %s, %s)",
            session,
            task,
            desk.org,
            desk.wg,
            desk.scene.writer.id,
            desk.scene.device.id,
            main,
            state,
            desk.hub.clock(),
        )
    published.clear()
    response = desk.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert response.status_code == 200, response.text
    closed = response.json()["task"]
    assert (closed["state"], closed["closed_at"]) == ("closed", "2026-11-21T12:00:00.123Z")
    states = dict(desk.rows("SELECT id::text, state FROM hub.session WHERE task_id = %s", task))
    assert states == {main: "stopping", child: "stopping", ended: "stopped"}
    assert sorted(item["session_id"] for item in hints(published, desk.scene.device, "session.control")) == sorted(
        [main, child]
    )
    assert all(item["action"] == "stop" for item in hints(published, kind="session.control"))
    assert frames(published, "task")[-1]["state"] == "closed"
    assert [row[3] for row in audit_rows(desk, "task.close")] == [{"by": "user"}]
    assert {row[0] for row in audit_rows(desk, "session.stopping")} == {"user"}
    # the runner reports the end; the task stays closed
    desk.transition(main, "stopped")
    assert desk.task(task)["state"] == "closed"
    published.clear()
    again = desk.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert again.json()["task"] == desk.task(task)
    assert published.items() == []
    assert len(audit_rows(desk, "task.close")) == 1


def test_close_ends_a_waiting_session_at_once(desk: Desk, published: MemoryPublisher) -> None:
    desk.offline(desk.scene.device)
    desk.offline(desk.scene.other_device)
    task, session = desk.started()
    desk.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert desk.session(session)["state"] == "stopped"
    assert hints(published) == []


def test_close_rights(desk: Desk) -> None:
    task, _ = desk.started()
    for actor in (desk.scene.reader, desk.scene.stranger):
        response = actor.browser.post(f"/v1/tasks/{task}/close", json={})
        assert (response.status_code, response.json()) == (403, {"error": "forbidden"})
    response = desk.scene.writer.browser.post(f"/v1/tasks/{new_id()}/close", json={})
    assert response.status_code == 404
    response = desk.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={"x": 1}, extensions={"contract": False})
    assert response.status_code == 400


def without_prompt(desk: Desk) -> str:
    """A task with a session and no prompt, as `browser open` makes one."""
    task = new_id()
    meta = desk.scene.wg_event(desk.scene.writer, "task.meta", task=task, scope_id=desk.wg, wg=desk.wg)
    body = {"task_id": task, "wg_id": desk.wg, "events": [meta], "start": True}
    created = desk.scene.writer.browser.post("/v1/tasks", json=body)
    assert created.status_code == 200, created.text
    return task


@pytest.mark.parametrize("first", ["prompt", "close"])
def test_a_prompt_and_an_unprompted_close_at_once_follow_one_another(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    """ADR-5285: the one that has the task's prompt lock ends before the other one decides. A prompt that comes first
    keeps the task open; one that comes second reopens it."""
    task, writer = without_prompt(desk), desk.scene.writer
    event = desk.prompt_event(writer, task)
    context: HubContext = desk.hub.app.state.hub
    answers: dict[str, Any] = {}

    def send(name: str) -> None:
        user, number = UUID(writer.id), UUID(task)
        try:
            if name == "prompt":
                service.add_prompt(context, user, number, event)
            else:
                service.close(context, user, number, unprompted=True)
            answers[name] = "done"
        except HubError as refused:
            answers[name] = (refused.detail or {}).get("reason")
        except BaseException as error:  # shown by the assertion below
            answers[name] = error

    second = threading.Thread(target=send, args=("close" if first == "prompt" else "prompt",), daemon=True)
    step = "_prompt_time" if first == "prompt" else "_own_unprompted"
    held = getattr(service, step)

    def holding(*args: Any) -> Any:
        """The first one has the lock; it goes on once the second one waits for it."""
        found = held(*args)
        monkeypatch.setattr(service, step, held)
        second.start()
        deadline = time.monotonic() + 60
        with psycopg.connect(**{**desk.hub.pool.kwargs, "autocommit": True}) as watcher:
            while watcher.execute(WAITING, (service.PROMPT_LOCK,)).fetchone() is None:
                assert time.monotonic() < deadline, "the second one waits for no lock"
                time.sleep(0.02)
        return found

    monkeypatch.setattr(service, step, holding)
    send(first)
    second.join(60)
    assert not second.is_alive()
    assert answers == {"prompt": "done", "close": "started" if first == "prompt" else "done"}
    assert desk.task(task)["state"] != "closed"
    assert len(audit_rows(desk, "task.close")) == (0 if first == "prompt" else 1)


def test_an_unprompted_task_is_closed_for_its_owner_alone(desk: Desk) -> None:
    """ADR-5285: `browser close` ends the sandbox its owner opened, and no task that got work."""
    close = {"unprompted": True}
    prompted, session = desk.started()
    answer = desk.scene.writer.browser.post(f"/v1/tasks/{prompted}/close", json=close)
    assert (answer.status_code, answer.json()) == (409, {"error": "conflict", "detail": {"reason": "started"}})
    assert (desk.task(prompted)["state"] != "closed", desk.session(session)["state"] != "stopping") == (True, True)
    empty = without_prompt(desk)
    other = desk.scene.admin.browser.post(f"/v1/tasks/{empty}/close", json=close)
    assert (other.status_code, other.json()) == (409, {"error": "conflict", "detail": {"reason": "owner"}})
    assert desk.scene.reader.browser.post(f"/v1/tasks/{empty}/close", json=close).status_code == 403
    assert desk.task(empty)["state"] != "closed"
    answer = desk.scene.writer.browser.post(f"/v1/tasks/{empty}/close", json=close)
    assert (answer.status_code, answer.json()["task"]["state"]) == (200, "closed")


@pytest.mark.parametrize("action", ["interrupt", "stop"])
def test_control_sends_the_hint(desk: Desk, published: MemoryPublisher, action: str) -> None:
    _, session = desk.started()
    desk.walk(session, "prompt_delivering", "working")
    published.clear()
    response = desk.scene.writer.browser.post(f"/v1/sessions/{session}/control", json={"action": action})
    assert (response.status_code, response.json()) == (200, {})
    assert hints(published) == [{"type": "session.control", "session_id": session, "action": action}]
    # a stop never depends on the hint: the session is `stopping` at once, and the device's reconcile stops it
    assert desk.session(session)["state"] == ("stopping" if action == "stop" else "working")
    rows = audit_rows(desk, "session.control")
    assert [(row[0], row[1], row[2], row[3]) for row in rows] == [
        ("user", UUID(desk.scene.writer.id), session, {"action": action})
    ]


def test_a_persons_stop_ends_at_once_a_session_whose_end_kept_its_jobs(desk: Desk, published: MemoryPublisher) -> None:
    """ADR-088 amendment PR-5819: a session the hub ended because its job is done (`job_end.REASON`) may be kept by
    its device for a running job. A person's stop keeps its meaning: the reason goes, so the device state names the end
    no more (`end_keeps_jobs`), and the hint makes the device carry it out at once."""
    _, session = desk.started()
    desk.walk(session, "prompt_delivering", "working")
    waits = {"kind": "wait", "cause": "running_job", "since": "2026-11-21T12:00:00.123Z"}
    desk.execute(
        "UPDATE hub.session SET state = 'stopping', state_reason = %s, meaning = %s WHERE id = %s",
        job_end.REASON,
        json.dumps(waits),
        session,
    )
    assert desk.session(session)["meaning"] == waits
    published.clear()
    response = desk.scene.writer.browser.post(f"/v1/sessions/{session}/control", json={"action": "stop"})
    assert (response.status_code, response.json()) == (200, {})
    assert desk.rows("SELECT state, state_reason FROM hub.session WHERE id = %s", session) == [("stopping", None)]
    # it waits for no job any more, and everybody who looks at it reads that
    ends = {"kind": "end", "cause": None, "since": None}
    assert desk.session(session)["meaning"] == ends
    assert [frame["session"]["meaning"] for frame in frames(published, "session")] == [ends]
    assert hints(published) == [{"type": "session.control", "session_id": session, "action": "stop"}]


def device_state(fleet: Fleet, device: Actor) -> Json:
    response = fleet.client(device).get("/v1/device/state")
    assert response.status_code == 200, response.text
    return dict(response.json())


def listed(fleet: Fleet, device: Actor, session: str) -> Json:
    return next(item for item in device_state(fleet, device)["sessions"] if item["session_id"] == session)


def shown(desk: Desk, session: str) -> Any:
    response = desk.scene.writer.browser.get(f"/v1/sessions/{session}")
    assert response.status_code == 200, response.text
    return response.json()["undelivered_control"]


def test_a_lost_stop_hint_still_stops_the_session(desk: Desk, fleet: Fleet, published: MemoryPublisher) -> None:
    """2026-12-03: seven stops answered `ok`, one reached the runner. The device state lists the session `stopping`
    (its reconcile stops it), and `session show` names a stop that has not ended in time."""
    Outbox(desk, fleet)  # the scene's devices sign their requests
    _, session = desk.started()
    desk.walk(session, "prompt_delivering", "working")
    published.clear()  # the hint goes nowhere
    assert desk.scene.writer.browser.post(f"/v1/sessions/{session}/control", json={"action": "stop"}).status_code == 200
    item = listed(fleet, desk.scene.device, session)
    assert item["state"] == "stopping"
    assert "interrupt_at" not in item
    assert shown(desk, session) is None  # within the period
    stopped_at = desk.rows(
        "SELECT received_at FROM hub.session_transition WHERE session_id = %s AND state = 'stopping'", session
    )[0][0]
    desk.hub.clock.advance(after(desk).total_seconds())
    desk.online(desk.scene.device)
    assert shown(desk, session) == {
        "action": "stop",
        "at": format_time(stopped_at),
        "since": format_time(stopped_at + after(desk)),
        "reason": "not_carried_out",
    }
    desk.offline(desk.scene.device)
    assert shown(desk, session)["reason"] == "device_offline"
    row = desk.session(session)
    with desk.hub.pool.connection() as connection:  # no device at all
        found = controls.undelivered(connection, {**row, "device_id": None}, desk.hub.clock(), 30)
    assert found is not None
    assert found["reason"] == "device_offline"
    desk.transition(session, "stopped")  # the device carried it out
    assert shown(desk, session) is None


def after(desk: Desk) -> timedelta:
    """Two online windows of a device: a control that has not taken effect by then is named."""
    return timedelta(seconds=2 * desk.hub.config.device_online_seconds)


def test_a_stop_the_device_reported_itself_is_no_control(desk: Desk) -> None:
    """A `stopping` the device reported (a subagent that finished, an unassigned workgroup) is its own stop, which it
    carries out: `session show` names no control for it."""
    _, session = desk.started()
    desk.walk(session, "prompt_delivering", "working", "stopping")
    desk.hub.clock.advance(after(desk).total_seconds())
    desk.online(desk.scene.device)
    assert shown(desk, session) is None


def test_an_interrupt_stays_in_the_device_state_until_it_took_effect(
    desk: Desk, fleet: Fleet, published: MemoryPublisher
) -> None:
    Outbox(desk, fleet)
    _, session = desk.started()
    desk.walk(session, "prompt_delivering", "working")
    client = desk.scene.writer.browser
    assert client.post(f"/v1/sessions/{session}/control", json={"action": "interrupt"}).status_code == 200
    first = desk.rows("SELECT max(at) FROM hub.audit WHERE action = 'session.control'")[0][0]
    assert listed(fleet, desk.scene.device, session)["interrupt_at"] == format_time(first)
    desk.hub.clock.advance(1)
    assert client.post(f"/v1/sessions/{session}/control", json={"action": "interrupt"}).status_code == 200
    newest = desk.rows("SELECT max(at) FROM hub.audit WHERE action = 'session.control'")[0][0]
    assert listed(fleet, desk.scene.device, session)["interrupt_at"] == format_time(newest)  # the newest one
    desk.hub.clock.advance(after(desk).total_seconds())
    desk.online(desk.scene.device)
    assert shown(desk, session) == {
        "action": "interrupt",
        "at": format_time(newest),
        "since": format_time(newest + after(desk)),
        "reason": "not_carried_out",
    }
    desk.transition(session, "idle")  # the turn ended: the interrupt took effect
    assert "interrupt_at" not in listed(fleet, desk.scene.device, session)
    assert shown(desk, session) is None
    # an interrupt of a session that waits for input is nothing to carry out
    assert client.post(f"/v1/sessions/{session}/control", json={"action": "interrupt"}).status_code == 200
    assert "interrupt_at" not in listed(fleet, desk.scene.device, session)
    # an older interrupt does not hold a later turn: only one at or after the newest end of a turn counts
    desk.hub.clock.advance(1)
    desk.walk(session, "working")
    assert "interrupt_at" not in listed(fleet, desk.scene.device, session)
    assert shown(desk, session) is None


def test_an_interrupt_without_a_turn_is_nothing_to_carry_out(desk: Desk, fleet: Fleet) -> None:
    """An interrupt while the agent still starts ends nothing (the guest's `Escape` comes before the first prompt is
    typed): it is not kept for the turn that follows, and `session show` names nothing."""
    Outbox(desk, fleet)
    _, session = desk.started()
    desk.walk(session, "prompt_delivering")
    client = desk.scene.writer.browser
    assert client.post(f"/v1/sessions/{session}/control", json={"action": "interrupt"}).status_code == 200
    assert "interrupt_at" not in listed(fleet, desk.scene.device, session)
    desk.hub.clock.advance(1)
    desk.walk(session, "working")
    assert "interrupt_at" not in listed(fleet, desk.scene.device, session)
    desk.hub.clock.advance(after(desk).total_seconds())
    desk.online(desk.scene.device)
    assert shown(desk, session) is None


def test_undelivered_control_of_a_session_without_one() -> None:
    assert controls.pending_interrupts(cast(Any, None), []) == {}
    now = datetime(2026, 12, 3, 17, 0, tzinfo=UTC)
    rows: list[Json] = [
        {},
        {"session_id": "x", "state": "idle"},
    ]
    for row in rows:
        assert controls.undelivered(cast(Any, None), row, now, 30) is None


def test_a_stopping_session_without_its_transition_names_nothing(desk: Desk) -> None:
    row = {"session_id": new_id(), "state": "stopping"}
    with desk.hub.pool.connection() as connection:
        assert controls.undelivered(connection, row, desk.hub.clock(), 30) is None


def test_control_of_a_waiting_session(desk: Desk, published: MemoryPublisher) -> None:
    desk.offline(desk.scene.device)
    desk.offline(desk.scene.other_device)
    task, session = desk.started()
    client = desk.scene.writer.browser
    assert client.post(f"/v1/sessions/{session}/control", json={"action": "interrupt"}).status_code == 200
    assert desk.session(session)["state"] == "requested"
    assert client.post(f"/v1/sessions/{session}/control", json={"action": "stop"}).status_code == 200
    assert desk.session(session)["state"] == "stopped"
    assert desk.task(task)["state"] == "idle"
    assert client.post(f"/v1/sessions/{session}/control", json={"action": "stop"}).status_code == 200
    assert hints(published) == []
    assert len(audit_rows(desk, "session.control")) == 3


def test_control_rights_and_form(desk: Desk) -> None:
    _, session = desk.started()
    for actor in (desk.scene.reader, desk.scene.stranger):
        response = actor.browser.post(f"/v1/sessions/{session}/control", json={"action": "stop"})
        assert (response.status_code, response.json()) == (403, {"error": "forbidden"})
    response = desk.scene.writer.browser.post(f"/v1/sessions/{new_id()}/control", json={"action": "stop"})
    assert response.status_code == 404
    response = desk.scene.writer.browser.post(
        f"/v1/sessions/{session}/control", json={"action": "suspend"}, extensions={"contract": False}
    )
    assert response.status_code == 400


def test_close_of_a_task_with_a_session_without_a_device_stops_its_sessions_one_by_one(
    desk: Desk, published: MemoryPublisher
) -> None:
    """A session without a device ends at once (`stopped`), which changes the task's attention record (its active
    subagents), so such a task stops its sessions one by one in their order (`service.stop_sessions_all`): the waiting
    main session ends, a subagent that is `stopping` already is left alone and gets no second stop hint."""
    desk.offline(desk.scene.device)
    desk.offline(desk.scene.other_device)
    task, main = desk.started()
    child = new_id()
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, 'stopping', %s)",
        child,
        task,
        desk.org,
        desk.wg,
        desk.scene.writer.id,
        desk.scene.device.id,
        main,
        desk.hub.clock(),
    )
    published.clear()
    response = desk.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert response.status_code == 200, response.text
    states = dict(desk.rows("SELECT id::text, state FROM hub.session WHERE task_id = %s", task))
    assert states == {main: "stopped", child: "stopping"}
    assert hints(published, kind="session.control") == []
    assert [row[0] for row in audit_rows(desk, "session.stopped")] == ["user"]
    assert audit_rows(desk, "session.stopping") == []


def test_close_leaves_a_stopping_session_alone(desk: Desk, published: MemoryPublisher) -> None:
    task, session = desk.started()
    desk.walk(session, "prompt_delivering", "working", "stopping")
    published.clear()
    desk.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert hints(published) == []
    assert audit_rows(desk, "session.stopping")[-1][0] == "device"
    assert desk.task(task)["state"] == "closed"
