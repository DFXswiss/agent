"""U-HUB-todos: the to-do list of a task (docs/platform/pull-request-records.md, "The to-do list of a task", "The
Agent API"; switch `task_todos`). The hub does the work of a session's `task.todo_list`, `task.todo_add` and
`task.todo_done` when it accepts the registration (`agent_hub.records.operations`); a session never drops a to-do; a
person adds, marks done and drops through the routes (`agent_hub.records.routes`); an open to-do keeps the task open
against `task.complete` and against the hub's own booking (`agent_hub.tasks.completion`). With the switch off the
routes are unknown paths, the types unknown types, and `task.complete` books as before."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.contexts import jobs as context_jobs
from agent_hub.crypto.encoding import format_time
from agent_hub.records import store
from agent_hub.records.store import Finding, NewRecord
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.events.support import Json
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id

REPO = "example-org/example-repo"
HEAD = "a" * 40
NUMBER = 7


def _register(ops: Ops, session: str, op_type: str, **fields: Any) -> tuple[Json, Json]:
    body = ops.request(session, op_type)
    body.update(fields)
    response = ops.register(body)
    assert response.status_code == 200, response.text
    return body, dict(response.json())


def _added(ops: Ops, session: str) -> Json:
    """A session's to-do: the answer of its accepted `task.todo_add`."""
    body, answer = _register(ops, session, "task.todo_add", task_todo={})
    assert answer["state"] == "accepted", answer
    todo = dict(answer["todo"]["todo"])
    assert todo["id"] == body["operation_id"]  # the to-do's ID is the operation's: its text is that params event
    return todo


def _open(ops: Ops, task: str) -> int:
    return int(ops.desk.rows("SELECT open_todos FROM hub.task WHERE id = %s", task)[0][0])


def _repo(ops: Ops) -> str:
    """A listed and coordinated core repository of the scene's organization with an open pull request `NUMBER` at
    `HEAD`."""
    repo = new_id()
    now = ops.hub.clock()
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, %s, %s)",
        repo,
        ops.desk.org,
        REPO,
        now,
    )
    ops.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, %s,"
        " 'Invented change', 'dev-one', false, 'open', 'develop', 'feature/x', %s, %s, %s, 'waiting', true, false,"
        " false, %s, 'reconcile')",
        new_id(),
        ops.desk.org,
        repo,
        NUMBER,
        HEAD,
        now,
        now,
        now,
    )
    return repo


def _overview_only(ops: Ops, repo: str) -> None:
    """The listed repository `repo` read only for the overview: what an unlisted one is (ADR-1516 section 2)."""
    ops.desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", repo)


def _done(ops: Ops, session: str, todo: str, **changed: Any) -> Json:
    fields = {"todo_id": todo, "repo": REPO, "number": NUMBER, "head_sha": HEAD, **changed}
    _body, answer = _register(ops, session, "task.todo_done", task_todo=fields)
    assert answer["state"] == "accepted", answer
    return dict(answer["todo"])


def _audits(ops: Ops, task: str) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in ops.desk.rows(
            "SELECT action, actor_kind, detail FROM hub.audit WHERE task_id = %s AND action LIKE 'task.todo_%%'"
            " ORDER BY seq",
            task,
        )
    ]


# ------------------------------------------------------------------------------------------ a session's operations


