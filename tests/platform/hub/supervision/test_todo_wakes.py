"""U-HUB-supervision (ADR-4681 section 3): the job `supervision.todos` wakes a task whose pull requests all ended while
to-dos of it are open, once per state, with a prompt that names them (`agent_hub.supervision.todos`).

Red on the old state: an open to-do kept the task open (`completion.TODOS_OPEN`) and nothing brought its session back."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub import features
from agent_hub.contexts import jobs as context_jobs
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.supervision import jobs, rules, store, texts, todos
from agent_hub.tasks import delivered
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_task_todos import NUMBER, _added, _done, _ours, _repo
from tests.platform.hub.supervision.test_supervision import _notices, _post, _prompt, _record, _rows
from tests.platform.hub.supervision.test_supervision import _sweep as _pull_sweep
from tests.platform.hub.tasks.support import audit_rows

GRACE = rules.GRACE.total_seconds()


@pytest.fixture(autouse=True)
def first_pass() -> Iterator[None]:
    _restart()
    yield
    _restart()


def _restart() -> None:
    """A hub that just started knows no position of an earlier pass."""
    jobs._after_todos[0] = store.FIRST
    context_jobs._after[0] = delivered.FIRST


def _sweep(ops: Ops, switches: features.Switches | None = None) -> int:
    config = SimpleNamespace(features=switches or ops.hub.app.state.hub.config.features)
    return jobs.todos_sweep(SimpleNamespace(pool=ops.hub.pool, clock=ops.hub.clock, config=config))


def _wait(ops: Ops, seconds: float = GRACE) -> None:
    ops.hub.clock.advance(seconds)


def _says(ops: Ops, session: str) -> None:
    [(_seq, status, error)] = ops.outbox.statuses(ops.outbox.output(ops.outbox.position() + 1, session))
    assert status == "ok", error


def _todo(ops: Ops, session: str) -> str:
    todo = str(_added(ops, session)["id"])
    ops.finish(todo)
    return todo


def _settled(ops: Ops, count: int = 1, *, state: str = "merged", repo: str | None = None) -> tuple[str, str, list[str]]:
    """A task whose session answered a person, whose pull request is `state` and that has `count` open to-dos."""
    task, session = ops.session()
    ops.desk.transition(session, "idle")
    _wait(ops, 5)
    _prompt(ops, task)
    ops.desk.transition(session, "working")
    _ours(ops, repo or _repo(ops), task)
    ops.desk.execute("UPDATE hub.core_pull SET state = %s WHERE number = %s", state, NUMBER)
    found = [_todo(ops, session) for _ in range(count)]
    _says(ops, session)
    _wait(ops, 5)
    ops.desk.transition(session, "idle")
    return task, session, found


def _woken_turn(ops: Ops, session: str, *done: str) -> None:
    """The device hands the listed wake; the session works, marks `done` as done and stops."""
    [notice] = [item for item in _notices(ops) if item["session_id"] == session]
    assert _post(ops, notice["id"], session).json() == {"state": "delivered"}
    _wait(ops, 1)
    ops.desk.transition(session, "working", "platform_prompt")
    for todo in done:
        _done(ops, session, todo)
        _finish_all(ops, session)
    _says(ops, session)
    _wait(ops, 30)
    ops.desk.transition(session, "idle")
    _wait(ops)


def _finish_all(ops: Ops, session: str) -> None:
    rows = ops.desk.rows("SELECT id::text FROM hub.operation WHERE session_id = %s AND state = 'accepted'", session)
    for (operation,) in rows:
        ops.finish(operation)


def _events(ops: Ops, task: str) -> list[tuple[Any, ...]]:
    return [(event, reason) for event, reason, _session, _heads in _rows(ops, task)]


def test_a_task_with_open_todos_is_woken_once_with_a_prompt_that_names_them(
    ops: Ops, published: MemoryPublisher
) -> None:
    task, session, found = _settled(ops, 2)
    assert _sweep(ops) == 0  # within the grace after the turn end
    _wait(ops)
    assert _sweep(ops) == 1
    assert _rows(ops, task) == [("woken", None, session, 2)]
    assert [str(item.audience.id) for item in published.items() if item.frame == NOTICE_HINT] == [str(ops.device.id)]
    [notice] = _notices(ops)
    assert (notice["session_id"], notice["line"]) == (session, texts.TODOS_LINE)
    assert [f"- To-do {position} ({todo})" in notice["text"] for position, todo in enumerate(found, 1)] == [True, True]
    assert "follow-up pull request" in notice["text"]
    [audit] = audit_rows(ops.desk, "task.supervision")  # checked against its detail contract
    assert (audit[0], audit[2]) == ("hub", task)
    assert audit[3] == {"event": "woken", "reason": None, "pulls": 0, "todos": 2}
    # a second pass, and one of a hub that restarted, wake nobody again; neither does the job of the pull requests
    assert _sweep(ops) == 0
    _restart()
    assert (_sweep(ops), _pull_sweep(ops)) == (0, 0)
    assert len(_rows(ops, task)) == 1


def test_a_wake_that_changed_nothing_is_shown_to_people_once(ops: Ops) -> None:
    task, session, _found = _settled(ops)
    _wait(ops)
    assert _sweep(ops) == 1
    _woken_turn(ops, session)
    assert _sweep(ops) == 0
    assert _events(ops, task) == [("woken", None), ("delivered", None), ("escalated", "no_progress")]
    assert _record(ops, task) == ("blocked", "pulls_unfinished")
    assert (_sweep(ops), _pull_sweep(ops)) == (0, 0)
    assert len(_rows(ops, task)) == 3


def test_a_wake_nobody_delivered_is_shown_to_people_after_its_bound(ops: Ops) -> None:
    task, _session, _found = _settled(ops)
    _wait(ops)
    assert _sweep(ops) == 1
    _wait(ops, rules.DELIVERY_BOUND.total_seconds() - 1)
    assert (_sweep(ops), len(_rows(ops, task))) == (0, 1)
    _wait(ops, 1)
    assert _sweep(ops) == 0
    assert _events(ops, task)[-1] == ("escalated", "undelivered")


def test_each_new_state_is_woken_once_up_to_the_limit(ops: Ops) -> None:
    """One to-do done is a new state and a second wake; the third state under the same input goes to people, and a
    person's next input counts anew."""
    task, session, (first, second, _third) = _settled(ops, 3)
    _wait(ops)
    assert _sweep(ops) == 1
    _woken_turn(ops, session, first)
    assert _sweep(ops) == 1
    _woken_turn(ops, session, second)
    assert _sweep(ops) == 0
    assert [event for event in _events(ops, task) if event[0] != "delivered"] == [
        ("woken", None),
        ("woken", None),
        ("escalated", "limit"),
    ]
    _prompt(ops, task)
    ops.desk.transition(session, "working")
    _says(ops, session)
    _wait(ops, 5)
    ops.desk.transition(session, "idle")
    _wait(ops)
    assert _sweep(ops) == 1


