"""U-HUB-operations: `person.request` (ADR-351) - a session reaches another person of its organization through the
platform. The accepted registration captures a task for that person (its `task.meta` sealed by the device), the person
is told at once (`needs_decision/assigned`, `task.attention`), each answer on the task's whiteboard and its completion
reach the asking user (`task.reply`) and the asking session (a durable `session_ping` and the `ping` hint to its
device); requests the hub may not accept are refused."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.attention import store
from agent_hub.attention.jobs import backfill
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.boards import rank
from agent_hub.notifications import pings, signals
from agent_hub.sessions.effects import Effects
from agent_hub.stream import publish
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.tasks import requests as task_requests
from tests.platform.hub.conftest import HubHarness, switched_off
from tests.platform.hub.events.support import Json
from tests.platform.hub.operations.support import NOT_CONTRACT, Ops
from tests.platform.hub.orgs.support import Actor, new_id

TYPE = "person.request"


@pytest.fixture
def published() -> Iterator[publish.MemoryPublisher]:
    recorder = publish.MemoryPublisher()
    previous = publish.set_publisher(recorder)
    yield recorder
    publish.set_publisher(previous)


@pytest.fixture
def bound(hub: HubHarness) -> Iterator[None]:
    signals.bind(hub.app.state.hub)
    yield
    signals.wait()
    signals.bind(None)


def _meta(ops: Ops, task: str, **header: Any) -> Json:
    event: Json = ops.scene.wg_event(ops.device, "task.meta", task=task, **header)
    return event


def _body(ops: Ops, session: str, person: str | None, **request: Any) -> tuple[Json, str]:
    body = ops.request(session, TYPE)
    task = new_id()
    if person is not None:
        body["person_request"] = {"task_id": task, "assignee_id": person, "meta_event": _meta(ops, task), **request}
    return body, task


def _ask(ops: Ops, session: str, person: str | None, **request: Any) -> tuple[Json, str, Json]:
    body, task = _body(ops, session, person, **request)
    response = ops.register(body)
    assert response.status_code == 200, response.text
    return body, task, dict(response.json())


def _notes(actor: Actor, kind: str) -> list[Json]:
    response = actor.browser.get("/v1/notifications")
    assert response.status_code == 200, response.text
    return [row for row in response.json()["notifications"] if row["kind"] == kind]


def _pinged(ops: Ops, session: str) -> list[tuple[str, str, str]]:
    rows = ops.desk.rows("SELECT kind, level, ref FROM hub.session_ping WHERE session_id = %s ORDER BY id", session)
    return [tuple(row) for row in rows]


def test_a_session_reaches_a_person_there_and_back(ops: Ops, bound: None, published: MemoryPublisher) -> None:
    scene = ops.scene
    asking_task, session = ops.session()
    person = scene.admin
    body, task, answer = _ask(ops, session, person.id, urgency="high")
    assert answer == {"state": "accepted", "request_task_id": task}
    row = ops.desk.rows(
        "SELECT owner_id::text, assignee_id::text, status, state, urgency, request_operation_id::text"
        " FROM hub.task WHERE id = %s",
        task,
    )
    assert row == [(scene.writer.id, person.id, "todo", "idle", "high", body["operation_id"])]
    assert ops.desk.rows("SELECT author_id::text, kind FROM hub.event WHERE task_id = %s", task) == [
        (ops.device.id, "task.meta")
    ]
    assert ops.desk.rows("SELECT category, reason FROM hub.task_attention WHERE task_id = %s", task) == [
        ("needs_decision", "assigned")
    ]
    created = ops.desk.rows(
        "SELECT actor_kind, actor_id::text, detail FROM hub.audit WHERE action = 'task.create' AND task_id = %s", task
    )
    initial = {"urgency": "high", "assignee_id": person.id, "topic_id": None}
    assert created == [("main_agent", session, {"origin": "device", "captured": True, **initial})]
    signals.wait()
    assert [note["task_id"] for note in _notes(person, "task.attention")] == [task]
    # a repetition answers the same task and captures nothing again
    again = ops.register(body)
    assert again.json() == {"state": "accepted", "request_task_id": task, "replayed": True}
    assert ops.desk.rows("SELECT count(*) FROM hub.task WHERE request_operation_id = %s", body["operation_id"]) == [
        (1,)
    ]
    # back: the person answers on the task's whiteboard
    published.clear()
    entry = scene.wg_event(person, "whiteboard.entry", ref=new_id(), task=task)
    assert scene.post(person, entry, notify=[False]).status_code == 200
    signals.wait()
    ref = str(entry["header"]["ref"])
    assert [note["ref"] for note in _notes(scene.writer, "task.reply")] == [ref]
    assert _pinged(ops, session) == [("whiteboard.entry", "task", ref)]
    hints = [item for item in published.items() if item.frame == "ping"]
    assert [(str(item.audience.id), item.data["task_id"], item.data["entry_id"]) for item in hints] == [
        (ops.device.id, asking_task, ref)
    ]
    with ops.hub.pool.connection() as connection:
        listed = pings.undelivered(connection, UUID(ops.device.id))
    assert [(item["session_id"], item["ref"]) for item in listed] == [(session, ref)]
    # the person completes the task: the asking session hears of that too, once
    done = person.browser.put(f"/v1/tasks/{task}/fields", json={"status": "completed"})
    assert done.status_code == 200, done.text
    signals.wait()
    signals.on_task_state("task.state", {"task_id": task, "state": "closed"})
    signals.wait()
    assert sorted(_pinged(ops, session)) == sorted(
        [("whiteboard.entry", "task", ref), ("whiteboard.entry", "task", task)]
    )
    assert {note["ref"] for note in _notes(scene.writer, "task.reply")} == {ref, "completed"}


def test_the_captured_task_of_a_request_is_a_to_do_until_its_first_prompt(ops: Ops) -> None:
    """ADR-1012 section 1: the task a request captures is a to-do; its first prompt makes it one session, once."""
    _asking_task, session = ops.session()
    _body_sent, task, _answer = _ask(ops, session, ops.scene.admin.id)
    assert ops.desk.rows("SELECT handling FROM hub.task WHERE id = %s", task) == [("todo",)]
    owner = ops.scene.writer
    shown = owner.browser.get(f"/v1/tasks/{task}")
    assert shown.status_code == 200, shown.text
    assert shown.json()["task"]["handling"] == "todo"
    assert ops.desk.prompt(owner, task).status_code == 200
    assert ops.desk.rows("SELECT handling FROM hub.task WHERE id = %s", task) == [("session",)]
    changed = ops.desk.rows("SELECT detail FROM hub.audit WHERE action = 'task.handling' AND task_id = %s", task)
    assert changed == [({"handling": "session"},)]


def test_an_answer_sent_to_every_reader_still_reaches_the_asking_session(ops: Ops, bound: None) -> None:
    scene = ops.scene
    _asking, session = ops.session()
    task = _ask(ops, session, scene.admin.id)[1]
    entry = scene.wg_event(scene.admin, "whiteboard.entry", ref=new_id(), task=task)
    assert scene.post(scene.admin, entry, notify=[True]).status_code == 200
    signals.wait()
    assert _pinged(ops, session) == [("whiteboard.entry", "task", str(entry["header"]["ref"]))]
    # an ended session is pinged no more
    ops.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    later = scene.wg_event(scene.admin, "whiteboard.entry", ref=new_id(), task=task)
    assert scene.post(scene.admin, later, notify=[False]).status_code == 200
    signals.wait()
    assert len(_pinged(ops, session)) == 1


@pytest.mark.parametrize("who", ["none", "stranger", "device"])
def test_requests_the_hub_refuses(ops: Ops, who: str) -> None:
    scene = ops.scene
    _task, session = ops.session()
    person = {"none": None, "stranger": scene.stranger.id, "device": ops.device.id}[who]
    body, task, answer = _ask(ops, session, person)
    assert answer == {"state": "rejected", "error_code": "params_invalid"}
    assert ops.desk.rows("SELECT count(*) FROM hub.task WHERE id = %s", task) == [(0,)]
    assert ops.state(str(body["operation_id"])) == "rejected"


def test_the_asker_is_the_task_owner_whoever_instructs(ops: Ops) -> None:
    """KONZEPT E-72, ADR-636: the session asks as the agent of its task, so the captured task belongs to the task
    owner even when another member gave the instruction (`triggered_by`; for a typed turn only a guess); both that
    member and the owner may be the person the step waits for (ADR-2911)."""
    scene = ops.scene
    _task, session = ops.session()
    body, task = _body(ops, session, scene.admin.id)
    body["triggered_by"] = scene.admin.id  # the admin instructed the writer's task
    response = ops.register(body)
    assert response.json() == {"state": "accepted", "request_task_id": task}, response.text
    assert ops.desk.rows("SELECT owner_id::text, assignee_id::text FROM hub.task WHERE id = %s", task) == [
        (scene.writer.id, scene.admin.id)
    ]
    own, other = _body(ops, session, scene.writer.id)
    own["triggered_by"] = scene.admin.id
    assert ops.register(own).json() == {"state": "accepted", "request_task_id": other}
    assert ops.desk.rows("SELECT owner_id::text, assignee_id::text FROM hub.task WHERE id = %s", other) == [
        (scene.writer.id, scene.writer.id)
    ]


def test_a_step_of_the_task_owner_reaches_them_and_waits_until_it_is_closed(ops: Ops, bound: None) -> None:
    """ADR-2911: what only the task owner can do is a task that waits for them - told at once, listed among their open
    steps, also after they began it, and gone only when it is closed."""
    owner = ops.scene.writer
    _asking, session = ops.session()
    _sent, task, answer = _ask(ops, session, owner.id, urgency="urgent")
    assert answer == {"state": "accepted", "request_task_id": task}
    signals.wait()
    assert [note["task_id"] for note in _notes(owner, "task.attention")] == [task]

    def steps() -> list[tuple[str, str]]:
        rows = owner.browser.get("/v1/me/open-steps").json()["items"]
        return [(row["task"]["task_id"], row["attention"]["reason"]) for row in rows]

    assert steps() == [(task, "assigned")]
    begun = owner.browser.put(f"/v1/tasks/{task}/fields", json={"status": "inProgress"})
    assert begun.status_code == 200, begun.text
    assert steps() == [(task, "assigned")]
    done = owner.browser.put(f"/v1/tasks/{task}/fields", json={"status": "completed"})
    assert done.status_code == 200, done.text
    assert steps() == []
    # the asking session hears of it
    signals.wait()
    assert _pinged(ops, session) == [("whiteboard.entry", "task", task)]


def test_a_step_stays_in_the_list_while_an_agent_works_on_it_and_its_end_is_told(ops: Ops, bound: None) -> None:
    """ADR-2911 decision 5: an agent started on the step's own task takes it from nobody's list - the record and its
    time stay, no second `task.attention` comes -, and the owner still learns that this agent ended or failed."""
    owner, desk = ops.scene.writer, ops.desk
    _asking, session = ops.session()
    _sent, task, _answer = _ask(ops, session, owner.id)
    record = "SELECT reason, ref_id::text, since, seq FROM hub.task_attention WHERE task_id = %s"
    [kept] = desk.rows(record, task)
    assert kept[:2] == ("assigned", owner.id)
    event = ops.scene.wg_event(owner, "prompt", task=task, scope_id=desk.wg, wg=desk.wg)
    assert owner.browser.post(f"/v1/tasks/{task}/prompts", json={"event": event}).status_code == 200
    [(worker,)] = desk.rows("SELECT id::text FROM hub.session WHERE task_id = %s", task)
    # the device took it up
    placed = "UPDATE hub.session SET device_id = %s, state = 'agent_starting' WHERE id = %s"
    desk.execute(placed, ops.scene.device.id, worker)
    ended = [("working", None, []), ("idle", None, ["task.idle"]), ("failed", "oom", ["task.failed", "task.idle"])]
    for state, reason, told in ended:
        ops.hub.clock.advance(30)
        desk.transition(worker, state, reason)
        signals.wait()
        assert desk.rows(record, task) == [kept], state
        steps = owner.browser.get("/v1/me/open-steps").json()["items"]
        assert [row["task"]["task_id"] for row in steps] == [task], state
        ends = [
            kind for kind in ("task.failed", "task.idle") for note in _notes(owner, kind) if note["task_id"] == task
        ]
        assert ends == told, state
    assert len([note for note in _notes(owner, "task.attention") if note["task_id"] == task]) == 1


def _worker(ops: Ops, task: str) -> str:
    """The main session an agent works in on the step's own task after its owner's prompt, taken up by the device."""
    owner, desk = ops.scene.writer, ops.desk
    event = ops.scene.wg_event(owner, "prompt", task=task, scope_id=desk.wg, wg=desk.wg)
    assert owner.browser.post(f"/v1/tasks/{task}/prompts", json={"event": event}).status_code == 200
    [(worker,)] = desk.rows("SELECT id::text FROM hub.session WHERE task_id = %s", task)
    desk.execute(
        "UPDATE hub.session SET device_id = %s, state = 'agent_starting' WHERE id = %s", ops.scene.device.id, worker
    )
    return str(worker)


def _told(actor: Actor, task: str) -> list[str]:
    """The reasons of the `task.attention` rows of the task, the oldest first."""
    signals.wait()
    refs = [str(note["ref"]) for note in _notes(actor, "task.attention") if note["task_id"] == task]
    return [ref.split(":")[1] for ref in reversed(refs)]


def test_credit_an_agent_on_a_step_waits_for_is_told_once_per_occasion(ops: Ops, bound: None) -> None:
    """ADR-2911 decision 5: the record keeps naming the person of the step, and the owner and the operators still learn
    that the agent on it waits for credit - also while the notice of the step is unread, and again when it waits anew;
    the step itself is told once."""
    owner, desk, operator = ops.scene.writer, ops.desk, ops.scene.stranger.id
    desk.execute("INSERT INTO hub.platform_role (user_id, role, granted_seq) VALUES (%s, 'operator', 1)", operator)
    _asking, session = ops.session()
    _sent, task, _answer = _ask(ops, session, owner.id)
    record = "SELECT category, reason, ref_id::text, since, need FROM hub.task_attention WHERE task_id = %s"
    [kept] = desk.rows(record, task)
    assert kept[4] is None
    worker = _worker(ops, task)

    def step(state: str, reason: str | None = None) -> None:
        ops.hub.clock.advance(30)
        desk.transition(worker, state, reason)

    step("working")
    assert _told(owner, task) == ["assigned"]
    step("idle", "budget_exceeded")
    assert desk.rows(record, task) == [(*kept[:4], "credit_empty")]
    assert _told(owner, task) == ["assigned", "credit_empty"]
    asked = "SELECT recipient_id::text, ref FROM hub.notification WHERE kind = 'operator.request'"
    assert desk.rows(asked) == [(operator, f"credit_exhausted:{desk.org}")]
    assert [note for note in _notes(owner, "task.idle") if note["task_id"] == task] == []  # the wait says it already
    desk.execute("UPDATE hub.notification SET read_at = now() WHERE recipient_id = %s", owner.id)
    step("working")
    assert desk.rows(record, task) == [kept]
    assert _told(owner, task) == ["assigned", "credit_empty"]
    step("idle", "budget_exceeded")
    assert _told(owner, task) == ["assigned", "credit_empty", "credit_empty"]


def test_an_unread_wait_of_the_agent_holds_back_no_notice_of_the_step(ops: Ops, bound: None) -> None:
    """The task owner has an unread notice that the agent on another person's step waits for credit: a second wait adds
    none, and the step that then becomes theirs is told all the same."""
    owner, person, desk = ops.scene.writer, ops.scene.admin, ops.desk
    _asking, session = ops.session()
    _sent, task, _answer = _ask(ops, session, person.id)
    worker = _worker(ops, task)
    for state, reason in (("working", None), ("idle", "budget_exceeded")) * 2:
        ops.hub.clock.advance(30)
        desk.transition(worker, state, reason)
        signals.wait()
    assert _told(owner, task) == ["credit_empty"]
    assert _told(person, task) == ["assigned"]
    moved = owner.browser.put(f"/v1/tasks/{task}/fields", json={"assignee_id": owner.id})
    assert moved.status_code == 200, moved.text
    assert _told(owner, task) == ["credit_empty", "assigned"]


def test_a_step_opened_again_keeps_its_age(ops: Ops, bound: None) -> None:
    """A step that was closed and opened again is as old as its capture, so it comes before a younger one, and its
    person is told of it again once they read the first notice."""
    owner, desk = ops.scene.writer, ops.desk
    _asking, session = ops.session()
    old = _ask(ops, session, owner.id)[1]
    ops.hub.clock.advance(60)
    young = _ask(ops, session, owner.id)[1]
    assert _told(owner, old) == ["assigned"]
    desk.execute("UPDATE hub.notification SET read_at = now() WHERE recipient_id = %s", owner.id)

    def order() -> list[str]:
        return [row["task"]["task_id"] for row in owner.browser.get("/v1/me/open-steps").json()["items"]]

    for status, steps in (("completed", [young]), ("todo", [old, young])):
        ops.hub.clock.advance(60)
        changed = owner.browser.put(f"/v1/tasks/{old}/fields", json={"status": status})
        assert changed.status_code == 200, changed.text
        assert order() == steps, status
    kept = "SELECT a.since = t.created_at FROM hub.task_attention a JOIN hub.task t ON t.id = a.task_id WHERE t.id = %s"
    assert desk.rows(kept, old) == [(True,)]
    assert _told(owner, old) == ["assigned", "assigned"]


def test_a_computer_and_a_quota_choice_an_agent_on_a_step_waits_for_are_told(ops: Ops, bound: None) -> None:
    """As for credit: the admins hear that the workgroup has no computer, the task owner of both waits; the person of
    the step hears of the step alone."""
    scene, desk = ops.scene, ops.desk
    owner, person = scene.writer, scene.reader
    _asking, session = ops.session()
    waiting = _ask(ops, session, person.id)[1]
    quota = _ask(ops, session, person.id)[1]
    worker = _worker(ops, quota)
    until = ops.hub.clock() + timedelta(hours=1)
    desk.execute(
        "UPDATE hub.session SET state = 'suspended', state_reason = 'model_quota_exhausted', wait_until = %s,"
        " dfx_choice = true WHERE id = %s",
        until,
        worker,
    )
    # as the scheduler leaves a started step whose workgroup has no computer
    desk.execute("UPDATE hub.task SET state = 'scheduling', state_reason = 'no_device' WHERE id = %s", waiting)
    for task in (waiting, quota, waiting, quota):  # a second refresh of the same wait tells nobody again
        effects = Effects()
        with ops.hub.pool.connection() as connection, connection.transaction():
            store.refresh(connection, task, ops.hub.clock(), effects)
        effects.flush()
    assert _told(owner, waiting) == ["device_missing"]
    assert _told(owner, quota) == ["quota_choice"]
    assert _told(person, waiting) == _told(person, quota) == ["assigned"]
    needed = "SELECT recipient_id::text, ref FROM hub.notification WHERE kind = 'device.needed'"
    assert desk.rows(needed) == [(scene.admin.id, desk.wg)]


def test_a_step_derived_again_keeps_its_age_and_tells_nobody(ops: Ops, bound: None) -> None:
    """A removed record of an open step (a migration, a lost row) comes back with the time the step was captured, not
    with the last state change of its task, also after the step went to another person: the older step stays first."""
    owner, desk = ops.scene.writer, ops.desk
    _asking, session = ops.session()
    old = _ask(ops, session, ops.scene.admin.id)[1]
    ops.hub.clock.advance(60)
    young = _ask(ops, session, owner.id)[1]
    ops.hub.clock.advance(60)
    moved = owner.browser.put(f"/v1/tasks/{old}/fields", json={"assignee_id": owner.id})
    assert moved.status_code == 200, moved.text
    worker = _worker(ops, old)
    for state in ("working", "idle"):
        ops.hub.clock.advance(5)
        desk.transition(worker, state)

    def order() -> list[str]:
        return [row["task"]["task_id"] for row in owner.browser.get("/v1/me/open-steps").json()["items"]]

    assert order() == [old, young]
    told = [_told(owner, task) for task in (old, young)]
    desk.execute("DELETE FROM hub.task_attention WHERE task_id = ANY(%s::uuid[])", [old, young])
    ops.hub.clock.advance(60)
    assert backfill(ops.hub.app.state.hub) == 2
    assert order() == [old, young]
    kept = "SELECT a.since = t.created_at FROM hub.task_attention a JOIN hub.task t ON t.id = a.task_id WHERE t.id = %s"
    assert desk.rows(kept, old) == desk.rows(kept, young) == [(True,)]
    assert [_told(owner, task) for task in (old, young)] == told


def test_a_member_without_access_to_the_workgroup_is_refused(ops: Ops) -> None:
    """The person must read the workgroup of the asking task: a member of the organization is not enough."""
    asking, session = ops.session()
    ops.desk.execute(
        "UPDATE hub.wg_access SET revoked_seq = 0 WHERE user_id = %s AND wg_id = (SELECT wg_id FROM hub.task"
        " WHERE id = %s)",
        ops.scene.admin.id,
        asking,
    )
    _body, task, answer = _ask(ops, session, ops.scene.admin.id)
    assert answer == {"state": "rejected", "error_code": "params_invalid"}
    assert ops.desk.rows("SELECT count(*) FROM hub.task WHERE id = %s", task) == [(0,)]


def test_a_meta_event_without_a_header_object_is_refused(ops: Ops) -> None:
    _task, session = ops.session()
    body, _task_id = _body(ops, session, ops.scene.admin.id)
    body["person_request"]["meta_event"]["header"] = "task.meta"
    response = ops.register(body, extensions=NOT_CONTRACT)
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["pointers"] == ["/person_request/meta_event/header"]


def test_a_task_id_that_is_taken_is_refused(ops: Ops) -> None:
    """The device chooses the ID of the new task; an ID that names an existing task captures nothing."""
    asking, session = ops.session()
    body = ops.request(session, TYPE)
    body["person_request"] = {"task_id": asking, "assignee_id": ops.scene.admin.id, "meta_event": _meta(ops, asking)}
    response = ops.register(body, extensions=NOT_CONTRACT)
    assert (response.status_code, response.json()["error"]) == (409, "id_conflict"), response.text
    assert ops.desk.rows("SELECT count(*) FROM hub.task WHERE request_operation_id = %s", body["operation_id"]) == [
        (0,)
    ]


def test_a_meta_event_of_another_task_is_refused(ops: Ops) -> None:
    _task, session = ops.session()
    body, _task_id = _body(ops, session, ops.scene.admin.id)
    body["person_request"]["meta_event"] = _meta(ops, new_id())
    response = ops.register(body, extensions=NOT_CONTRACT)
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["pointers"] == ["/person_request/meta_event/header/task"]


def test_a_request_names_a_new_task_or_one_of_the_sessions_workgroup(ops: Ops) -> None:
    """The sealed `task.meta` of a request names a task of the session's workgroup: a new one (captured on acceptance)
    or none of another workgroup, which is `header_invalid` with nothing stored."""
    _task, session = ops.session()
    body, _new = _body(ops, session, ops.scene.admin.id)
    taken = ops.scene.new_task(wg=ops.scene.draft.default_wg)
    body["person_request"]["task_id"] = taken
    body["person_request"]["meta_event"] = _meta(ops, taken)
    response = ops.register(body, extensions=NOT_CONTRACT)
    assert (response.status_code, response.json()) == (400, {"error": "header_invalid"})
    assert ops.desk.rows("SELECT count(*) FROM hub.event WHERE task_id = %s", taken) == [(0,)]
    assert ops.desk.rows("SELECT count(*) FROM hub.operation WHERE id = %s", body["operation_id"]) == [(0,)]


def test_the_task_id_of_a_refused_request_stays_in_the_sessions_workgroup(ops: Ops) -> None:
    """A refused request keeps its sealed `task.meta` without a task; that task ID can later become a task of the
    session's workgroup only, never one of another workgroup (`header_invalid`, nothing created)."""
    scene = ops.scene
    _task, session = ops.session()
    _sent, task, answer = _ask(ops, session, scene.stranger.id)
    assert answer == {"state": "rejected", "error_code": "params_invalid"}
    default = scene.draft.default_wg
    elsewhere = scene.wg_event(scene.admin, "task.meta", task=task, scope_id=default, wg=default)
    body = {"task_id": task, "wg_id": default, "events": [elsewhere]}
    response = scene.admin.browser.post("/v1/tasks", json=body, extensions=NOT_CONTRACT)
    assert (response.status_code, response.json()) == (400, {"error": "header_invalid"})
    assert ops.desk.rows("SELECT count(*) FROM hub.task WHERE id = %s", task) == [(0,)]
    own = scene.wg_event(scene.writer, "task.meta", task=task, scope_id=scene.wg, wg=scene.wg)
    response = scene.writer.browser.post("/v1/tasks", json={"task_id": task, "wg_id": scene.wg, "events": [own]})
    assert response.status_code == 200, response.text


