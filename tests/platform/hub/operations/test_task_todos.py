"""U-HUB-todos: the to-do list of a task (docs/platform/pull-request-records.md, "The to-do list of a task", "The
Agent API"; switch `task_todos`). The hub does the work of a session's `task.todo_list`, `task.todo_add` and
`task.todo_done` when it accepts the registration (`agent_hub.records.operations`); a session never drops a to-do; a
person adds, marks done, drops and reopens through the routes (`agent_hub.records.routes`); an open to-do keeps the task
open against `task.complete` and against the hub's own booking (`agent_hub.tasks.completion`). With the switch off the
routes are unknown paths, the types unknown types, and `task.complete` books as before."""

from __future__ import annotations

import threading
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.contexts import jobs as context_jobs
from agent_hub.crypto.encoding import format_time
from agent_hub.features import TASK_TODOS
from agent_hub.records import contained, store
from agent_hub.records import operations as todo_ops
from agent_hub.records.store import Finding, NewRecord
from agent_hub.sessions import taskstate
from tests.platform import feature_switches
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.events.support import Json
from tests.platform.hub.lock_waits import LIMIT, until_waiting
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


def _ours(ops: Ops, repo: str, task: str) -> str:
    """The task's link of the pull request `NUMBER` of `repo` (`hub.core_pull_task`, a push of the task's session): the
    hub then keeps the task as the pull request's responsible task (`core_pull.responsible_task`), so a to-do of the
    task is done by it (`todos.done_pull`)."""
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
        " VALUES (%s, %s, %s, %s, %s, %s, 'pushed', 'operation', %s)",
        new_id(),
        ops.desk.org,
        repo,
        NUMBER,
        task,
        new_id(),
        ops.hub.clock(),
    )
    return repo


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
    _ours(ops, _repo(ops), task)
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
    _ours(ops, _repo(ops), task)
    todo = _added(ops, session)
    # a repository the organization does not list may have a row of its own (`pull_records_all_repositories` on):
    # without one the pull request is unknown (contracts/changes/PULL-RECORDS-ALL-REPOSITORIES.md)
    assert _done(ops, session, todo["id"], repo="example-org/unlisted") == {"error": "not_found", "reason": "pull"}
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
    # the task's own pull request at its head: the coordination alone refuses
    _overview_only(ops, _ours(ops, _repo(ops), task))
    todo = _added(ops, session)
    assert _done(ops, session, todo["id"]) == {"error": "not_found", "reason": "repo"}
    assert _open(ops, task) == 1
    assert [action for action, _actor, _detail in _audits(ops, task)] == ["task.todo_add"]


def test_a_session_never_drops_a_todo(ops: Ops) -> None:
    _task, session = ops.session()
    todo = _added(ops, session)
    _body, answer = _register(ops, session, "task.todo_drop", task_todo={"todo_id": todo["id"]})
    assert answer == {"state": "denied", "error_code": "rights_denied"}


def _queued_again(ops: Ops, repo: str) -> bool:
    """Whether the repository's row of the queue of the release count (`hub.release_todos_due`) is open; then marks it
    counted, as the job does, for the next write."""
    found: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT counted_at IS NULL FROM hub.release_todos_due WHERE repo_id = %s", repo
    )
    ops.desk.execute("UPDATE hub.release_todos_due SET counted_at = %s WHERE repo_id = %s", ops.hub.clock(), repo)
    return found == [(True,)]


def test_each_write_of_a_session_and_a_person_queues_the_release_count_of_a_linked_task(ops: Ops) -> None:
    """The switch reads of the writers (`operations/register.py`, `records/routes.py`): with `task_todos` on, each write
    of a linked task's to-dos opens its repository's row of the queue again (`agent_hub.records.contained.TASK`); off,
    neither writer exists (`test_everything_is_as_before_while_the_switch_is_off`)."""
    task, session = ops.session()
    repo = _ours(ops, _repo(ops), task)
    writer = ops.scene.writer
    queued: list[bool] = []
    first = _added(ops, session)
    queued.append(_queued_again(ops, repo))
    _done(ops, session, first["id"])
    queued.append(_queued_again(ops, repo))
    added = [writer.browser.post(f"/v1/tasks/{task}/todos", json={"todo_id": new_id()}) for _ in range(2)]
    assert [response.status_code for response in added] == [200, 200]
    queued.append(_queued_again(ops, repo))
    todos = [response.json()["todo"]["id"] for response in added]
    done = {"repo": REPO, "number": NUMBER, "head_sha": HEAD}
    assert writer.browser.post(f"/v1/tasks/{task}/todos/{todos[0]}/done", json=done).status_code == 200
    queued.append(_queued_again(ops, repo))
    assert writer.browser.post(f"/v1/tasks/{task}/todos/{todos[1]}/drop", json={}).status_code == 200
    queued.append(_queued_again(ops, repo))
    assert queued == [True] * 5
    assert _queued_again(ops, repo) is False  # marked: nothing opened it since


