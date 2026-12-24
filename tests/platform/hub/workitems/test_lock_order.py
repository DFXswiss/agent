"""U-HUB-workitems (ADR-906 section 2, "Concurrent writes"; work package WM-03): every writer takes the locks in the
one order of `agent_hub.workitems.store.LOCK_ORDER` - the tree lock, the keys lock, then the base's order and the audit
lock last - so no two writers of this release wait for each other in a circle; a write that names no field of the
hierarchy takes neither lock; and a person's write of a task's to-do list takes the task's row before the audit lock.

Each race is deterministic: a third connection holds a lock (a task's row, the keys lock or the tree lock) in an open
transaction; the writers are started in threads one after the other, and each is seen waiting for a lock before the
next starts and before the third connection commits. Without the order (the keys lock taken by the insert's trigger
after `append_events` holds the audit lock) these races end in a deadlock."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import httpx
import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.scheduler import occupancy
from agent_hub.sessions.taskstate import ROW_LOCK
from agent_hub.tasks import fields as task_fields_route
from agent_hub.tasks import service
from agent_hub.workitems import store
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workitems.support import capture, fields, keys, refusal, start, stored, task_of, topic

WAIT = 10.0


def _waiting(desk: Desk) -> int:
    """The connections of the test's database that wait for a lock (advisory, row or transaction)."""
    with desk.hub.pool.connection() as connection:
        found = connection.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
        ).fetchone()
    return int(found[0]) if found else 0


def _until_waiting(desk: Desk, count: int) -> None:
    """Until `count` writers wait for a lock; the holder commits right after, so no writer waits longer than it takes
    the next one to reach its lock (a fixed sleep after it made the waits hub statements over the budget,
    `tests/platform/hub/statement_budget.py`)."""
    deadline = time.monotonic() + WAIT
    while _waiting(desk) < count:
        assert time.monotonic() < deadline, f"fewer than {count} writers waited for a lock"
        time.sleep(0.002)


class _Run:
    """A writer in a thread; `result` is its answer (or the exception it raised)."""

    def __init__(self, work: Callable[[], Any]) -> None:
        self.result: Any = None
        self.thread = threading.Thread(target=self._run, args=(work,))
        self.thread.start()

    def _run(self, work: Callable[[], Any]) -> None:
        try:
            self.result = work()
        except BaseException as error:
            self.result = error

    def done(self) -> Any:
        self.thread.join(WAIT * 3)
        assert not self.thread.is_alive()
        return self.result


@contextmanager
def _held(desk: Desk, sql: str, *params: object) -> Iterator[None]:
    """A third connection that holds what `sql` locks until the block ends (then it commits)."""
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(sql, params)
        yield


def _create(desk: Desk, topic_id: str | None) -> Callable[[], httpx.Response]:
    """`POST /v1/tasks` of a captured task with a topic: the task's ID is the answer's."""

    def run() -> httpx.Response:
        task, by = new_id(), desk.scene.writer
        events = [desk.scene.wg_event(by, "task.meta", task=task, scope_id=desk.wg, wg=desk.wg)]
        body: dict[str, Any] = {"task_id": task, "wg_id": desk.wg, "events": events}
        if topic_id is not None:
            body["topic_id"] = topic_id
        return by.browser.post("/v1/tasks", json=body)

    return run


def _move_against_create(desk: Desk) -> tuple[str, str, httpx.Response, httpx.Response]:
    """The reviewer's race: a third connection holds task X's row; thread A moves X to topic t1 (it takes the tree and
    the keys lock and waits for X's row); thread B creates a task with topic t2 in the same organization (it waits for
    the keys lock - before its audit lock); then the third connection commits. `(t1, t2, A's answer, B's answer)`."""
    task, first, second = capture(desk), topic(desk), topic(desk)
    with _held(desk, "SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE", task):
        move = _Run(lambda: fields(desk, task, {"topic_id": first}))
        _until_waiting(desk, 1)
        create = _Run(_create(desk, second))
        _until_waiting(desk, 2)
    moved, created = move.done(), create.done()
    assert isinstance(moved, httpx.Response)
    assert isinstance(created, httpx.Response)
    assert moved.status_code == 200, moved.text
    assert created.status_code == 200, created.text
    assert stored(desk, task)[4] == first
    return first, second, moved, created