def test_a_stale_todo_is_settled_by_the_merged_pull_request_and_the_task_closes(ops: Ops) -> None:
    """A to-do that is no longer valid holds no task for ever: the woken session names the merged pull request that
    settled it, the wake ends, and the hub closes the task."""
    task, session, found = _settled(ops)
    _wait(ops)
    assert _sweep(ops) == 1
    _woken_turn(ops, session, *found)
    assert _notices(ops) == []
    assert _sweep(ops) == 0
    assert _events(ops, task) == [("woken", None), ("delivered", None), ("resolved", None)]
    with ops.hub.pool.connection() as connection:
        assert todos.candidates(connection, 10) == []
    _wait(ops, delivered.QUIET.total_seconds())
    assert context_jobs.pulls_done(ops.hub.app.state.hub) == 1
    [(state, by)] = ops.desk.rows("SELECT state, completed_by FROM hub.task WHERE id = %s", task)
    assert (state, by) == ("closed", "system")


def test_an_escalation_is_cleared_once_the_todos_are_done(ops: Ops) -> None:
    task, session, (todo,) = _settled(ops)
    _wait(ops)
    assert _sweep(ops) == 1
    _woken_turn(ops, session)
    assert _sweep(ops) == 0
    _done(ops, session, todo)
    _finish_all(ops, session)
    assert _sweep(ops) == 0
    assert _events(ops, task)[-1] == ("cleared", None)
    assert _record(ops, task) == ("done", "idle")
    audited = [row[3] for row in audit_rows(ops.desk, "task.supervision")]
    assert audited[-1] == {"event": "cleared", "reason": None, "pulls": 0, "todos": 1}