@pytest.mark.parametrize(
    ("op_type", "fields"),
    [
        ("task.todo_list", {}),
        ("task.todo_add", {}),
        ("task.todo_done", {}),
        ("task.todo_add", {"task_todo": {"after": 1}}),
        ("task.todo_add", {"task_todo": {"texts": True}}),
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
    _ours(ops, _repo(ops), task)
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
    _ours(ops, _repo(ops), task)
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


def _reopen(ops: Ops, task: str, todo: str) -> Any:
    return ops.scene.writer.browser.post(f"/v1/tasks/{task}/todos/{todo}/reopen", json={})


def test_a_person_reopens_a_done_or_dropped_todo(ops: Ops) -> None:
    """`POST .../reopen`: a done and a dropped to-do are open again, no longer naming who did or dropped them; the
    task's count grows with each; an open one is `409 conflict` `todo_state`; one audit row each, the person as
    actor."""
    task, _session = ops.session()
    _ours(ops, _repo(ops), task)
    writer = ops.scene.writer
    first = writer.browser.post(f"/v1/tasks/{task}/todos", json={"todo_id": new_id()}).json()["todo"]
    second = writer.browser.post(f"/v1/tasks/{task}/todos", json={"todo_id": new_id()}).json()["todo"]
    done = {"repo": REPO, "number": NUMBER, "head_sha": HEAD}
    assert writer.browser.post(f"/v1/tasks/{task}/todos/{first['id']}/done", json=done).status_code == 200
    assert writer.browser.post(f"/v1/tasks/{task}/todos/{second['id']}/drop", json={}).status_code == 200
    assert _open(ops, task) == 0
    again = _reopen(ops, task, first["id"])
    assert again.status_code == 200, again.text
    reopened = again.json()["todo"]
    assert (reopened["id"], reopened["state"], reopened["done"], again.json()["open_todos"]) == (
        first["id"],
        "open",
        None,
        1,
    )
    back = _reopen(ops, task, second["id"])
    assert back.status_code == 200, back.text
    assert (back.json()["todo"]["state"], back.json()["todo"]["dropped_by"], back.json()["open_todos"]) == (
        "open",
        None,
        2,
    )
    assert _open(ops, task) == 2
    twice = _reopen(ops, task, first["id"])
    assert (twice.status_code, twice.json()["detail"]["reason"]) == (409, "todo_state")
    assert _reopen(ops, task, new_id()).status_code == 404
    rows = _audits(ops, task)
    assert [(action, actor) for action, actor, _detail in rows][-2:] == [
        ("task.todo_reopen", "user"),
        ("task.todo_reopen", "user"),
    ]
    assert rows[-2][2] == {"todo_id": first["id"], "position": 1, "state": "open"}
    assert _open(ops, task) == 2


def test_a_reopen_respects_the_limit_of_open_todos_and_the_rights(ops: Ops) -> None:
    """The same rights as done and drop (`task:write` of a member: a reader `403`, a stranger `404`), and the task's
    limit of open to-dos (`413 quota_exceeded` `open_todos_limit`); a refusal writes nothing."""
    task, _session = ops.session()
    writer = ops.scene.writer
    todo = writer.browser.post(f"/v1/tasks/{task}/todos", json={"todo_id": new_id()}).json()["todo"]
    assert writer.browser.post(f"/v1/tasks/{task}/todos/{todo['id']}/drop", json={}).status_code == 200
    path = f"/v1/tasks/{task}/todos/{todo['id']}/reopen"
    assert ops.scene.reader.browser.post(path, json={}).status_code == 403
    assert ops.scene.stranger.browser.post(path, json={}).status_code == 404
    ops.desk.execute("UPDATE hub.task SET open_todos = 200 WHERE id = %s", task)
    full = _reopen(ops, task, todo["id"])
    assert (full.status_code, full.json()["detail"]["reason"]) == (413, "open_todos_limit")
    assert _open(ops, task) == 200
    state = ops.desk.rows("SELECT state FROM hub.task_todo_item WHERE id = %s", todo["id"])
    assert state == [("dropped",)]
    assert "task.todo_reopen" not in [action for action, _actor, _detail in _audits(ops, task)]


@pytest.mark.parametrize("on", [False, True])
def test_a_reopen_queues_the_release_count_of_a_linked_task_only_while_on(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    """The release count of #2406 (`agent_hub.records.contained`): a person's reopen of a to-do of a task linked to a
    pull request passes the switch `task_todos` (`contained.on`) through `post_todo_reopen` and `todos.reopen` to the
    store's `reopen_todo` as `count_contained`, as add, done and drop do. On, the task's repository is queued again;
    off, the store gets `count_contained` false, so it runs not one statement more
    (`tests/platform/hub/records/test_contained.py`, `reopen_todo` in `_store_writes`), and the queue's row stays."""
    task, _session = ops.session()
    repo = _ours(ops, _repo(ops), task)
    writer = ops.scene.writer
    todo = writer.browser.post(f"/v1/tasks/{task}/todos", json={"todo_id": new_id()}).json()["todo"]
    assert writer.browser.post(f"/v1/tasks/{task}/todos/{todo['id']}/drop", json={}).status_code == 200
    # the add and the drop queued the repository while the switch is on; the job counted it
    ops.desk.execute("UPDATE hub.release_todos_due SET counted_at = requested_at WHERE repo_id = %s", repo)
    passed: list[bool] = []
    original = store.reopen_todo

    def reopen_todo(*args: Any, count_contained: bool = False, **kwargs: Any) -> store.Todo:
        passed.append(count_contained)
        return original(*args, count_contained=count_contained, **kwargs)

    def switch(switches: Any) -> bool:
        return on

    monkeypatch.setattr(store, "reopen_todo", reopen_todo)
    monkeypatch.setattr(contained, "on", switch)
    again = _reopen(ops, task, todo["id"])
    assert again.status_code == 200, again.text
    assert passed == [on]
    open_again = ops.desk.rows("SELECT counted_at IS NULL FROM hub.release_todos_due WHERE repo_id = %s", repo)
    assert open_again == [(on,)]


def test_a_person_marks_no_todo_done_by_a_repository_read_only_for_the_overview(ops: Ops) -> None:
    task, _session = ops.session()
    # the task's own pull request at its head: the coordination alone refuses
    _overview_only(ops, _ours(ops, _repo(ops), task))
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
        ("/{todo}/reopen", {"reason": "not done yet"}),
    ],
)
def test_a_body_out_of_form_is_refused(ops: Ops, path: str, body: Json) -> None:
    task, session = ops.session()
    todo = _added(ops, session)
    target = f"/v1/tasks/{task}/todos" + path.format(todo=todo["id"])
    response = ops.scene.writer.browser.post(target, json=body, extensions={"contract": False})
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


def test_the_tasks_list_names_the_run_of_each_review_record_and_a_sessions_list_does_not(ops: Ops) -> None:
    """#2413: the route of the task's list answers `review_runs`, the run of the review record each review to-do of the
    page came from, by the record's ID; a person's to-do adds no entry; the result of `task.todo_list` carries no such
    field (its contract is the guest's)."""
    task, session = ops.session()
    repo = _repo(ops)
    stored: list[store.Stored] = []
    with ops.hub.app.state.hub.pool.connection() as connection:
        for run in (1, 2):
            new = NewRecord(
                org=UUID(ops.desk.org),
                wg=UUID(ops.desk.wg),
                repo=UUID(repo),
                number=NUMBER,
                kind="review",
                head=HEAD,
                session=UUID(session),
                task=UUID(task),
                at=ops.hub.clock(),
                run=run,
                passes=1,
                models=("model-one",),
                findings=(Finding("task_todo"),),
            )
            stored.append(store.insert_record(connection, new, todo_task=UUID(task)))
    ops.scene.writer.browser.post(f"/v1/tasks/{task}/todos", json={"todo_id": new_id()})
    response = ops.scene.reader.browser.get(f"/v1/tasks/{task}/todos")
    assert response.status_code == 200, response.text
    listed = response.json()
    assert [(todo["origin"], todo["record_id"]) for todo in listed["todos"]] == [
        ("review", str(stored[0].record.id)),
        ("review", str(stored[1].record.id)),
        ("person", None),
    ]
    assert listed["review_runs"] == {str(stored[0].record.id): 1, str(stored[1].record.id): 2}
    assert ops.scene.reader.browser.get(f"/v1/tasks/{task}/todos", params={"after": 2}).json()["review_runs"] == {}
    _, answer = _register(ops, session, "task.todo_list", task_todo={})
    assert len(answer["todo"]["todos"]) == 3
    assert "review_runs" not in answer["todo"]


def test_the_tasks_list_names_the_verdict_that_holds_the_words_of_a_review_todo(ops: Ops) -> None:
    """#4476: `review_texts` names by the record's ID the `review.verdict` decided at the record's time in its session,
    not an earlier or later one; a record without such a verdict has no entry. A session's list answers it only when it
    asked with `texts`."""
    task, session = ops.session()
    repo = _repo(ops)
    verdicts, stored = [], []
    # the third record stands a millisecond after its verdict's decision, so no verdict of the session gave it
    for run, head, late in ((1, HEAD, 0), (2, HEAD, 0), (1, "b" * 40, 1)):
        operation, _answer = ops.decide(session, "review.verdict")
        at = ops.desk.rows("SELECT decided_at FROM hub.operation WHERE id = %s", operation)[0][0]
        ops.hub.clock.advance(1)
        verdicts.append(operation)
        with ops.hub.app.state.hub.pool.connection() as connection:
            new = NewRecord(
                org=UUID(ops.desk.org),
                wg=UUID(ops.desk.wg),
                repo=UUID(repo),
                number=NUMBER,
                kind="review",
                head=head,
                session=UUID(session),
                task=UUID(task),
                at=at + timedelta(milliseconds=late),
                run=run,
                passes=1,
                models=("model-one",),
                findings=(Finding("task_todo"),),
            )
            stored.append(str(store.insert_record(connection, new, todo_task=UUID(task)).record.id))
    # the device asked for the second verdict three days before the hub decided it
    with ops.hub.app.state.hub.pool.connection() as connection:
        connection.execute(
            "UPDATE hub.operation SET created_at = created_at - interval '3 days' WHERE id = %s", (verdicts[1],)
        )
    # and the session asked for thousands of operations since: neither their number nor the time hides the verdict
    ops.desk.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " created_at, decided_at) SELECT overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid, org_id,"
        " wg_id, task_id, session_id, device_id, actor_id, 'github.comment', 'succeeded',"
        " created_at + n * interval '1 second', created_at + n * interval '1 second' FROM hub.operation"
        " CROSS JOIN generate_series(1, 3000) n WHERE id = %s",
        verdicts[1],
    )
    path = f"/v1/tasks/{task}/todos"
    expected = {
        record: {"operation_id": verdict, "wg_id": ops.desk.wg, "task_id": task}
        for record, verdict in zip(stored[:2], verdicts[:2], strict=True)
    }
    assert ops.scene.reader.browser.get(path).json()["review_texts"] == expected
    _, asked = _register(ops, session, "task.todo_list", task_todo={"texts": True})
    assert asked["todo"]["review_texts"] == expected
    _, older = _register(ops, session, "task.todo_list", task_todo={})
    assert "review_texts" not in older["todo"]
    assert {todo["record_id"] for todo in older["todo"]["todos"]} == set(stored)