def test_a_move_and_a_create_with_a_topic_never_deadlock(desk: Desk) -> None:
    _first, second, _moved, created = _move_against_create(desk)
    assert created.json()["task"]["topic_id"] == second


@switched_off
def test_switched_off_a_move_and_a_create_with_a_topic_never_deadlock(desk: Desk) -> None:
    _first, second, _moved, created = _move_against_create(desk)
    assert created.json()["task"]["topic_id"] == second


def test_a_start_of_keys_and_a_create_with_a_topic_never_deadlock(desk: Desk) -> None:
    """The start waits for the keys lock first, the create second (before its audit lock); the start then numbers
    the topic and commits, and the create's task gets the next number from the trigger."""
    subject = topic(desk)
    with _held(desk, "SELECT pg_advisory_xact_lock(%s, hashtext(%s))", store.KEY_LOCK, desk.org):
        started = _Run(lambda: start(desk, subject))
        _until_waiting(desk, 1)
        create = _Run(_create(desk, subject))
        _until_waiting(desk, 2)
    answer, created = started.done(), create.done()
    assert isinstance(answer, httpx.Response), answer
    assert answer.status_code == 200, answer.text
    assert isinstance(created, httpx.Response), created
    assert created.status_code == 200, created.text
    assert keys(desk, created.json()["task"]["task_id"]) == [(subject, 1, True)]


def test_a_write_of_other_fields_waits_for_no_tree(desk: Desk) -> None:
    """Status, urgency and assignee take neither lock: they return while another writer holds the tree lock; a request
    that names a field of the hierarchy waits for it."""
    task, subject = capture(desk), topic(desk)
    with _held(desk, "SELECT pg_advisory_xact_lock(%s, hashtext(%s))", store.TREE_LOCK, desk.wg):
        plain = _Run(
            lambda: [
                fields(desk, task, {"urgency": "high"}),
                fields(desk, task, {"assignee_id": desk.scene.writer.id}),
                fields(desk, task, {"status": "inProgress"}),
            ]
        )
        answers = plain.done()
        assert [answer.status_code for answer in answers] == [200, 200, 200], [a.text for a in answers]
        moved = _Run(lambda: fields(desk, task, {"topic_id": subject}))
        _until_waiting(desk, 1)
    answer = moved.done()
    assert answer.status_code == 200, answer.text


def test_a_caller_without_the_right_takes_no_lock_of_the_workgroup(desk: Desk) -> None:
    """The right is checked before the locks: a reader who may not write the task, and a caller who names a task that
    does not exist, are answered at once while another connection holds the tree and the keys lock."""
    task, subject = capture(desk), topic(desk)
    with (
        _held(desk, "SELECT pg_advisory_xact_lock(%s, hashtext(%s))", store.TREE_LOCK, desk.wg),
        _held(desk, "SELECT pg_advisory_xact_lock(%s, hashtext(%s))", store.KEY_LOCK, desk.org),
    ):
        refused = _Run(
            lambda: [
                fields(desk, task, {"topic_id": subject}, actor=desk.scene.reader),
                fields(desk, new_id(), {"topic_id": subject}),
            ]
        ).done()
        assert [refusal(answer)[:2] for answer in refused] == [(403, "forbidden"), (404, "not_found")]
        assert _waiting(desk) == 0


@switched_off
def test_switched_off_only_a_topic_takes_the_locks(desk: Desk) -> None:
    task, subject = capture(desk), topic(desk)
    with _held(desk, "SELECT pg_advisory_xact_lock(%s, hashtext(%s))", store.TREE_LOCK, desk.wg):
        plain = _Run(lambda: fields(desk, task, {"urgency": "high"}))
        assert plain.done().status_code == 200
        moved = _Run(lambda: fields(desk, task, {"topic_id": subject}))
        _until_waiting(desk, 1)
    assert moved.done().status_code == 200