def _open_pull(ops: Ops, _task: str, _session: str) -> None:
    ops.desk.execute("UPDATE hub.core_pull SET state = 'open' WHERE number = %s", NUMBER)


def _monitor(ops: Ops, task: str, _session: str) -> None:
    assert ops.scene.writer.browser.put(f"/v1/tasks/{task}/modes/monitor", json={}).status_code == 200


def _running(ops: Ops, _task: str, session: str) -> None:
    ops.desk.transition(session, "working")
    ops.decide(session, "github.get_checks")
    ops.desk.transition(session, "idle")


def _person_wrote(ops: Ops, task: str, _session: str) -> None:
    _prompt(ops, task)


def _works(ops: Ops, _task: str, session: str) -> None:
    ops.desk.transition(session, "working")


KEPT = {
    "own_open_pull": _open_pull,
    "monitor": _monitor,
    "operation_runs": _running,
    "prompt_waits": _person_wrote,
    "works": _works,
}


@pytest.mark.parametrize("case", sorted(KEPT))
def test_no_wake_while_the_task_goes_on_by_itself(ops: Ops, case: str) -> None:
    task, session, _found = _settled(ops)
    KEPT[case](ops, task, session)
    _wait(ops)
    assert _sweep(ops) == 0
    assert _rows(ops, task) == []


def test_the_wake_needs_the_switch_of_the_todos_alone(ops: Ops) -> None:
    task, _session, _found = _settled(ops)
    _wait(ops)
    every = ops.hub.app.state.hub.config.features
    assert _sweep(ops, features.Switches(every.environment, every.on - {features.TASK_TODOS})) == 0
    assert _rows(ops, task) == []
    assert _sweep(ops, features.Switches(every.environment, every.on - {features.PULL_SUPERVISION})) == 1


def test_a_pass_wakes_its_share_and_the_next_one_the_rest(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jobs, "WAKES_PER_PASS", 1)
    repo = _repo(ops)
    tasks = [_settled(ops, repo=repo)[0] for _ in range(2)]
    _wait(ops)
    assert (_sweep(ops), sum(len(_rows(ops, task)) for task in tasks)) == (1, 1)
    assert (_sweep(ops), sum(len(_rows(ops, task)) for task in tasks)) == (1, 2)
    assert _sweep(ops) == 0


def test_a_failing_task_does_not_stop_the_pass(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    repo = _repo(ops)
    failing, other = sorted(_settled(ops, repo=repo)[0] for _ in range(2))
    _wait(ops)
    step = todos.step

    def broken(connection: Any, task_id: UUID, *args: Any, **options: Any) -> Any:
        if str(task_id) == failing:
            raise RuntimeError("a defect of one task")
        return step(connection, task_id, *args, **options)

    monkeypatch.setattr(todos, "step", broken)
    assert _sweep(ops) == 1
    assert (_rows(ops, failing), len(_rows(ops, other))) == ([], 1)
    assert f"supervision.todos task={failing} failed" in caplog.messages