def test_the_tasks_list_answers_the_page_asked_for_and_its_total(ops: Ops) -> None:
    """#2825: the route answers `limit` to-dos and, on every page, `total`: every to-do of the task the pages list,
    whatever its state - a refused add takes no position, so the total has no gap. The result of `task.todo_list`
    carries no such field (its contract is the guest's)."""
    task, session = ops.session()
    writer, path = ops.scene.writer.browser, f"/v1/tasks/{task}/todos"
    ids = [_added(ops, session)["id"] for _ in range(3)]
    assert writer.post(path, json={"todo_id": ids[0]}).status_code == 409  # refused: the ID exists
    assert writer.post(f"{path}/{ids[1]}/drop", json={}).status_code == 200
    ids.append(new_id())
    assert writer.post(path, json={"todo_id": ids[3]}).status_code == 200

    def page(**params: str) -> Json:
        response = ops.scene.reader.browser.get(path, params=params)
        assert response.status_code == 200, response.text
        return dict(response.json())

    whole = page()
    assert ([todo["id"] for todo in whole["todos"]], whole["next_after"], whole["total"]) == (ids, None, 4)
    assert (whole["open_todos"], whole["todos"][1]["state"]) == (3, "dropped")
    first = page(limit="3")
    assert ([todo["id"] for todo in first["todos"]], first["next_after"], first["total"]) == (ids[:3], 3, 4)
    last = page(limit="3", after="3")
    assert ([todo["id"] for todo in last["todos"]], last["next_after"], last["total"]) == (ids[3:], None, 4)
    empty, _session = ops.session()
    assert ops.scene.reader.browser.get(f"/v1/tasks/{empty}/todos").json()["total"] == 0
    outside = [("limit", value) for value in ("0", "51")]
    for name, value in outside + [(name, value) for name in ("limit", "after") for value in ("", "x", "9" * 5000)]:
        refused = writer.get(path, params={name: value}, extensions={"contract": False})
        assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid"), (name, value[:9])
    _, answer = _register(ops, session, "task.todo_list", task_todo={})
    assert "total" not in answer["todo"]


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


