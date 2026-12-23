"""U-HUB-workitems (ADR-906 section 2; owner decision: "A retry command of its own for a failed follow job"):
`POST /v1/tasks/{task}/follow/retry` takes a failed follow of a task's sub-tasks up again for the job
`workitems.follow` (`agent_hub.workitems.follow.retry`).

- **The retry.** A follow failed `attempts_exhausted` runs again under a new generation and the person who retried;
  the job moves the rest and ends it `done`. One with nothing left to move ends `done` at once; one failed
  `keys_exhausted` fails again while the topic has no numbers.
- **Refusals.** A running or done follow is `409 conflict`, `follow_not_failed`; no follow, an unknown task and a task
  the caller does not read answer alike (`404`, invariant 2); a reader without the right and an archived workgroup are
  `403`; with the switch off the route is unknown.
- **Concurrency.** Two retries at once take the follow up once; a late failure or end of the failed generation leaves
  the retried follow alone; a move of the parent beside a retry wins whichever takes the trees' lock first, and nothing
  deadlocks.
- **Nothing deleted.** The failed follow stays in the row history (E-66), each retry has its audit row.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any, cast
from uuid import UUID

import httpx
import psycopg
import pytest

from agent_hub.audit.chain import append_audits
from agent_hub.db.pool import transaction
from agent_hub.sessions import taskstate
from agent_hub.sessions.taskstate import HUB, RULE_RUN, Actor, TaskRow, lock_task
from agent_hub.workitems import follow, store
from agent_hub.workitems.store import KEY_NUMBER_MAX
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.orgs.support import Actor as Person
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workitems.support import audited, capture, fields, refusal, start, stored, task_of, topic

Json = dict[str, Any]
FAILED = "UPDATE hub.task_follow SET state = 'failed', attempts = 5, finished_at = %s, reason = %s WHERE task_id = %s"
"""A follow ended `failed` as the job ends it (`follow.failed`), written straight into its row."""


def _story(desk: Desk, topic_id: str, count: int) -> tuple[str, list[str]]:
    story = task_of(desk, "story", topic_id=topic_id)
    subs = []
    for _ in range(count):
        desk.hub.clock.advance(1)
        subs.append(task_of(desk, "subtask", story))
    return story, subs


def _topics(desk: Desk, tasks: list[str]) -> set[str | None]:
    return {stored(desk, each)[4] for each in tasks}


def _row(desk: Desk, task: str) -> tuple[Any, ...]:
    """`(state, attempts, reason, generation, requested_kind, requested_by, rule_id, run_id)` of the task's follow."""
    (found,) = desk.rows(
        "SELECT state, attempts, reason, generation, requested_kind, requested_by::text, rule_id::text, run_id::text"
        " FROM hub.task_follow WHERE task_id = %s",
        task,
    )
    return tuple(found)


def _retry(desk: Desk, task: str, actor: Person | None = None) -> httpx.Response:
    return (actor or desk.scene.writer).browser.post(f"/v1/tasks/{task}/follow/retry", json={})


def _read(desk: Desk, task: str) -> Json:
    response = desk.scene.reader.browser.get(f"/v1/tasks/{task}/follow")
    assert response.status_code == 200, response.text
    return cast(Json, response.json())


def _run(desk: Desk) -> int:
    return follow.run(desk.hub.app.state.hub)