def test_only_a_request_that_can_change_a_topic_takes_the_keys_lock(desk: Desk) -> None:
    """A colour or a type takes the tree lock only; it returns while another writer holds the keys lock."""
    epic, task = task_of(desk, "epic"), capture(desk)
    with _held(desk, "SELECT pg_advisory_xact_lock(%s, hashtext(%s))", store.KEY_LOCK, desk.org):
        answers = _Run(lambda: [fields(desk, epic, {"color": "red"}), fields(desk, task, {"issue_type": "bug"})])
        assert [answer.status_code for answer in answers.done()] == [200, 200]


# ------------------------------------------------------------------------------------------------ the order itself


def _recorded(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The order in which the paths take the steps of `LOCK_ORDER`: the tree and keys lock (`store`), the task's row
    (`task_for_write`, in the fields route `lock_task`), `append_events` (the base's order, the audit lock at its end)
    and every audit row."""
    order: list[str] = []

    def spy(name: str, module: Any, attribute: str) -> None:
        original = getattr(module, attribute)

        def recorded(*args: Any, **kwargs: Any) -> Any:
            order.append(name)
            return original(*args, **kwargs)

        monkeypatch.setattr(module, attribute, recorded)

    spy("tree", store, "lock_tree")
    spy("keys", store, "lock_keys")
    spy("row", service, "task_for_write")
    spy("row", task_fields_route, "lock_task")  # the fields route locks the row after its one check of the right
    spy("events", service, "append_events")
    spy("audit", service, "audit")
    spy("audit", task_fields_route, "audit")
    spy("audit", task_fields_route, "hold")  # the task's own row, appended with the request's next append
    spy("audit", store, "_audit")
    spy("placement", occupancy, "lock")  # the audit lock a placement takes to count the occupancy (ADR-1452)
    return order


def _first(order: list[str], name: str) -> int:
    return order.index(name) if name in order else len(order)


def test_every_path_takes_the_locks_in_the_one_order(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    subject, task = topic(desk), capture(desk)
    order = _recorded(monkeypatch)
    assert _create(desk, subject)().status_code == 200
    assert order.index("keys") < order.index("events") < order.index("audit")
    assert "tree" not in order
    order.clear()
    assert fields(desk, task, {"topic_id": subject}).status_code == 200
    assert order.index("tree") < order.index("keys") < order.index("row") < order.index("audit")
    order.clear()
    assert fields(desk, task, {"urgency": "high"}).status_code == 200
    assert "tree" not in order
    assert "keys" not in order
    assert order.index("row") < order.index("audit")
    order.clear()
    assert start(desk, topic(desk)).status_code == 200
    assert order.index("keys") < _first(order, "audit")
    assert "tree" not in order
    order.clear()
    assert _create(desk, None)().status_code == 200
    assert "tree" not in order
    assert "keys" not in order


def test_a_planning_write_and_a_sprint_act_take_the_lock_of_the_sprints_in_its_place(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Place 2c (`SPRINT_LOCK`, ADR-906 section 4, WM-07): a fields request that names `sprint_id` or `parent_id` takes
    the organization's lock of its sprints after the tree lock and before the task's row; an act on a sprint takes it
    before its audit rows; a write of another field takes it not."""
    from agent_hub.workplan import store as sprints  # noqa: PLC0415 - the sprints' area, only for this case
    from tests.platform.hub.sprints.support import act, in_topic, scrum, sprint_of  # noqa: PLC0415 - as above

    board, subject = scrum(desk)
    sprint = sprint_of(desk, board)
    (task,) = in_topic(desk, subject, 1)
    order = _recorded(monkeypatch)
    for module in (store, sprints):
        original = module.lock_sprints

        def recorded(*args: Any, _original: Any = original, **kwargs: Any) -> Any:
            order.append("sprint")
            return _original(*args, **kwargs)

        monkeypatch.setattr(module, "lock_sprints", recorded)
    spy_audit = sprints._audit

    def audited(*args: Any, **kwargs: Any) -> Any:
        order.append("audit")
        return spy_audit(*args, **kwargs)

    monkeypatch.setattr(sprints, "_audit", audited)
    assert fields(desk, task, {"sprint_id": sprint}).status_code == 200
    assert order.index("sprint") < order.index("row") < order.index("audit")
    assert "tree" not in order or order.index("tree") < order.index("sprint")
    order.clear()
    assert fields(desk, task, {"urgency": "high"}).status_code == 200
    assert "sprint" not in order
    order.clear()
    assert act(desk, sprint, "archive").status_code == 200
    assert order.index("sprint") < order.index("audit")


def test_a_planning_write_and_a_completion_never_deadlock(desk: Desk) -> None:
    """A third connection holds the row of a task in the active sprint; thread A plans another task into the sprint (it
    takes the lock of the sprints, then waits for nothing but commits), thread B completes the sprint (it takes the lock
    of the sprints and waits for the held row); A waits for B's lock, not the other way round. Without place 2c a
    completion that held task rows while a planning request held the sprint's count would wait in a circle."""
    from tests.platform.hub.sprints.support import act, active, in_topic, planned, scrum  # noqa: PLC0415 - this case

    board, subject = scrum(desk)
    sprint = active(desk, board)
    held, later = in_topic(desk, subject, 2)
    planned(desk, held, sprint)
    with _held(desk, "SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE", held):
        complete = _Run(lambda: act(desk, sprint, "complete"))
        _until_waiting(desk, 1)
        plan = _Run(lambda: fields(desk, later, {"sprint_id": sprint}))
        _until_waiting(desk, 2)
    completed, planned_answer = complete.done(), plan.done()
    assert isinstance(completed, httpx.Response), completed
    assert completed.status_code == 200, completed.text
    # the planning request read the sprint after the completion committed: it takes tasks no more
    assert isinstance(planned_answer, httpx.Response), planned_answer
    assert refusal(planned_answer) == (400, "request_invalid", {"pointers": ["/sprint_id"]})


def test_a_deadlock_of_a_start_or_a_create_beside_the_previous_code_is_a_conflict(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Possible only beside the previous hub code during a rollout: the start and the create with a topic answer `409
    conflict` like the fields route, never a failure."""
    subject = topic(desk)

    def broken(*_args: Any) -> Any:
        raise psycopg.errors.DeadlockDetected("deadlock")

    monkeypatch.setattr(store, "lock_keys", broken)
    conflict = (409, "conflict", {"reason": "hierarchy"})
    assert refusal(start(desk, subject)) == conflict
    assert refusal(_create(desk, subject)()) == conflict


TODO_REPO, TODO_NUMBER, TODO_HEAD = "example-org/example-repo", 7, "a" * 40
"""The pull request a person's to-do is done by (`_todo_write`)."""


def _pull_of(desk: Desk, task: str) -> None:
    """A listed and coordinated core repository `TODO_REPO` with the open pull request `TODO_NUMBER` at `TODO_HEAD`
    whose responsible task is `task` (its link of `hub.core_pull_task`), so a to-do of the task is done by it."""
    repo, now = new_id(), desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, %s, %s)",
        repo,
        desk.org,
        TODO_REPO,
        now,
    )
    desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, %s,"
        " 'Invented change', 'dev-one', false, 'open', 'develop', 'feature/x', %s, %s, %s, 'waiting', true, false,"
        " false, %s, 'reconcile')",
        new_id(),
        desk.org,
        repo,
        TODO_NUMBER,
        TODO_HEAD,
        now,
        now,
        now,
    )
    desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
        " VALUES (%s, %s, %s, %s, %s, %s, 'pushed', 'operation', %s)",
        new_id(),
        desk.org,
        repo,
        TODO_NUMBER,
        task,
        new_id(),
        now,
    )