WORK_KINDS = ("task.assigned", "task.status", "task.changed", "task.mentioned")


def _watches(ops: Ops, task: str) -> list[tuple[str, str]]:
    rows = ops.desk.rows(
        "SELECT user_id::text, source FROM hub.task_watcher WHERE task_id = %s AND ended_at IS NULL ORDER BY source",
        task,
    )
    return [(row[0], row[1]) for row in rows]


def _work(actor: Actor) -> list[tuple[str, Any]]:
    signals.wait()
    rows = actor.browser.get("/v1/notifications").json()["notifications"]
    return [(row["kind"], row["detail"]) for row in reversed(rows) if row["kind"] in WORK_KINDS]


def test_the_owner_and_the_person_watch_a_requested_task(ops: Ops, bound: None) -> None:
    """ADR-906 section 9: the creator and each assignee watch a task from that moment - also one a session captured
    with `person.request`, with the session as the actor. The person hears of it by `task.attention` alone, and each
    later change tells the other one."""
    scene = ops.scene
    owner, person = scene.writer, scene.admin
    _asking, session = ops.session()
    task = _ask(ops, session, person.id)[1]
    assert _watches(ops, task) == [(person.id, "assignee"), (owner.id, "creator")]
    audited = ops.desk.rows(
        "SELECT actor_kind, actor_id::text, detail FROM hub.audit WHERE action = 'task.watch' AND task_id = %s"
        " ORDER BY seq",
        task,
    )
    assert audited == [
        ("main_agent", session, {"user_id": owner.id, "source": "creator"}),
        ("main_agent", session, {"user_id": person.id, "source": "assignee"}),
    ]
    assert [note["task_id"] for note in _notes(person, "task.attention")] == [task]
    assert _work(person) == []
    ops.hub.clock.advance(1)
    changed = owner.browser.put(f"/v1/tasks/{task}/fields", json={"urgency": "high"})
    assert changed.status_code == 200, changed.text
    assert _work(person) == [("task.changed", {"by": owner.id, "fields": ["urgency"]})]
    ops.hub.clock.advance(1)
    moved = person.browser.put(f"/v1/tasks/{task}/fields", json={"status": "inProgress"})
    assert moved.status_code == 200, moved.text
    assert _work(owner) == [("task.status", {"by": person.id, "fields": ["status"]})]