def _answered(ops: Ops, session: str) -> None:
    """The device reports the end of the session's to-do operations at once: the hub did their work at the
    registration, and the executor only hands its answer on (`agent_runner.operations.executors.todo_answer`). An
    operation left `accepted` would be one that still runs, which keeps its task `working` and so holds the booking
    for itself (ADR-4581), not for the open to-do these tests are about."""
    accepted = "SELECT id::text FROM hub.operation WHERE session_id = %s AND state = 'accepted' ORDER BY id"
    for (operation,) in ops.desk.rows(accepted, session):
        ops.finish(operation)


def test_an_open_todo_refuses_task_complete_and_holds_the_booking(ops: Ops) -> None:
    task, session = ops.session()
    _ours(ops, _repo(ops), task)
    todo = _added(ops, session)
    _answered(ops, session)
    refused, answer = _register(ops, session, "task.complete", task_todo={})
    assert answer["todo"] == {"error": "params_invalid", "reason": "open_todos", "open_todos": 1}
    # the device fails the refused report with the hub's error (`executors.book_done`)
    ops.finish(refused["operation_id"], "failed", error_code="params_invalid", retryable=False)
    # a device that does not know the second condition is not asked; the hub's booking holds the task all the same
    older, _answer = ops.decide(session, "task.complete")
    ops.finish(older)
    _end_turn(ops, session)
    assert _state(ops, task) == "idle"
    # the next turn of the session: it marks the to-do done and reports again
    ops.hub.clock.advance(1)
    seq = ops.outbox.position() + 1
    assert ops.outbox.statuses(ops.outbox.transition(seq, session, "working"))[0][1] == "ok"
    _done(ops, session, todo["id"])
    _answered(ops, session)
    body, booked = _register(ops, session, "task.complete", task_todo={})
    assert "todo" not in booked
    ops.finish(body["operation_id"])
    _end_turn(ops, session)
    assert _state(ops, task) == "closed"


def test_an_open_todo_holds_the_booking_of_a_merged_pull_request(ops: Ops) -> None:
    task, session = ops.session()
    _ours(ops, _repo(ops), task)
    response = ops.fleet.client(ops.device).post(
        "/v1/device/pr-links", json={"session_id": session, "epoch": 1, "tag": TAG}
    )
    assert response.status_code == 200, response.text
    todo = _added(ops, session)
    _answered(ops, session)
    ops.hub.clock.advance(1)
    item = {"session_id": session, "epoch": 1, "tag": TAG, "outcome": "merged", "at": format_time(ops.hub.clock())}
    reported = ops.fleet.client(ops.device).post("/v1/device/pr-outcomes", json={"items": [item]})
    assert reported.status_code == 200, reported.text
    assert reported.json()["items"][0]["task"] == {"task_id": task, "state": "open", "waiting": "todos_open"}
    assert _state(ops, task) != "closed"
    # the job takes no task with a working session, so the turn ends first: from here the open to-do alone holds it
    _end_turn(ops, session)
    assert _state(ops, task) == "idle"
    assert context_jobs.pulls_done(ops.hub.app.state.hub) == 0
    # the next turn of the session: it marks the to-do done, and the job books the task once that turn ended. An
    # operation that ends at rest would be a step the hub wakes the session for (ADR-4685)
    ops.hub.clock.advance(1)
    seq = ops.outbox.position() + 1
    assert ops.outbox.statuses(ops.outbox.transition(seq, session, "working"))[0][1] == "ok"
    _done(ops, session, todo["id"])
    _answered(ops, session)
    _end_turn(ops, session)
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
    # the route of #2411 does not exist either: the answer of an unknown path, and nothing written
    reopen = writer.browser.post(f"/v1/tasks/{task}/todos/{new_id()}/reopen", json={})
    unknown = writer.browser.post(f"/v1/tasks/{task}/todos/{new_id()}/unknown", json={})
    assert (reopen.status_code, reopen.json()) == (unknown.status_code, unknown.json())
    assert reopen.status_code == 404
    assert "task.todo_reopen" not in [action for action, _actor, _detail in _audits(ops, task)]
    # a count the hub kept beforehand holds nothing while the switch is off
    ops.desk.execute("UPDATE hub.task SET open_todos = 1 WHERE id = %s", task)
    body, answer = _register(ops, session, "task.complete", task_todo={})
    assert "todo" not in answer
    ops.finish(body["operation_id"])
    _end_turn(ops, session)
    assert _state(ops, task) == "closed"


# ------------------------------------------------------------------ the pull request of a done to-do and a repetition

OTHER_HEAD = "b" * 40


def _actions(ops: Ops, task: str) -> list[str]:
    return [str(action) for action, _actor, _detail in _audits(ops, task)]


def _pull_state(ops: Ops, repo: str, state: str) -> None:
    """The pull requests of `repo` in the state `state`, as the hub's reader keeps it."""
    ops.desk.execute(
        "UPDATE hub.core_pull SET state = %s, merged_at = CASE WHEN %s = 'merged' THEN updated_at END,"
        " closed_at = CASE WHEN %s <> 'open' THEN updated_at END WHERE repo_id = %s",
        state,
        state,
        state,
        repo,
    )


def _left(ops: Ops, task: str, session: str, repo: str) -> str:
    """A review's to-do of `task`, left by the pull request `NUMBER` of `repo`: its ID."""
    with ops.hub.app.state.hub.pool.connection() as connection:
        record = NewRecord(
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
            findings=(Finding("task_todo"),),
        )
        return str(store.insert_record(connection, record, todo_task=UUID(task)).opened[0])