def _todo_write(desk: Desk, task: str, kind: str) -> Callable[[], httpx.Response]:
    """A person's write `kind` (`add`, `done`, `drop`) of the task's to-do list; for `done` and `drop` an open to-do
    of the task is added first, for `done` the pull request of the task that does it (`_pull_of`)."""
    browser = desk.scene.writer.browser
    path = f"/v1/tasks/{task}/todos"
    if kind == "add":
        return lambda: browser.post(path, json={"todo_id": new_id()})
    added = browser.post(path, json={"todo_id": new_id()})
    assert added.status_code == 200, added.text
    todo = added.json()["todo"]["id"]
    if kind == "drop":
        return lambda: browser.post(f"{path}/{todo}/drop", json={})
    _pull_of(desk, task)
    body = {"repo": TODO_REPO, "number": TODO_NUMBER, "head_sha": TODO_HEAD}
    return lambda: browser.post(f"{path}/{todo}/done", json=body)


@pytest.mark.parametrize("kind", ["add", "done", "drop"])
def test_a_persons_todo_write_takes_the_tasks_row_before_the_audit_lock(desk: Desk, kind: str) -> None:
    """A person's add, done and drop (`agent_hub.records.todos`, `LOCK_ORDER`): the task's row (3) in the store's
    write, the audit lock last (4) with the write's one audit row. The race is deterministic: a third connection holds
    the audit lock, the write is seen waiting for a lock, and the third connection then finds the task's row held by
    the waiting write (`NOWAIT` refused) - the write took the row and waits for the audit lock with nothing left to
    lock - and commits; the write goes on and appends its row."""
    task = capture(desk)
    write = _todo_write(desk, task, kind)
    with desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        run = _Run(write)
        _until_waiting(desk, 1)
        with pytest.raises(psycopg.errors.LockNotAvailable), holder.transaction():
            holder.execute(f"SELECT id FROM hub.task WHERE id = %s {ROW_LOCK} NOWAIT", (task,))
    answer = run.done()
    assert isinstance(answer, httpx.Response), answer
    assert answer.status_code == 200, answer.text
    rows = desk.rows("SELECT seq FROM hub.audit WHERE task_id = %s AND action = %s", task, f"task.todo_{kind}")
    assert len(rows) == 1