def _registration_takes_no_lock_of_the_ranks(ops: Ops) -> None:
    """ADR-906 section 3 (WM-05): the registration that captures a task takes no lock of the ranks (the trigger
    `task_rank_assign` ranks the task on its organization's counter row): it goes through while a move holds
    `RANK_LOCK`; and an insert of the previous hub code after its audit row beside a waiting registration deadlocks
    nothing."""
    _asking, session = ops.session()
    with ops.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (906005, ops.desk.org))
        assert _ask(ops, session, ops.scene.admin.id)[2]["state"] == "accepted"
    body, _task = _body(ops, session, ops.scene.admin.id)
    out: dict[str, Any] = {}
    with ops.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL statement_timeout = '5s'")
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        thread = threading.Thread(target=lambda: out.setdefault("answer", ops.register(body)))
        thread.start()
        deadline = time.monotonic() + 10
        while not ops.desk.rows("SELECT 1 FROM pg_stat_activity WHERE wait_event_type = 'Lock'"):
            assert time.monotonic() < deadline, "the registration never waited for the audit lock"
            time.sleep(0.02)
        connection.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
            " SELECT %s, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at FROM hub.task"
            " WHERE id = %s",
            (new_id(), _asking),
        )
    thread.join(30)
    assert out["answer"].status_code == 200, out["answer"].text