def test_a_merged_pull_request_of_another_task_does_a_todo(ops: Ops) -> None:
    """`todos.done_pull`: the work a sister task merged is on the target branch, so its pull request does a to-do of
    this task at the head the hub keeps; an open or a closed one does none, and neither does another head. A repetition
    decides by the same rule."""
    task, session = ops.session()
    other, _other_session = ops.session()
    repo = _ours(ops, _repo(ops), other)
    todo, person = _added(ops, session)["id"], new_id()
    assert ops.scene.writer.browser.post(f"/v1/tasks/{task}/todos", json={"todo_id": person}).status_code == 200
    fields = {"todo_id": todo, "repo": REPO, "number": NUMBER, "head_sha": HEAD}
    for unmerged in ("open", "closed"):
        _pull_state(ops, repo, unmerged)
        body, refused = _register(ops, session, "task.todo_done", task_todo=fields)
        assert refused["todo"] == {"error": "not_found", "reason": "pull"}
        assert ops.register(body).json()["todo"] == {"error": "not_found", "reason": "pull"}
    _pull_state(ops, repo, "merged")
    assert ops.register(body).json()["todo"] == {"error": "params_invalid", "reason": "first_refused"}
    assert _done(ops, session, todo, head_sha=OTHER_HEAD) == {"error": "params_invalid", "reason": "head"}
    assert _done(ops, session, todo, number=NUMBER + 1) == {"error": "not_found", "reason": "pull"}
    assert _done(ops, session, new_id()) == {"error": "not_found"}
    done = _done(ops, session, todo)["todo"]
    assert (done["state"], done["done"]["repo"], done["done"]["number"]) == ("done", REPO, NUMBER)
    path = f"/v1/tasks/{task}/todos/{person}/done"
    route = ops.scene.writer.browser.post(path, json={"repo": REPO, "number": NUMBER, "head_sha": HEAD})
    assert (route.status_code, route.json()["open_todos"]) == (200, 0), route.text
    assert _open(ops, task) == 0


def test_a_merged_pull_request_of_another_task_does_a_reviews_todo_only_in_its_repository(ops: Ops) -> None:
    task, session = ops.session()
    repo = _repo(ops)
    _pull_state(ops, repo, "merged")  # no task is responsible for it
    todo, elsewhere = _left(ops, task, session, repo), new_id()
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, 'example-org/another-repo', %s)",
        elsewhere,
        ops.desk.org,
        ops.hub.clock(),
    )
    ops.desk.execute("UPDATE hub.task_todo_item SET repo_id = %s WHERE id = %s", elsewhere, todo)
    assert _done(ops, session, todo) == {"error": "not_found", "reason": "pull"}
    assert _open(ops, task) == 1
    ops.desk.execute("UPDATE hub.task_todo_item SET repo_id = %s WHERE id = %s", repo, todo)
    assert _done(ops, session, todo)["todo"]["state"] == "done"


def test_a_todo_of_another_task_answers_as_one_that_does_not_exist(ops: Ops) -> None:
    """`todos._same_repo`: whichever repository a to-do of another task came from, naming it answers exactly what a
    to-do that does not exist answers, to a session and to a person, so nobody learns of it or of its repository."""
    task, session = ops.session()
    other, other_session = ops.session()
    repo = _repo(ops)
    _pull_state(ops, repo, "merged")
    foreign, elsewhere = _left(ops, other, other_session, repo), new_id()
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, 'example-org/another-repo', %s)",
        elsewhere,
        ops.desk.org,
        ops.hub.clock(),
    )
    body = {"repo": REPO, "number": NUMBER, "head_sha": HEAD}
    for origin in (repo, elsewhere):
        ops.desk.execute("UPDATE hub.task_todo_item SET repo_id = %s WHERE id = %s", origin, foreign)
        for todo in (foreign, new_id()):
            assert _done(ops, session, todo) == {"error": "not_found"}
            assert _done(ops, session, todo, head_sha=OTHER_HEAD) == {"error": "params_invalid", "reason": "head"}
            answer = ops.scene.writer.browser.post(f"/v1/tasks/{task}/todos/{todo}/done", json=body)
            assert (answer.status_code, answer.json()) == (404, {"error": "not_found"}), answer.text
    assert _open(ops, other) == 1


def test_a_session_marks_no_todo_done_by_an_open_pull_request_of_another_task(ops: Ops) -> None:
    """`todos.done_pull`: the hub's facts decide, not the session's word - an open pull request the task is not
    responsible for (another task's, or one the hub does not know) is `not_found` with the reason `pull`, and nothing is
    written."""
    task, session = ops.session()
    other, _other_session = ops.session()
    _ours(ops, _repo(ops), other)
    todo = _added(ops, session)
    assert _done(ops, session, todo["id"]) == {"error": "not_found", "reason": "pull"}
    assert _done(ops, session, todo["id"], number=NUMBER + 1) == {"error": "not_found", "reason": "pull"}
    assert _open(ops, task) == 1
    assert [action for action, _actor, _detail in _audits(ops, task)] == ["task.todo_add"]


def test_a_session_names_the_head_the_hub_keeps_for_its_pull_request(ops: Ops) -> None:
    task, session = ops.session()
    _ours(ops, _repo(ops), task)
    todo = _added(ops, session)
    assert _done(ops, session, todo["id"], head_sha=OTHER_HEAD) == {"error": "params_invalid", "reason": "head"}
    assert _open(ops, task) == 1
    assert _done(ops, session, todo["id"])["todo"]["state"] == "done"


def test_a_person_marks_a_todo_done_only_by_a_pull_request_of_its_task_at_its_head(ops: Ops) -> None:
    task, _session = ops.session()
    repo = _repo(ops)
    writer = ops.scene.writer
    todo = writer.browser.post(f"/v1/tasks/{task}/todos", json={"todo_id": new_id()}).json()["todo"]
    path = f"/v1/tasks/{task}/todos/{todo['id']}/done"
    body = {"repo": REPO, "number": NUMBER, "head_sha": HEAD}
    unlinked = writer.browser.post(path, json=body)
    assert (unlinked.status_code, unlinked.json()) == (404, {"error": "not_found", "detail": {"reason": "pull"}})
    _ours(ops, repo, task)
    for changed, expected in (({"head_sha": OTHER_HEAD}, (409, "head")), ({"number": NUMBER + 1}, (404, "pull"))):
        refused = writer.browser.post(path, json={**body, **changed})
        assert (refused.status_code, refused.json()["detail"]["reason"]) == expected
    assert _open(ops, task) == 1
    done = writer.browser.post(path, json=body)
    assert done.status_code == 200, done.text
    assert [action for action, _actor, _detail in _audits(ops, task)] == ["task.todo_add", "task.todo_done"]