def _exhausted(desk: Desk, monkeypatch: pytest.MonkeyPatch, story: str) -> None:
    """Five failed steps in a row: the follow of `story` ends `failed`, `attempts_exhausted` (as the job ends it)."""
    calls: list[int] = []

    def append(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        raise psycopg.errors.DeadlockDetected("deadlock detected")

    with monkeypatch.context() as patched:
        patched.setattr(follow, "append_audits", append)
        for pause in (1, 2, 4, 8, 0):
            assert _run(desk) == 0
            desk.hub.clock.advance(pause)
    assert len(calls) == 5
    assert _row(desk, story)[:3] == ("failed", 5, "attempts_exhausted")


def _failed_story(desk: Desk, monkeypatch: pytest.MonkeyPatch, count: int = 3) -> tuple[str, list[str], str, str]:
    """A story of topic `a` with `count` sub-tasks, moved to `b`, whose follow failed `attempts_exhausted`."""
    a, b = topic(desk), topic(desk)
    story, subs = _story(desk, a, count)
    assert fields(desk, story, {"topic_id": b}).status_code == 200
    _exhausted(desk, monkeypatch, story)
    return story, subs, a, b


def _history(desk: Desk, task: str) -> list[tuple[Any, ...]]:
    return desk.rows(
        "SELECT old_values ->> 'state', old_values ->> 'generation' FROM hub.row_history"
        " WHERE table_name = 'task_follow' AND row_key ->> 'task_id' = %s ORDER BY changed_at",
        task,
    )


def _retries(desk: Desk) -> list[tuple[str, str, str, Json]]:
    """`(actor_kind, actor_id, task, detail)` of the audit rows of the retries, oldest first, checked against the
    contract."""
    return [(kind, actor, str(target), detail) for kind, actor, target, detail in audited(desk, follow.RETRY_ACTION)]


# ------------------------------------------------------------------------------------------------------ the retry


def test_a_retry_after_the_attempts_ran_out_lets_the_job_move_the_rest(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    story, subs, a, b = _failed_story(desk, monkeypatch)
    admin = desk.scene.admin
    generation = _row(desk, story)[3]
    desk.hub.clock.advance(30)
    now = desk.hub.clock()
    answer = _retry(desk, story, admin)
    assert answer.status_code == 200, answer.text
    # the answer of the read, as the read gives it now: running again, nothing failed, nothing ended
    assert answer.json() == _read(desk, story)
    found = answer.json()["follow"]
    assert (found["state"], found["attempts"], found["reason"], found["finished_at"]) == ("running", 0, None, None)
    assert (found["subtasks"], found["pending"], found["topic_id"]) == (3, 3, b)
    assert _row(desk, story) == ("running", 0, None, generation + 1, "user", admin.id, None, None)
    assert desk.rows("SELECT next_at = %s, requested_at = %s FROM hub.task_follow WHERE task_id = %s", now, now, story)[
        0
    ] == (True, True)
    # the job takes it at once and moves the rest under the person who retried
    assert _topics(desk, subs) == {a}
    assert _run(desk) == 3
    assert _topics(desk, subs) == {b}
    assert _row(desk, story)[:3] == ("done", 0, None)
    actors = desk.rows(
        "SELECT DISTINCT actor_id::text FROM hub.audit WHERE task_id = ANY(%s::uuid[]) AND action = 'task.fields'"
        " AND detail ->> 'cause' = 'parent_moved'",
        subs,
    )
    assert actors == [(admin.id,)]
    # the retry's own audit row: who retried which task's follow, the reason it had failed with, and that a person
    # (the writer, who moved the story) had requested it before
    assert _retries(desk) == [
        ("user", admin.id, story, {"reason": "attempts_exhausted", "state": "running", "from_kind": "user"})
    ]


def test_a_failed_follow_with_nothing_left_ends_done_at_once(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every sub-task got the parent's topic after the follow failed (each written to it): the retry ends the follow
    `done` in the request, as a move does that leaves nothing to the job; with frames owed it runs for them."""
    story, subs, _a, b = _failed_story(desk, monkeypatch, 2)
    for sub in subs:
        assert fields(desk, sub, {"topic_id": b}).status_code == 200
    answer = _retry(desk, story)
    assert answer.status_code == 200, answer.text
    found = answer.json()["follow"]
    assert (found["state"], found["pending"], found["reason"], found["attempts"]) == ("done", 0, None, 0)
    assert found["finished_at"] == found["requested_at"]
    assert _retries(desk)[-1][3] == {"reason": "attempts_exhausted", "state": "done", "from_kind": "user"}
    assert _run(desk) == 0
    # frames still owed (a move under another epic): it runs, and the job sends them and ends it
    desk.execute(FAILED, desk.hub.clock(), "attempts_exhausted", story)
    desk.execute("UPDATE hub.task_follow SET frames = true WHERE task_id = %s", story)
    found = _retry(desk, story).json()["follow"]
    assert (found["state"], found["pending"]) == ("running", 0)
    assert _run(desk) == 0
    assert _row(desk, story)[:3] == ("done", 0, None)


def test_a_retry_of_numbers_that_ran_out_fails_again(desk: Desk) -> None:
    """`keys_exhausted` does not go away by itself: the retry is taken, and the next step ends the follow `failed`
    again while the topic has no number left; once numbers are free again a retry moves the sub-tasks."""
    a, b = topic(desk), topic(desk)
    assert start(desk, b).status_code == 200
    story, subs = _story(desk, a, 2)
    assert fields(desk, story, {"topic_id": b}).status_code == 200
    desk.execute("UPDATE hub.topic_key_counter SET last = %s WHERE topic_id = %s", KEY_NUMBER_MAX, b)
    assert _run(desk) == 0
    assert _row(desk, story)[:3] == ("failed", 1, "keys_exhausted")
    assert _retry(desk, story).json()["follow"]["state"] == "running"
    assert _retries(desk)[-1][3] == {"reason": "keys_exhausted", "state": "running", "from_kind": "user"}
    assert _run(desk) == 0
    assert _row(desk, story)[:3] == ("failed", 1, "keys_exhausted")
    assert _topics(desk, subs) == {a}
    desk.execute("UPDATE hub.topic_key_counter SET last = %s WHERE topic_id = %s", KEY_NUMBER_MAX - 10, b)
    assert _retry(desk, story).status_code == 200
    assert _run(desk) == 2
    assert _topics(desk, subs) == {b}


def test_a_rule_s_failed_follow_retried_by_a_person_is_the_person_s(desk: Desk) -> None:
    """A follow a rule's action caused names the hub with the rule and the run; the person who retries it becomes its
    requester, the rule and the run are cleared from the follow but named in the retry's audit row, and the job's rows
    name the person."""
    a, b = topic(desk), topic(desk)
    story, subs = _story(desk, a, 2)
    rule, run = UUID(new_id()), UUID(new_id())
    token = RULE_RUN.set((rule, run))
    try:
        with transaction(desk.hub.pool) as connection:
            follow.defer(connection, UUID(story))
            connection.execute("UPDATE hub.task SET topic_id = %s WHERE id = %s", (b, story))
            task = cast(TaskRow, lock_task(connection, story))
            follow.record(connection, task, UUID(b), HUB, desk.hub.clock(), frames=False)
    finally:
        RULE_RUN.reset(token)
    desk.execute(FAILED, desk.hub.clock(), "attempts_exhausted", story)
    assert _row(desk, story)[4:] == ("hub", None, str(rule), str(run))
    assert _retry(desk, story).status_code == 200
    writer = desk.scene.writer.id
    assert _row(desk, story)[:2] == ("running", 0)
    assert _row(desk, story)[4:] == ("user", writer, None, None)
    # the rule stays traceable: the retry's audit row names the rule and the run whose follow the person took over
    assert _retries(desk) == [
        (
            "user",
            writer,
            story,
            {
                "reason": "attempts_exhausted",
                "state": "running",
                "from_kind": "hub",
                "rule_id": str(rule),
                "run_id": str(run),
            },
        )
    ]
    assert _run(desk) == 2
    details = desk.rows(
        "SELECT actor_kind, actor_id::text, detail ? 'rule_id' FROM hub.audit WHERE task_id = ANY(%s::uuid[])"
        " AND action = 'task.fields' AND detail ->> 'cause' = 'parent_moved'",
        subs,
    )
    assert details == [("user", writer, False)] * 2


def test_nothing_of_the_failed_follow_is_deleted(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """E-66: the failed follow stays in the row history beside every later state, and each retry has its row."""
    story, _subs, _a, _b = _failed_story(desk, monkeypatch, 1)
    generation = _row(desk, story)[3]
    assert _retry(desk, story).status_code == 200
    assert _run(desk) == 1
    desk.execute(FAILED, desk.hub.clock(), "attempts_exhausted", story)
    assert _retry(desk, story).status_code == 200
    kept = _history(desk, story)
    assert ("failed", str(generation)) in kept
    assert ("failed", str(generation + 1)) in kept
    assert len(_retries(desk)) == 2
    assert desk.rows("SELECT count(*) FROM hub.task_follow WHERE task_id = %s", story) == [(1,)]


# ------------------------------------------------------------------------------------------------------- refusals


def test_a_running_or_done_follow_is_refused(desk: Desk) -> None:
    a, b = topic(desk), topic(desk)
    story, _subs = _story(desk, a, 2)
    assert fields(desk, story, {"topic_id": b}).status_code == 200
    before = _row(desk, story)
    assert refusal(_retry(desk, story)) == (409, "conflict", {"reason": "follow_not_failed"})
    assert _row(desk, story) == before
    assert _run(desk) == 2
    done = _row(desk, story)
    assert done[0] == "done"
    assert refusal(_retry(desk, story)) == (409, "conflict", {"reason": "follow_not_failed"})
    assert _row(desk, story) == done
    assert _retries(desk) == []


def test_no_follow_an_unknown_task_and_an_unread_one_answer_alike(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Invariant 2: a task whose sub-tasks never followed it, an unknown task and a task the caller does not read are
    all `404 not_found`, the same body."""
    plain, _subs = _story(desk, topic(desk), 1)
    story, _subs, _a, _b = _failed_story(desk, monkeypatch, 1)
    unknown = _retry(desk, new_id())
    assert (unknown.status_code, unknown.json()) == (404, {"error": "not_found"})
    never = _retry(desk, plain)
    stranger = _retry(desk, story, desk.scene.stranger)
    for answer in (never, stranger):
        assert (answer.status_code, answer.json()) == (unknown.status_code, unknown.json())
    assert _row(desk, story)[0] == "failed"


def test_the_right_is_that_of_a_move(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """A reader of the task without the right to write it is `403 forbidden`, as for a move of it; so is a writer of an
    archived workgroup. Neither takes the trees' lock."""
    story, _subs, _a, _b = _failed_story(desk, monkeypatch, 1)
    locked: list[UUID] = []
    real = store.lock_tree

    def lock_tree(connection: Any, wg: UUID) -> None:
        locked.append(wg)
        real(connection, wg)

    monkeypatch.setattr(store, "lock_tree", lock_tree)
    assert refusal(_retry(desk, story, desk.scene.reader))[:2] == (403, "forbidden")
    desk.execute("UPDATE hub.wg SET archived_seq = 99 WHERE id = %s", desk.wg)
    assert refusal(_retry(desk, story))[:2] == (403, "forbidden")
    assert locked == []
    desk.execute("UPDATE hub.wg SET archived_seq = NULL WHERE id = %s", desk.wg)
    assert _retry(desk, story).status_code == 200
    assert locked == [UUID(desk.wg)]


@switched_off
def test_with_the_switch_off_the_route_is_unknown(desk: Desk) -> None:
    a, b = topic(desk), topic(desk)
    story = _capture_story(desk, a)
    assert fields(desk, story, {"topic_id": b}).status_code == 200
    desk.execute(FAILED, desk.hub.clock(), "attempts_exhausted", story)
    assert _retry(desk, story).status_code == 404
    assert desk.rows("SELECT state FROM hub.task_follow WHERE task_id = %s", story) == [("failed",)]


def _capture_story(desk: Desk, topic_id: str) -> str:
    """A story with one sub-task written straight into the rows (the fields of the hierarchy are the feature's)."""
    story, sub = capture(desk), capture(desk)
    desk.execute("UPDATE hub.task SET issue_type = 'story', topic_id = %s WHERE id = %s", topic_id, story)
    desk.execute("UPDATE hub.task SET issue_type = 'subtask', parent_id = %s WHERE id = %s", story, sub)
    return story


# ---------------------------------------------------------------------------------------------------- concurrency


def _waiting(desk: Desk) -> int:
    with desk.hub.pool.connection() as connection:
        found = connection.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND datname = current_database()"
        ).fetchone()
    return int(found[0]) if found else 0


def _race(desk: Desk, first: Callable[[Any], None], *others: Callable[[], Any]) -> list[Any]:
    """`first(connection)` in an open transaction, then each of `others` in a thread, each of which must wait for a
    lock; then `first` commits. The results of `others` (an exception as a result)."""
    out: dict[int, Any] = {}

    def run(index: int, work: Callable[[], Any]) -> None:
        try:
            out[index] = work()
        except BaseException as error:
            out[index] = error

    threads = [threading.Thread(target=run, args=(index, work)) for index, work in enumerate(others)]
    with desk.hub.pool.connection() as connection:
        with connection.transaction():
            first(connection)
            for count, thread in enumerate(threads, start=1):
                thread.start()
                deadline = time.monotonic() + 10
                while _waiting(desk) < count:
                    assert time.monotonic() < deadline, "a writer never waited"
                    time.sleep(0.01)
        for thread in threads:
            thread.join(30)
    assert not any(thread.is_alive() for thread in threads)
    return [out[index] for index in range(len(others))]


def test_two_retries_at_once_take_the_follow_up_once(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    story, _subs, _a, _b = _failed_story(desk, monkeypatch, 2)
    generation = _row(desk, story)[3]
    # a step of another follow of the workgroup holds the trees' lock: both retries wait for it, then go one by one
    hold: Callable[[Any], None] = lambda connection: store.lock_tree(connection, UUID(desk.wg))  # noqa: E731
    answers = _race(desk, hold, lambda: _retry(desk, story), lambda: _retry(desk, story, desk.scene.admin))
    assert sorted(answer.status_code for answer in answers) == [200, 409]
    (refused,) = [answer for answer in answers if answer.status_code == 409]
    assert refusal(refused) == (409, "conflict", {"reason": "follow_not_failed"})
    assert _row(desk, story)[:4] == ("running", 0, None, generation + 1)
    assert len(_retries(desk)) == 1


def test_a_late_failure_or_end_of_the_failed_follow_leaves_the_retry_alone(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job read the follow (its generation) before it failed; its failure or the end of its frames comes after the
    retry: the generation keeps both from touching the follow the retry started."""
    story, _subs, _a, _b = _failed_story(desk, monkeypatch, 2)
    _state, _attempts, _reason, generation, *_rest = _row(desk, story)
    old = follow.Follow(UUID(story), UUID(desk.org), UUID(desk.wg), generation)
    assert _retry(desk, story).status_code == 200
    retried = _row(desk, story)
    with transaction(desk.hub.pool) as connection:
        follow.failed(connection, old, desk.hub.clock(), None)
        follow.failed(connection, old, desk.hub.clock(), follow.KEYS_EXHAUSTED)
    desk.execute("UPDATE hub.task_follow SET frames = true WHERE task_id = %s", story)
    with transaction(desk.hub.pool) as connection:
        follow.ended(connection, old, desk.hub.clock())
    assert _row(desk, story) == retried
    assert retried[:4] == ("running", 0, None, generation + 1)
    assert _run(desk) == 2
    assert _row(desk, story)[:3] == ("done", 0, None)


def test_a_move_of_the_parent_beside_a_retry_wins_and_never_deadlocks(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A move that holds the trees' lock first records its follow, and the retry that waited for it is refused; a retry
    that holds it first is replaced by the move that waited for it. Either way the move's follow is the one the job
    takes, and nothing deadlocks."""
    story, subs, a, _b = _failed_story(desk, monkeypatch, 2)
    c = topic(desk)
    generation = _row(desk, story)[3]
    mover = Actor("user", UUID(desk.scene.admin.id))

    def move(connection: Any) -> None:
        # what the fields route does for a topic move, under the trees' lock it takes first
        store.lock_tree(connection, UUID(desk.wg))
        follow.defer(connection, UUID(story))
        connection.execute("UPDATE hub.task SET topic_id = %s WHERE id = %s", (c, story))
        task = cast(TaskRow, lock_task(connection, story))
        follow.record(connection, task, UUID(c), mover, desk.hub.clock(), frames=False)

    (answer,) = _race(desk, move, lambda: _retry(desk, story))
    assert refusal(answer) == (409, "conflict", {"reason": "follow_not_failed"})
    assert _row(desk, story)[:6] == ("running", 0, None, generation + 1, "user", desk.scene.admin.id)
    # the other order: the retry holds the trees' lock, the person's move of the parent waits and replaces it
    desk.execute(FAILED, desk.hub.clock(), "attempts_exhausted", story)

    def retried(connection: Any) -> None:
        follow.retry(connection, UUID(desk.scene.writer.id), UUID(story), now=desk.hub.clock())

    (moved,) = _race(desk, retried, lambda: fields(desk, story, {"topic_id": a}, desk.scene.admin))
    assert moved.status_code == 200, moved.text
    # the move's follow replaced the retried one: the sub-tasks are on `a` already, so it ended `done` in the move
    assert _row(desk, story)[:6] == ("done", 0, None, generation + 3, "user", desk.scene.admin.id)
    assert _topics(desk, subs) == {a}
    assert _run(desk) == 0


def test_the_retry_takes_the_trees_lock_before_the_follow_s_row(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """`LOCK_ORDER`: the trees' lock of the workgroup, then the follow's row, then the audit lock; a step of the job
    takes the trees' lock before the row as well, so the two never wait in a circle."""
    story, _subs, _a, _b = _failed_story(desk, monkeypatch, 1)
    order: list[str] = []
    real_lock, real_audit = store.lock_tree, taskstate.audit

    def lock_tree(connection: Any, wg: UUID) -> None:
        order.append("tree")
        real_lock(connection, wg)

    def audit(*args: Any, **kwargs: Any) -> None:
        state = args[0].execute("SELECT state FROM hub.task_follow WHERE task_id = %s", (story,)).fetchone()
        order.append(f"audit after {state[0]}")
        real_audit(*args, **kwargs)

    monkeypatch.setattr(store, "lock_tree", lock_tree)
    monkeypatch.setattr(follow, "audit", audit)
    assert _retry(desk, story).status_code == 200
    assert order == ["tree", "audit after running"]
    # a failed step of the retried follow is counted against it again (its generation is the job's now)
    monkeypatch.setattr(follow, "append_audits", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("x")))
    assert _run(desk) == 0
    assert _row(desk, story)[:2] == ("running", 1)
    monkeypatch.setattr(follow, "append_audits", append_audits)
    desk.hub.clock.advance(1)
    assert _run(desk) == 1