def test_a_registration_takes_no_lock_of_the_ranks(ops: Ops, bound: None) -> None:
    _registration_takes_no_lock_of_the_ranks(ops)


@switched_off
def test_switched_off_a_registration_takes_no_lock_of_the_ranks(ops: Ops, bound: None) -> None:
    _registration_takes_no_lock_of_the_ranks(ops)


def test_a_registration_with_no_rank_left_is_a_conflict(ops: Ops, bound: None, owner: psycopg.Connection[Any]) -> None:
    """The organization has no head left: the registration is `409 conflict` (`rank`) and captures no task."""
    _asking, session = ops.session()
    owner.execute("UPDATE hub.task_counter SET rank_last = %s WHERE org_id = %s", (rank.HEADS - 1, ops.desk.org))
    body, task = _body(ops, session, ops.scene.admin.id)
    answer = ops.register(body)
    assert (answer.status_code, answer.json()) == (409, {"error": "conflict", "detail": {"reason": "rank"}})
    assert ops.desk.rows("SELECT count(*) FROM hub.task WHERE id = %s", task) == [(0,)]


def _registration_beside_a_deadlock(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, errors: list[type[Exception]]
) -> tuple[Any, str]:
    """The registration that captures a task, whose insert the database ends with each of `errors` in turn (a stand-in
    raises them where the insert runs) and then lets through: the answer."""
    original = task_requests.create
    left = list(errors)

    def create(*args: Any, **kwargs: Any) -> Any:
        if left:
            raise left.pop(0)("detected")
        return original(*args, **kwargs)

    monkeypatch.setattr(task_requests, "create", create)
    _asking, session = ops.session()
    body, task = _body(ops, session, ops.scene.admin.id)
    return ops.register(body), task