def test_a_session_adds_lists_and_marks_its_todos_done(ops: Ops) -> None:
    task, session = ops.session()
    _repo(ops)
    first, second = _added(ops, session), _added(ops, session)
    assert [(todo["position"], todo["origin"], todo["session_id"], todo["state"]) for todo in (first, second)] == [
        (1, "session", session, "open"),
        (2, "session", session, "open"),
    ]
    assert _open(ops, task) == 2
    _, listed = _register(ops, session, "task.todo_list", task_todo={})
    assert [todo["id"] for todo in listed["todo"]["todos"]] == [first["id"], second["id"]]
    assert (listed["todo"]["next_after"], listed["todo"]["open_todos"]) == (None, 2)
    done = _done(ops, session, first["id"])
    assert done["todo"]["state"] == "done"
    assert done["todo"]["done"] == {
        "repo": REPO,
        "number": NUMBER,
        "head_sha": HEAD,
        "session_id": session,
        "by": None,
    }
    assert done["open_todos"] == 1
    assert _open(ops, task) == 1
    _, after = _register(ops, session, "task.todo_list", task_todo={"after": 1})
    assert [todo["id"] for todo in after["todo"]["todos"]] == [second["id"]]
    # one audit row per write, the session as actor; the text never
    rows = _audits(ops, task)
    assert [(action, actor) for action, actor, _detail in rows] == [
        ("task.todo_add", "main_agent"),
        ("task.todo_add", "main_agent"),
        ("task.todo_done", "main_agent"),
    ]
    assert rows[2][2] == {
        "todo_id": first["id"],
        "position": 1,
        "state": "done",
        "number": NUMBER,
        "head_sha": HEAD,
    }


def test_a_refused_work_writes_nothing_and_names_its_reason(ops: Ops) -> None:
    task, session = ops.session()
    _repo(ops)
    todo = _added(ops, session)
    assert _done(ops, session, todo["id"], repo="example-org/unlisted") == {"error": "not_found", "reason": "repo"}
    assert _done(ops, session, new_id()) == {"error": "not_found"}
    _done(ops, session, todo["id"])
    assert _done(ops, session, todo["id"]) == {"error": "params_invalid", "reason": "todo_state"}
    other_task, other_session = ops.session()
    foreign = _added(ops, other_session)
    # a session acts on the list of its own task only
    assert _done(ops, session, foreign["id"]) == {"error": "not_found"}
    assert (_open(ops, task), _open(ops, other_task)) == (0, 1)
    ops.desk.execute("UPDATE hub.task SET open_todos = 200 WHERE id = %s", task)
    _body, full = _register(ops, session, "task.todo_add", task_todo={})
    assert full["todo"] == {"error": "limit_exceeded", "reason": "open_todos_limit"}
    assert len(ops.desk.rows("SELECT id FROM hub.task_todo_item WHERE task_id = %s", task)) == 1


def test_a_session_marks_no_todo_done_by_a_repository_read_only_for_the_overview(ops: Ops) -> None:
    task, session = ops.session()
    _overview_only(ops, _repo(ops))
    todo = _added(ops, session)
    assert _done(ops, session, todo["id"]) == {"error": "not_found", "reason": "repo"}
    assert _open(ops, task) == 1
    assert [action for action, _actor, _detail in _audits(ops, task)] == ["task.todo_add"]


def test_a_session_never_drops_a_todo(ops: Ops) -> None:
    _task, session = ops.session()
    todo = _added(ops, session)
    _body, answer = _register(ops, session, "task.todo_drop", task_todo={"todo_id": todo["id"]})
    assert answer == {"state": "denied", "error_code": "rights_denied"}


@pytest.mark.parametrize(
    ("op_type", "fields"),
    [
        ("task.todo_list", {}),
        ("task.todo_add", {}),
        ("task.todo_done", {}),
        ("task.todo_add", {"task_todo": {"after": 1}}),
        ("task.todo_list", {"task_todo": {"todo_id": "0193f1a0-0000-7000-8000-000000000202"}}),
        ("task.todo_done", {"task_todo": {"todo_id": "0193f1a0-0000-7000-8000-000000000202"}}),
        ("task.complete", {"task_todo": {"after": 1}}),
    ],
)
def test_a_registration_without_its_fitting_field_is_rejected(ops: Ops, op_type: str, fields: Json) -> None:
    _task, session = ops.session()
    body, answer = _register(ops, session, op_type, **fields)
    assert answer == {"state": "rejected", "error_code": "params_invalid"}
    assert ops.state(body["operation_id"]) == "rejected"