def test_a_repetition_of_a_done_todo_is_bound_to_the_todo_it_did(ops: Ops) -> None:
    """`operations.replayed`: the repetition answers the to-do the first registration did; a repetition that names
    another open to-do is `409 id_conflict`, and a refused first registration answers its refusal again."""
    task, session = ops.session()
    _ours(ops, _repo(ops), task)
    first, second = _added(ops, session), _added(ops, session)
    fields = {"todo_id": first["id"], "repo": REPO, "number": NUMBER, "head_sha": HEAD}
    body, _answer = _register(ops, session, "task.todo_done", task_todo=fields)
    again = ops.register(body).json()
    assert again["replayed"] is True
    assert (again["todo"]["todo"]["id"], again["todo"]["todo"]["state"]) == (first["id"], "done")
    body["task_todo"] = {**fields, "todo_id": second["id"]}
    other = ops.register(body)
    assert (other.status_code, other.json()["error"]) == (409, "id_conflict")
    wrong = {**fields, "todo_id": second["id"], "head_sha": OTHER_HEAD}
    refused_body, refused = _register(ops, session, "task.todo_done", task_todo=wrong)
    assert refused["todo"] == {"error": "params_invalid", "reason": "head"}
    assert ops.register(refused_body).json()["todo"] == {"error": "params_invalid", "reason": "head"}
    assert _open(ops, task) == 1
    assert _actions(ops, task) == ["task.todo_add", "task.todo_add", "task.todo_done"]


def test_an_unchanged_repetition_after_the_facts_changed_is_no_conflict(ops: Ops) -> None:
    """`operations.fingerprint`: the first registration keeps the digest of its field in its audit row. Its work was
    refused (`head`); the hub then reads the push (`core_pull.head_sha` moves to the named head) and the device sends
    the identical body again: `replayed: true` with `first_refused`, never `409` for an unchanged request, and nothing
    is written. Another field after that is `409 id_conflict`, and so is the same operation without its field."""
    task, session = ops.session()
    repo = _ours(ops, _repo(ops), task)
    todo = _added(ops, session)
    fields = {"todo_id": todo["id"], "repo": REPO, "number": NUMBER, "head_sha": OTHER_HEAD}
    body, first = _register(ops, session, "task.todo_done", task_todo=fields)
    assert first["todo"] == {"error": "params_invalid", "reason": "head"}
    (kept,) = ops.desk.rows(
        "SELECT detail->>'task_todo' FROM hub.audit WHERE target_kind = 'operation' AND target_id = %s"
        " AND action = 'operation.accepted'",
        body["operation_id"],
    )[0]
    assert kept == todo_ops.fingerprint("task.todo_done", todo_ops.TaskTodo(**fields))
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s", OTHER_HEAD, repo)
    again = ops.register(body)
    assert again.status_code == 200, again.text
    assert again.json()["replayed"] is True
    assert again.json()["todo"] == {"error": "params_invalid", "reason": "first_refused"}
    assert _open(ops, task) == 1
    assert _actions(ops, task) == ["task.todo_add"]
    without = {name: value for name, value in body.items() if name != "task_todo"}
    for changed in ({**body, "task_todo": {**fields, "head_sha": HEAD}}, without):
        other = ops.register(changed)
        assert (other.status_code, other.json()["error"]) == (409, "id_conflict"), changed


def _kept(ops: Ops, operation: str) -> tuple[Any, ...]:
    """What the operation's audit row `operation.accepted` kept of its to-do work: the digest and the outcome."""
    found = ops.desk.rows(
        "SELECT detail->>'task_todo', detail->'task_todo_refused' FROM hub.audit WHERE target_kind = 'operation'"
        " AND target_id = %s AND action = 'operation.accepted'",
        operation,
    )
    return tuple(found[0]) if found else (None, None)  # an acceptance that keeps neither leaves no row


def _registered_before(ops: Ops, monkeypatch: pytest.MonkeyPatch, session: str, fields: Json) -> tuple[Json, Json]:
    """A `task.todo_done` registered as a row written before `task_todo` and `task_todo_refused`: its audit row keeps
    neither, so its repetition falls back to the to-do's own facts (`operations._bound`)."""
    with monkeypatch.context() as patch:
        patch.setattr(todo_ops, "fingerprint", lambda _kind, _field: None)
        patch.setattr(todo_ops, "refused", lambda _answer: None)
        body, answer = _register(ops, session, "task.todo_done", task_todo=fields)
    assert _kept(ops, body["operation_id"]) == (None, None)
    return body, answer


def test_a_repetition_answers_what_its_own_operation_did(ops: Ops) -> None:
    """`operations.refused`: two operations of a session with the same field - the first marks the to-do done, the
    second is refused `todo_state`. Each audit row keeps its own outcome, and each repetition answers what its own
    operation did: the second never answers the first one's success."""
    task, session = ops.session()
    _ours(ops, _repo(ops), task)
    todo = _added(ops, session)
    fields = {"todo_id": todo["id"], "repo": REPO, "number": NUMBER, "head_sha": HEAD}
    done_body, done = _register(ops, session, "task.todo_done", task_todo=fields)
    assert done["todo"]["todo"]["state"] == "done"
    late_body, late = _register(ops, session, "task.todo_done", task_todo=fields)
    assert late["todo"] == {"error": "params_invalid", "reason": "todo_state"}
    digest = todo_ops.fingerprint("task.todo_done", todo_ops.TaskTodo(**fields))
    assert _kept(ops, done_body["operation_id"]) == (digest, False)
    assert _kept(ops, late_body["operation_id"]) == (digest, True)
    again = ops.register(late_body).json()
    assert (again["replayed"], again["todo"]) == (True, {"error": "params_invalid", "reason": "todo_state"})
    assert ops.register(done_body).json()["todo"]["todo"]["state"] == "done"
    assert _actions(ops, task) == ["task.todo_add", "task.todo_done"]


