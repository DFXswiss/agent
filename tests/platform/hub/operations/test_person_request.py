"""U-HUB-operations: the open steps sessions recorded with `person.request` (ADR-351, ADR-2911) before the hub refused
it (#3282). A recorded step stays as it was: its task waits for its person in their list until it is closed, an answer
on its whiteboard and its completion reach the asking user (`task.reply`) and the asking session (a durable
`session_ping` and the `ping` hint to its device), and the wait of an agent on it is told. A registration of an older
runner is refused (`test_question_refusals.py`); the ID of the task it names stays in the session's workgroup."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.attention import store
from agent_hub.attention.jobs import backfill
from agent_hub.notifications import pings, signals
from agent_hub.sessions.effects import Effects
from agent_hub.stream import publish
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.events.support import Json
from tests.platform.hub.operations.support import NOT_CONTRACT, Ops, open_step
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


def _body(ops: Ops, session: str, person: str) -> tuple[Json, str]:
    """The registration of a runner before #3282."""
    body, task = ops.request(session, TYPE), new_id()
    body["person_request"] = {"task_id": task, "assignee_id": person, "meta_event": _meta(ops, task)}
    return body, task


def _step(ops: Ops, session: str, person: str, *, urgency: str = "normal") -> str:
    task = open_step(ops, session, person, urgency=urgency)
    signals.wait()
    return task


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
    task = _step(ops, session, person.id, urgency="high")
    assert ops.desk.rows("SELECT category, reason FROM hub.task_attention WHERE task_id = %s", task) == [
        ("needs_decision", "assigned")
    ]
    signals.wait()
    assert [note["task_id"] for note in _notes(person, "task.attention")] == [task]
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
        listed = pings.undelivered(connection, UUID(ops.device.id), ops.hub.clock())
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
    # only the close is the end of the step, by which the page of the device counts it as a wake
    ended = "SELECT ref, step_ended_at = created_at FROM hub.session_ping WHERE session_id = %s"
    assert dict(ops.desk.rows(ended, session)) == {ref: None, task: True}
    assert {note["ref"] for note in _notes(scene.writer, "task.reply")} == {ref, "completed"}


def test_an_answer_sent_to_every_reader_still_reaches_the_asking_session(ops: Ops, bound: None) -> None:
    scene = ops.scene
    _asking, session = ops.session()
    task = _step(ops, session, scene.admin.id)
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


def test_a_step_of_the_task_owner_reaches_them_and_waits_until_it_is_closed(ops: Ops, bound: None) -> None:
    """ADR-2911: what only the task owner can do is a task that waits for them - told at once, listed among their open
    steps, also after they began it, and gone only when it is closed."""
    owner = ops.scene.writer
    _asking, session = ops.session()
    task = _step(ops, session, owner.id, urgency="urgent")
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
    task = _step(ops, session, owner.id)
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
    task = _step(ops, session, owner.id)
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
    task = _step(ops, session, person.id)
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
    old = _step(ops, session, owner.id)
    ops.hub.clock.advance(60)
    young = _step(ops, session, owner.id)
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
    waiting = _step(ops, session, person.id)
    quota = _step(ops, session, person.id)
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
    old = _step(ops, session, ops.scene.admin.id)
    ops.hub.clock.advance(60)
    young = _step(ops, session, owner.id)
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


def test_a_meta_event_without_a_header_object_is_refused(ops: Ops) -> None:
    _task, session = ops.session()
    body, _task_id = _body(ops, session, ops.scene.admin.id)
    body["person_request"]["meta_event"]["header"] = "task.meta"
    response = ops.register(body, extensions=NOT_CONTRACT)
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["pointers"] == ["/person_request/meta_event/header"]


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
    body, task = _body(ops, session, scene.admin.id)
    assert ops.register(body).json() == {"state": "rejected", "error_code": "question_needs_reason"}
    default = scene.draft.default_wg
    elsewhere = scene.wg_event(scene.admin, "task.meta", task=task, scope_id=default, wg=default)
    body = {"task_id": task, "wg_id": default, "events": [elsewhere]}
    response = scene.admin.browser.post("/v1/tasks", json=body, extensions=NOT_CONTRACT)
    assert (response.status_code, response.json()) == (400, {"error": "header_invalid"})
    assert ops.desk.rows("SELECT count(*) FROM hub.task WHERE id = %s", task) == [(0,)]
    own = scene.wg_event(scene.writer, "task.meta", task=task, scope_id=scene.wg, wg=scene.wg)
    response = scene.writer.browser.post("/v1/tasks", json={"task_id": task, "wg_id": scene.wg, "events": [own]})
    assert response.status_code == 200, response.text