def _registration_deadlocks(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-906 section 3 (WM-05): one deadlock is run again, as for every registration; a second one, or a
    serialization failure, is `409 conflict` (`hierarchy`) and captures nothing - never a failure."""
    answer, task = _registration_beside_a_deadlock(ops, monkeypatch, [psycopg.errors.DeadlockDetected])
    assert answer.status_code == 200, answer.text
    assert ops.desk.rows("SELECT count(*) FROM hub.task WHERE id = %s", task) == [(1,)]
    cases: list[list[type[Exception]]] = [
        [psycopg.errors.DeadlockDetected, psycopg.errors.DeadlockDetected],
        [psycopg.errors.SerializationFailure],
        [psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure],
    ]
    for errors in cases:
        answer, task = _registration_beside_a_deadlock(ops, monkeypatch, errors)
        assert (answer.status_code, answer.json()) == (409, {"error": "conflict", "detail": {"reason": "hierarchy"}})
        assert ops.desk.rows("SELECT count(*) FROM hub.task WHERE id = %s", task) == [(0,)]


def test_a_deadlock_of_a_registration_that_captures_a_task_is_a_conflict(
    ops: Ops, bound: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _registration_deadlocks(ops, monkeypatch)


@switched_off
def test_switched_off_a_deadlock_of_a_registration_that_captures_a_task_is_a_conflict(
    ops: Ops, bound: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _registration_deadlocks(ops, monkeypatch)


@switched_off
def test_switched_off_a_requested_task_has_no_watchers(ops: Ops, bound: None) -> None:
    scene = ops.scene
    _asking, session = ops.session()
    task = _ask(ops, session, scene.admin.id)[1]
    assert _watches(ops, task) == []
    changed = scene.writer.browser.put(f"/v1/tasks/{task}/fields", json={"urgency": "high"})
    assert changed.status_code == 200, changed.text
    assert _work(scene.admin) == []
    assert [note["task_id"] for note in _notes(scene.admin, "task.attention")] == [task]