def test_a_repetition_writes_nothing_and_answers_as_it_stands(ops: Ops) -> None:
    task, session = ops.session()
    _repo(ops)
    body = ops.request(session, "task.todo_add")
    body["task_todo"] = {}
    assert ops.register(body).status_code == 200
    again = ops.register(body).json()
    assert (again["replayed"], again["todo"]["todo"]["id"], again["todo"]["open_todos"]) == (
        True,
        body["operation_id"],
        1,
    )
    _done(ops, session, body["operation_id"])
    later = ops.register(body).json()
    assert (later["todo"]["todo"]["state"], later["todo"]["open_todos"]) == ("done", 0)
    assert len(ops.desk.rows("SELECT id FROM hub.task_todo_item WHERE task_id = %s", task)) == 1
    assert [action for action, _actor, _detail in _audits(ops, task)] == ["task.todo_add", "task.todo_done"]


# ------------------------------------------------------------------------------------------ the routes of a person


def test_a_person_adds_marks_done_and_drops(ops: Ops) -> None:
    task, _session = ops.session()
    _repo(ops)
    writer = ops.scene.writer
    added = writer.browser.post(f"/v1/tasks/{task}/todos", json={"todo_id": new_id()})
    assert added.status_code == 200, added.text
    first = added.json()["todo"]
    assert (first["origin"], first["created_by"], added.json()["open_todos"]) == ("person", writer.id, 1)
    second = writer.browser.post(f"/v1/tasks/{task}/todos", json={"todo_id": new_id()}).json()["todo"]
    done = writer.browser.post(
        f"/v1/tasks/{task}/todos/{first['id']}/done", json={"repo": REPO, "number": NUMBER, "head_sha": HEAD}
    )
    assert done.status_code == 200, done.text
    assert done.json()["todo"]["done"]["by"] == writer.id
    dropped = writer.browser.post(f"/v1/tasks/{task}/todos/{second['id']}/drop", json={})
    assert dropped.status_code == 200, dropped.text
    assert (dropped.json()["todo"]["dropped_by"], dropped.json()["open_todos"]) == (writer.id, 0)
    again = writer.browser.post(f"/v1/tasks/{task}/todos/{second['id']}/drop", json={})
    assert (again.status_code, again.json()["detail"]["reason"]) == (409, "todo_state")
    taken = writer.browser.post(f"/v1/tasks/{task}/todos", json={"todo_id": first["id"]})
    assert (taken.status_code, taken.json()["detail"]["reason"]) == (409, "todo_exists")
    listed = ops.scene.reader.browser.get(f"/v1/tasks/{task}/todos")
    assert listed.status_code == 200, listed.text
    assert [(todo["id"], todo["state"]) for todo in listed.json()["todos"]] == [
        (first["id"], "done"),
        (second["id"], "dropped"),
    ]
    assert [(action, actor) for action, actor, _detail in _audits(ops, task)] == [
        ("task.todo_add", "user"),
        ("task.todo_add", "user"),
        ("task.todo_done", "user"),
        ("task.todo_drop", "user"),
    ]


def test_a_person_marks_no_todo_done_by_a_repository_read_only_for_the_overview(ops: Ops) -> None:
    task, _session = ops.session()
    _overview_only(ops, _repo(ops))
    writer = ops.scene.writer
    todo = writer.browser.post(f"/v1/tasks/{task}/todos", json={"todo_id": new_id()}).json()["todo"]
    done = writer.browser.post(
        f"/v1/tasks/{task}/todos/{todo['id']}/done", json={"repo": REPO, "number": NUMBER, "head_sha": HEAD}
    )
    assert (done.status_code, done.json()) == (404, {"error": "not_found", "detail": {"reason": "repo"}})
    assert _open(ops, task) == 1
    assert [action for action, _actor, _detail in _audits(ops, task)] == ["task.todo_add"]