def test_a_new_task_counts_the_occupancy_after_the_rows_of_its_events(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1452: the placement of a new task's main session takes the audit lock to count the occupancy only after
    `append_events` locked its rows (step 3 before step 4 of `LOCK_ORDER`), never before them."""
    desk.online(desk.scene.device)
    order = _recorded(monkeypatch)
    desk.started()
    assert order.index("events") < order.index("placement")


def test_a_rule_s_run_and_an_offer_s_answer_take_the_locks_in_the_one_order(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The two paths of the automation rules `LOCK_ORDER` names (ADR-906 section 8): a run of the job takes the row of
    `hub.automation_cursor` first, then the task's row and the audit lock last - through the fields route's write for
    a field, through its own row lock for an offer; the answer to an offer takes the task's row, then the audit lock,
    and never the cursor."""
    from agent_hub.automation import engine  # noqa: PLC0415
    from agent_hub.automation import store as automation  # noqa: PLC0415
    from tests.platform.hub.automation.support import rule, run, spec  # noqa: PLC0415

    rule(desk, spec("task_created", {"kind": "field", "field": "urgency", "value": "high"}, {"kind": "offer"}))
    task = capture(desk)
    order = _recorded(monkeypatch)

    def spy(name: str, module: Any, attribute: str) -> None:
        original = getattr(module, attribute)

        def recorded(*args: Any, **kwargs: Any) -> Any:
            order.append(name)
            return original(*args, **kwargs)

        monkeypatch.setattr(module, attribute, recorded)

    spy("cursor", engine, "_cursor")
    spy("row", engine, "lock_task")
    spy("audit", engine, "audit")
    spy("row", automation, "lock_task")
    spy("audit", automation, "audit")
    order.clear()
    run(desk)
    assert order.index("cursor") < order.index("row") < order.index("audit")
    assert "tree" not in order
    assert "keys" not in order
    ((offer,),) = desk.rows("SELECT id::text FROM hub.automation_offer WHERE task_id = %s", task)
    order.clear()
    answer = desk.scene.writer.browser.post(f"/v1/tasks/{task}/offers/{offer}/answer", json={"answer": "dismissed"})
    assert answer.status_code == 200, answer.text
    assert order.index("row") < order.index("audit")
    assert "cursor" not in order