def test_a_done_operation_answers_its_todo_after_it_was_opened_again(ops: Ops) -> None:
    """`operations.replayed`: an operation whose work was done answers its to-do as it stands now, also when the to-do
    was opened again since - never `409` for an unchanged request, and nothing is written."""
    task, session = ops.session()
    _ours(ops, _repo(ops), task)
    todo = _added(ops, session)
    fields = {"todo_id": todo["id"], "repo": REPO, "number": NUMBER, "head_sha": HEAD}
    body, _answer = _register(ops, session, "task.todo_done", task_todo=fields)
    with ops.hub.pool.connection() as connection:
        store.reopen_todo(connection, UUID(ops.desk.org), UUID(task), UUID(todo["id"]), now=ops.hub.clock())
    again = ops.register(body)
    assert again.status_code == 200, again.text
    assert (again.json()["todo"]["todo"]["state"], again.json()["todo"]["open_todos"]) == ("open", 1)
    assert _actions(ops, task) == ["task.todo_add", "task.todo_done"]


def test_a_refused_add_never_answers_a_persons_todo_of_its_id(ops: Ops) -> None:
    """`operations._replayed_add`: a person's to-do already has the ID of a session's `task.todo_add` (the to-do's ID
    is the operation's); the work is refused `todo_exists` and its audit row keeps that, so the identical registration
    repeated answers that refusal again - never the person's to-do as the session's success."""
    task, session = ops.session()
    clash = new_id()
    person = ops.scene.writer.browser.post(f"/v1/tasks/{task}/todos", json={"todo_id": clash})
    assert person.status_code == 200, person.text
    body = ops.request(session, "task.todo_add", operation=clash)
    body["task_todo"] = {}
    first = ops.register(body)
    assert first.status_code == 200, first.text
    refusal = {"error": "params_invalid", "reason": "todo_exists"}
    assert (first.json()["state"], first.json()["todo"]) == ("accepted", refusal)
    assert _kept(ops, clash)[1] is True
    again = ops.register(body)
    assert again.status_code == 200, again.text
    assert (again.json()["replayed"], again.json()["todo"]) == (True, refusal)
    assert _open(ops, task) == 1
    assert _actions(ops, task) == ["task.todo_add"]


def test_a_refused_add_answers_the_limit_while_it_holds(ops: Ops) -> None:
    """`operations._replayed_add`: an add refused at the limit of open to-dos answers `open_todos_limit` again while
    the task is at the limit, and `first_refused` once it is not; nothing is written."""
    task, session = ops.session()
    ops.desk.execute("UPDATE hub.task SET open_todos = 200 WHERE id = %s", task)
    body, first = _register(ops, session, "task.todo_add", task_todo={})
    limit = {"error": "limit_exceeded", "reason": "open_todos_limit"}
    assert first["todo"] == limit
    assert ops.register(body).json()["todo"] == limit
    ops.desk.execute("UPDATE hub.task SET open_todos = 0 WHERE id = %s", task)
    assert ops.register(body).json()["todo"] == {"error": "params_invalid", "reason": "first_refused"}
    assert _actions(ops, task) == []


def test_a_repetition_of_a_refused_work_answers_the_facts_as_they_stand(ops: Ops) -> None:
    """`operations.replayed` of a work that was refused: a to-do that does not exist, or one of another task, is
    `not_found` again; a to-do another actor - a person - did since answers `todo_state`."""
    task, session = ops.session()
    repo = _ours(ops, _repo(ops), task)
    todo = _added(ops, session)
    _other_task, other_session = ops.session()
    foreign = _added(ops, other_session)
    for missing in (new_id(), foreign["id"]):
        named = {"todo_id": missing, "repo": REPO, "number": NUMBER, "head_sha": HEAD}
        body, first = _register(ops, session, "task.todo_done", task_todo=named)
        assert first["todo"] == {"error": "not_found"}
        assert ops.register(body).json()["todo"] == {"error": "not_found"}
    fields = {"todo_id": todo["id"], "repo": REPO, "number": NUMBER, "head_sha": OTHER_HEAD}
    body, first = _register(ops, session, "task.todo_done", task_todo=fields)
    assert first["todo"] == {"error": "params_invalid", "reason": "head"}
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s", OTHER_HEAD, repo)
    path = f"/v1/tasks/{task}/todos/{todo['id']}/done"
    person = ops.scene.writer.browser.post(path, json={"repo": REPO, "number": NUMBER, "head_sha": OTHER_HEAD})
    assert person.status_code == 200, person.text
    assert ops.register(body).json()["todo"] == {"error": "params_invalid", "reason": "todo_state"}
    assert _actions(ops, task) == ["task.todo_add", "task.todo_done"]


@pytest.mark.parametrize(
    ("changed", "refusal"),
    [
        ({"head_sha": OTHER_HEAD}, {"error": "params_invalid", "reason": "head"}),
        ({"number": NUMBER + 1}, {"error": "not_found", "reason": "pull"}),
    ],
)
def test_a_repetition_written_before_is_not_bound_to_another_completion_of_the_session(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, changed: Json, refusal: Json
) -> None:
    """`operations._bound` (a row written before `task_todo_refused`): the session's first registration named another
    head or number and was refused; the session then did the to-do at its pull request's head. The repetition is not
    bound to that completion: it answers the refusal of the facts again."""
    task, session = ops.session()
    _ours(ops, _repo(ops), task)
    todo = _added(ops, session)
    fields = {"todo_id": todo["id"], "repo": REPO, "number": NUMBER, "head_sha": HEAD, **changed}
    body, first = _registered_before(ops, monkeypatch, session, fields)
    assert first["todo"] == refusal
    _done(ops, session, todo["id"])
    assert ops.register(body).json()["todo"] == refusal
    assert _actions(ops, task) == ["task.todo_add", "task.todo_done"]