def test_a_reader_lists_and_may_not_write_and_a_stranger_sees_nothing(ops: Ops) -> None:
    task, session = ops.session()
    todo = _added(ops, session)
    reader, stranger = ops.scene.reader, ops.scene.stranger
    assert reader.browser.get(f"/v1/tasks/{task}/todos").status_code == 200
    assert reader.browser.post(f"/v1/tasks/{task}/todos", json={"todo_id": new_id()}).status_code == 403
    assert reader.browser.post(f"/v1/tasks/{task}/todos/{todo['id']}/drop", json={}).status_code == 403
    assert stranger.browser.get(f"/v1/tasks/{task}/todos").status_code == 404
    assert stranger.browser.post(f"/v1/tasks/{task}/todos/{todo['id']}/drop", json={}).status_code == 404
    assert _open(ops, task) == 1


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("", {}),
        ("", {"todo_id": "not-an-id"}),
        ("/{todo}/done", {"repo": REPO, "number": NUMBER}),
        ("/{todo}/done", {"repo": REPO, "number": 0, "head_sha": HEAD}),
        ("/{todo}/drop", {"reason": "obsolete"}),
    ],
)
def test_a_body_out_of_form_is_refused(ops: Ops, path: str, body: Json) -> None:
    task, session = ops.session()
    todo = _added(ops, session)
    response = ops.scene.writer.browser.post(f"/v1/tasks/{task}/todos" + path.format(todo=todo["id"]), json=body)
    assert response.status_code == 400, response.text


def test_the_todos_a_pull_request_left_for_members_only(ops: Ops) -> None:
    task, session = ops.session()
    repo = _repo(ops)
    with ops.hub.app.state.hub.pool.connection() as connection:
        stored = store.insert_record(
            connection,
            NewRecord(
                org=UUID(ops.desk.org),
                wg=UUID(ops.desk.wg),
                repo=UUID(repo),
                number=NUMBER,
                kind="review",
                head=HEAD,
                session=UUID(session),
                task=UUID(task),
                at=ops.hub.clock(),
                run=1,
                passes=1,
                models=("model-one",),
                findings=(Finding("task_todo"), Finding("task_todo")),
            ),
            todo_task=UUID(task),
        )
    path = f"/v1/orgs/{ops.desk.org}/pulls/{REPO}/{NUMBER}/todos"
    response = ops.scene.reader.browser.get(path)
    assert response.status_code == 200, response.text
    found = response.json()
    assert [todo["id"] for todo in found["todos"]] == [str(todo) for todo in stored.opened[::-1]]
    assert found["todos"][0]["pull"] == {"repo": REPO, "number": NUMBER}
    assert found["next_before"] is None
    assert ops.scene.stranger.browser.get(path).status_code in (403, 404)
    assert ops.scene.reader.browser.get(f"/v1/orgs/{ops.desk.org}/pulls/{REPO}/{NUMBER + 1}/todos").json() == {
        "todos": [],
        "next_before": None,
    }
    assert ops.scene.reader.browser.get(f"/v1/orgs/{ops.desk.org}/pulls/example-org/other/1/todos").status_code == 404


def test_the_todos_of_a_pull_request_of_a_repository_read_only_for_the_overview_are_not_found(ops: Ops) -> None:
    repo = _repo(ops)
    path = f"/v1/orgs/{ops.desk.org}/pulls/{REPO}/{NUMBER}/todos"
    assert ops.scene.reader.browser.get(path).status_code == 200
    _overview_only(ops, repo)
    response = ops.scene.reader.browser.get(path)
    assert (response.status_code, response.json()) == (404, {"error": "not_found", "detail": {"reason": "repo"}})


# ------------------------------------------------------------------------------------------ the finished condition


def _end_turn(ops: Ops, session: str) -> None:
    seq = ops.outbox.position() + 1
    statuses = ops.outbox.statuses(ops.outbox.transition(seq, session, "idle"))
    assert all(status == "ok" for _seq, status, _error in statuses), statuses


def _state(ops: Ops, task: str) -> str:
    return str(ops.desk.rows("SELECT state FROM hub.task WHERE id = %s", task)[0][0])


def test_an_open_todo_refuses_task_complete_and_holds_the_booking(ops: Ops) -> None:
    task, session = ops.session()
    _repo(ops)
    todo = _added(ops, session)
    _body, answer = _register(ops, session, "task.complete", task_todo={})
    assert answer["todo"] == {"error": "params_invalid", "reason": "open_todos", "open_todos": 1}
    # a device that does not know the second condition is not asked; the hub's booking holds the task all the same
    older, _answer = ops.decide(session, "task.complete")
    ops.finish(older)
    _end_turn(ops, session)
    assert _state(ops, task) == "idle"
    _done(ops, session, todo["id"])
    body, booked = _register(ops, session, "task.complete", task_todo={})
    assert "todo" not in booked
    ops.finish(body["operation_id"])
    seq = ops.outbox.position() + 1
    assert ops.outbox.statuses(ops.outbox.transition(seq, session, "working"))[0][1] == "ok"
    _end_turn(ops, session)
    assert _state(ops, task) == "closed"


def test_an_open_todo_holds_the_booking_of_a_merged_pull_request(ops: Ops) -> None:
    task, session = ops.session()
    _repo(ops)
    response = ops.fleet.client(ops.device).post(
        "/v1/device/pr-links", json={"session_id": session, "epoch": 1, "tag": TAG}
    )
    assert response.status_code == 200, response.text
    todo = _added(ops, session)
    ops.hub.clock.advance(1)
    item = {"session_id": session, "epoch": 1, "tag": TAG, "outcome": "merged", "at": format_time(ops.hub.clock())}
    reported = ops.fleet.client(ops.device).post("/v1/device/pr-outcomes", json={"items": [item]})
    assert reported.status_code == 200, reported.text
    assert reported.json()["items"][0]["task"] == {"task_id": task, "state": "open", "waiting": "todos_open"}
    assert _state(ops, task) != "closed"
    assert context_jobs.pulls_done(ops.hub.app.state.hub) == 0
    _done(ops, session, todo["id"])
    assert context_jobs.pulls_done(ops.hub.app.state.hub) == 1
    assert _state(ops, task) == "closed"


# ------------------------------------------------------------------------------------------ the switch off


@switched_off
def test_everything_is_as_before_while_the_switch_is_off(ops: Ops) -> None:
    task, session = ops.session()
    for op_type, field in (
        ("task.todo_list", {}),
        ("task.todo_add", {}),
        ("task.todo_done", {"todo_id": new_id(), "repo": REPO, "number": NUMBER, "head_sha": HEAD}),
        ("task.todo_drop", {"todo_id": new_id()}),
    ):
        _, answer = _register(ops, session, op_type, task_todo=field)
        assert answer == {"state": "rejected", "error_code": "unknown_type"}
    writer = ops.scene.writer
    assert writer.browser.get(f"/v1/tasks/{task}/todos").status_code == 404
    assert writer.browser.post(f"/v1/tasks/{task}/todos", json={"todo_id": new_id()}).status_code == 404
    assert writer.browser.get(f"/v1/orgs/{ops.desk.org}/pulls/{REPO}/{NUMBER}/todos").status_code == 404
    # a count the hub kept beforehand holds nothing while the switch is off
    ops.desk.execute("UPDATE hub.task SET open_todos = 1 WHERE id = %s", task)
    body, answer = _register(ops, session, "task.complete", task_todo={})
    assert "todo" not in answer
    ops.finish(body["operation_id"])
    _end_turn(ops, session)
    assert _state(ops, task) == "closed"