def test_a_repetition_written_before_answers_by_the_todos_facts(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """`operations.replayed` on rows written before `task_todo_refused`: a work the session did answers its to-do
    (`_bound`); a refused one whose facts hold now and whose to-do is open cannot tell its first outcome and stays
    `409 id_conflict`."""
    task, session = ops.session()
    repo = _ours(ops, _repo(ops), task)
    first, second = _added(ops, session), _added(ops, session)
    fields = {"todo_id": first["id"], "repo": REPO, "number": NUMBER, "head_sha": HEAD}
    did, _answer = _registered_before(ops, monkeypatch, session, fields)
    assert ops.register(did).json()["todo"]["todo"]["state"] == "done"
    wrong = {**fields, "todo_id": second["id"], "head_sha": OTHER_HEAD}
    refused_body, refused = _registered_before(ops, monkeypatch, session, wrong)
    assert refused["todo"] == {"error": "params_invalid", "reason": "head"}
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s", OTHER_HEAD, repo)
    again = ops.register(refused_body)
    assert (again.status_code, again.json()["error"]) == (409, "id_conflict")
    assert _open(ops, task) == 1


def test_a_repetition_whose_field_does_not_fit_is_a_protocol_error(ops: Ops) -> None:
    """`operations.replay_refusal`: a repetition with a clear field its type cannot have - an empty one for
    `task.todo_done` among them - is `400 params_invalid` naming `/task_todo`, never a server error, and reads
    nothing."""
    task, session = ops.session()
    _ours(ops, _repo(ops), task)
    todo = _added(ops, session)
    fields = {"todo_id": todo["id"], "repo": REPO, "number": NUMBER, "head_sha": HEAD}
    body, _answer = _register(ops, session, "task.todo_done", task_todo=fields)
    refusal = (400, {"error": "params_invalid", "detail": {"pointers": ["/task_todo"]}})
    for wrong in ({}, {"todo_id": todo["id"]}, {**fields, "after": 1}):
        body["task_todo"] = wrong
        refused = ops.register(body)
        assert (refused.status_code, refused.json()) == refusal, wrong
    added, _added_answer = _register(ops, session, "task.todo_add", task_todo={})
    added["task_todo"] = {"after": 1}
    refused = ops.register(added)
    assert (refused.status_code, refused.json()) == refusal
    assert _actions(ops, task) == ["task.todo_add", "task.todo_done", "task.todo_add"]


@pytest.mark.parametrize("op_type", ["task.todo_list", "task.todo_add"])
def test_a_repetition_reads_no_todo_while_the_switch_is_off(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, op_type: str
) -> None:
    """`register._replayed_todo` is gated like the types (H3): a registration accepted while `task_todos` was on and
    repeated after it went off answers without `todo` and reads no to-do."""
    _task, session = ops.session()
    body, first = _register(ops, session, op_type, task_todo={})
    assert (first["state"], "todo" in first) == ("accepted", True)

    def unread(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("a repetition read the to-do list while the switch was off")

    monkeypatch.setattr(todo_ops, "replayed", unread)
    state = ops.hub.app.state
    original = state.hub
    state.hub = replace(original, config=replace(original.config, features=feature_switches.without(TASK_TODOS)))
    try:
        again = ops.register(body)
    finally:
        state.hub = original
    assert again.status_code == 200, again.text
    assert again.json()["replayed"] is True
    assert "todo" not in again.json()


def test_a_persons_write_takes_the_audit_lock_before_the_tasks_row(ops: Ops) -> None:
    """The lock order of every writer of `hub.task` (02-data-model.md, `hub.core_pull`): the global audit lock, then
    the task's row. A registration holds the audit lock and then locks the task (`agent_hub.operations.register`); a
    person's write that meets it waits for the audit lock and holds nothing of the task meanwhile (`todos.lock_audit`),
    so the two never wait for each other in a circle. The race is deterministic: this test holds the audit lock as the
    registration does, sees the person's add wait for a lock (`until_waiting`), takes the task's row at once (`NOWAIT`,
    the registration's next step) and only then lets the add go on."""
    task, _session = ops.session()
    writer = ops.scene.writer
    answers: list[Any] = []
    path = f"/v1/tasks/{task}/todos"
    add = threading.Thread(target=lambda: answers.append(writer.browser.post(path, json={"todo_id": new_id()})))
    with ops.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        add.start()
        until_waiting(ops.hub.pool, what="the person's add")
        held = holder.execute(f"SELECT id FROM hub.task WHERE id = %s {taskstate.ROW_LOCK} NOWAIT", (task,)).fetchone()
        assert held is not None
    add.join(LIMIT)
    assert not add.is_alive()
    (answer,) = answers
    assert answer.status_code == 200, answer.text
    assert _open(ops, task) == 1


def test_a_reopen_takes_the_audit_lock_then_the_tasks_row_then_the_todos(ops: Ops) -> None:
    """The lock order of a person's reopen (#2411), as of every person's write: the audit lock first, so it waits for
    a registration that holds it without holding the task's row or the to-do's meanwhile (both are taken at once with
    `NOWAIT` while it waits); then the store's `reopen_todo` takes the task's row before it writes the to-do."""
    task, _session = ops.session()
    writer = ops.scene.writer
    todo = writer.browser.post(f"/v1/tasks/{task}/todos", json={"todo_id": new_id()}).json()["todo"]
    assert writer.browser.post(f"/v1/tasks/{task}/todos/{todo['id']}/drop", json={}).status_code == 200
    answers: list[Any] = []
    reopen = threading.Thread(target=lambda: answers.append(_reopen(ops, task, todo["id"])))
    with ops.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        reopen.start()
        until_waiting(ops.hub.pool, what="the person's reopen")
        held = holder.execute(f"SELECT id FROM hub.task WHERE id = %s {taskstate.ROW_LOCK} NOWAIT", (task,)).fetchone()
        assert held is not None
        row = holder.execute(
            "SELECT id FROM hub.task_todo_item WHERE id = %s FOR UPDATE NOWAIT", (todo["id"],)
        ).fetchone()
        assert row is not None
    reopen.join(LIMIT)
    assert not reopen.is_alive()
    (answer,) = answers
    assert answer.status_code == 200, answer.text
    assert _open(ops, task) == 1
