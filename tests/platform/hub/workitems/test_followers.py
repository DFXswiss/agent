"""U-HUB-workitems (ADR-906 section 2; ADR-1191, rule E-87; inventory V39; owner decision of 2026-12-22): a move of a
task to another topic answers first, and its sub-tasks follow in the job `workitems.follow`
(`agent_hub.workitems.follow`), whose state `GET /v1/tasks/{task}/follow` answers.

- **The request.** It moves the task, records the follow in its own transaction and leaves the sub-tasks where they
  are; its statements do not grow with them. A topic without key numbers for them refuses the move as before.
- **The job.** It moves them in steps with their audit rows as the request wrote them before (`cause` `parent_moved`,
  the key, status and sprint the triggers changed), each step idempotent; a crash between the request and the job, or
  inside a step, loses nothing; a transient failure is taken again after a pause and ends `failed` after five; numbers
  that ran out meanwhile end it at once.
- **Concurrency.** A second move of the parent while the job runs replaces the follow (the job moves the sub-tasks to
  the parent's topic as it is then) and waits for a step, never deadlocks; a write that would change a sub-task's topic
  while it runs is `409 conflict`, `follow_running`; any other write of a sub-task lands.
- **Invariant 2.** The state names counts of the parent's sub-tasks alone, a reader who cannot read the parent gets
  the answer of an unknown task, and a step's audit rows stand together and are rows of the sub-tasks alone, for 0, 1
  and 50 sub-tasks.
- **The switch.** Off, the route is unknown and the move and the job still run: a repair of ADR-1191 is never behind a
  feature switch (section 6). The previous hub code, which sets nothing, still moves the sub-tasks in its update."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import append_audits
from agent_hub.db.pool import transaction
from agent_hub.http import timing
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, RULE_RUN, Actor, TaskRow, lock_task
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.workitems import follow, task_fields
from agent_hub.workitems.jobs import JOBS
from agent_hub.workitems.store import KEY_NUMBER_MAX
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk, frames
from tests.platform.hub.workflows.support import Flow, assign, move, status
from tests.platform.hub.workitems.support import (
    capture,
    fields,
    keys,
    refusal,
    second_wg,
    start,
    stored,
    task_of,
    topic,
)

Json = dict[str, Any]


def _context(desk: Desk) -> Any:
    return desk.hub.app.state.hub


def _run(desk: Desk) -> int:
    """One pass of the job, as the hub's job runner calls it."""
    (job,) = JOBS
    assert job.name == "workitems.follow"
    return cast(int, job.run(_context(desk)))


def _story(desk: Desk, topic_id: str, count: int) -> tuple[str, list[str]]:
    story = task_of(desk, "story", topic_id=topic_id)
    subs = []
    for _ in range(count):
        desk.hub.clock.advance(1)
        subs.append(task_of(desk, "subtask", story))
    return story, subs


def _topics(desk: Desk, task: list[str]) -> set[str | None]:
    return {stored(desk, each)[4] for each in task}


def _state(desk: Desk, task: str) -> tuple[Any, ...] | None:
    found = desk.rows("SELECT state, attempts, reason, topic_id FROM hub.task_follow WHERE task_id = %s", task)
    return None if not found else tuple(found[0])


def _followed(desk: Desk, task: str) -> list[Json]:
    """The audit details `task.fields` of the sub-task `task` that followed its parent, oldest first."""
    return [
        cast(Json, row[0])
        for row in desk.rows(
            "SELECT detail FROM hub.audit WHERE task_id = %s AND action = 'task.fields'"
            " AND detail ->> 'cause' = 'parent_moved' ORDER BY seq",
            task,
        )
    ]


def _read(desk: Desk, task: str, actor: Any = None) -> Any:
    return (actor or desk.scene.reader).browser.get(f"/v1/tasks/{task}/follow")


# --------------------------------------------------------------------------------------------- the request, the job


def test_a_move_answers_first_and_the_job_moves_the_sub_tasks(desk: Desk) -> None:
    a, b = topic(desk), topic(desk)
    assert start(desk, b).status_code == 200
    story, subs = _story(desk, a, 3)
    assert _read(desk, story).json() == {"task_id": story, "follow": None}
    answer = fields(desk, story, {"topic_id": b})
    assert answer.status_code == 200, answer.text
    assert answer.json()["task"]["topic_id"] == b
    # answered: the story is moved, its sub-tasks are not yet, and the follow is recorded
    assert stored(desk, story)[4] == b
    assert _topics(desk, subs) == {a}
    assert _state(desk, story) == ("running", 0, None, UUID(b))
    found = _read(desk, story).json()["follow"]
    assert (found["state"], found["topic_id"], found["subtasks"], found["pending"]) == ("running", b, 3, 3)
    assert (found["finished_at"], found["attempts"], found["reason"]) == (None, 0, None)
    assert [_followed(desk, sub) for sub in subs] == [[], [], []]
    # the job moves them, each with its audit row under the person who moved the story, numbered in creation order
    assert _run(desk) == 3
    assert _topics(desk, subs) == {b}
    numbers = [keys(desk, sub)[-1] for sub in subs]
    assert [(topic_id, open_key) for topic_id, _number, open_key in numbers] == [(b, True)] * 3
    assert [number for _t, number, _o in numbers] == sorted(number for _t, number, _o in numbers)
    for sub, (_t, number, _o) in zip(subs, numbers, strict=True):
        (detail,) = _followed(desk, sub)
        assert (detail["topic_id"], detail["cause"], detail["key_number"]) == (b, "parent_moved", number)
    actors = desk.rows(
        "SELECT DISTINCT actor_kind, actor_id FROM hub.audit WHERE task_id = ANY(%s::uuid[]) AND action = 'task.fields'"
        " AND detail ->> 'cause' = 'parent_moved'",
        subs,
    )
    assert actors == [("user", UUID(desk.scene.writer.id))]
    # the pass's next step found none left: done, and the next pass finds nothing
    assert _state(desk, story) == ("done", 0, None, UUID(b))
    found = _read(desk, story).json()["follow"]
    assert (found["state"], found["pending"], found["subtasks"]) == ("done", 0, 3)
    assert found["finished_at"] is not None
    assert _run(desk) == 0
    assert [len(_followed(desk, sub)) for sub in subs] == [1, 1, 1]


def test_the_job_names_what_the_triggers_changed_on_a_sub_task(desk: Desk) -> None:
    """The workflow of the new topic sets the status, the key ends, the sprint is left: the audit row of the job names
    each as the request's row did before the repair."""
    review = new_id()
    first = Flow(desk, statuses=[status(review, "inProgress")])
    first.transitions = [
        move(new_id(), None, review),
        move(new_id(), None, first.done),
        move(new_id(), None, first.todo),
    ]
    first.saved()
    second = Flow(desk).saved()
    a, b = topic(desk), topic(desk)
    assert assign(desk, a, first.id).status_code == 200
    assert assign(desk, b, second.id).status_code == 200
    assert start(desk, a).status_code == 200
    story, (sub,) = _story(desk, a, 1)
    assert fields(desk, sub, {"status": "inProgress", "status_id": review}).status_code == 200
    (old_number,) = [number for topic_id, number, _open in keys(desk, sub) if topic_id == a]
    assert fields(desk, story, {"topic_id": b}).status_code == 200
    assert _run(desk) == 1
    (detail,) = _followed(desk, sub)
    assert detail["topic_id"] == b
    assert detail["key_number"] is None  # its key of `a` ended; `b` has no keys
    # the workflow of `b` puts it into its status of the same category: the code stays, the status changes
    assert "status" not in detail
    assert "status_id" in detail
    assert detail["status_id"] != review
    assert keys(desk, sub) == [(a, old_number, False)]


def test_the_request_does_not_grow_with_the_sub_tasks(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    a, b = topic(desk), topic(desk)
    assert start(desk, b).status_code == 200
    counted: dict[int, int] = {}
    for count in (1, 5, 25):
        story, _subs = _story(desk, a, count)
        figures = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", figures)
        assert fields(desk, story, {"topic_id": b}).status_code == 200
        found = figures.snapshot()
        counted[count] = sum(s.count for s in found.statements if s.owner.startswith("PUT /v1/tasks/{task}"))
    assert counted[1] == counted[5] == counted[25], counted


@pytest.mark.parametrize("room", [3, 2])
def test_a_topic_without_numbers_for_the_sub_tasks_refuses_the_move(desk: Desk, room: int) -> None:
    """The story and its two sub-tasks need three numbers of `b`: with two left the move is refused as before the
    repair (`409 conflict`, `keys_exhausted`), and nothing is stored."""
    a, b = topic(desk), topic(desk)
    assert start(desk, b).status_code == 200
    story, subs = _story(desk, a, 2)
    desk.execute("UPDATE hub.topic_key_counter SET last = %s WHERE topic_id = %s", KEY_NUMBER_MAX - room, b)
    answer = fields(desk, story, {"topic_id": b})
    if room == 3:
        assert answer.status_code == 200, answer.text
        assert _run(desk) == 2
        assert _topics(desk, [story, *subs]) == {b}
        return
    assert refusal(answer) == (409, "conflict", {"reason": "keys_exhausted"})
    assert _topics(desk, [story, *subs]) == {a}
    assert _state(desk, story) is None


def test_a_move_without_a_topic_and_back_leaves_nothing_behind(desk: Desk) -> None:
    a = topic(desk)
    story, subs = _story(desk, a, 2)
    assert fields(desk, story, {"topic_id": None}).status_code == 200
    assert _read(desk, story).json()["follow"]["topic_id"] is None
    assert _run(desk) == 2
    assert _topics(desk, subs) == {None}
    # back to `a` before the job ran: the follow is replaced, the job moves them to `a`
    assert fields(desk, story, {"topic_id": a}).status_code == 200
    # a write of a sub-task meanwhile lands and leaves its topic to the job
    assert fields(desk, subs[0], {"urgency": "high"}).status_code == 200
    assert stored(desk, subs[0])[4] is None
    assert _run(desk) == 2
    assert _topics(desk, subs) == {a}
    # a parent whose sub-tasks have its new topic already leaves nothing to the job
    assert fields(desk, story, {"urgency": "low"}).status_code == 200
    plain = task_of(desk, "story", topic_id=a)
    assert fields(desk, plain, {"topic_id": None}).status_code == 200
    assert _state(desk, plain) is None


def test_a_move_under_another_epic_sends_the_sub_tasks_frames_after_the_request(
    desk: Desk, published: MemoryPublisher
) -> None:
    """The epic every sub-task derives changed: the request sends no frame of a sub-task, the job sends one frame per
    sub-task with the new epic, writes no row of them, and ends the follow; with a topic move in the same request the
    job moves them first, then sends the frames."""
    a, b = topic(desk), topic(desk)
    first, second = task_of(desk, "epic", topic_id=a), task_of(desk, "epic", topic_id=a)
    story = task_of(desk, "story", first, topic_id=a)
    subs = [task_of(desk, "subtask", story) for _ in range(3)]
    before = len(frames(published, "task"))
    assert fields(desk, story, {"parent_id": second}).status_code == 200
    sent = frames(published, "task")[before:]
    assert [frame["task_id"] for frame in sent] == [story]
    assert _state(desk, story) == ("running", 0, None, UUID(a))
    assert _read(desk, story).json()["follow"]["pending"] == 0
    head = int(desk.rows("SELECT max(seq) FROM hub.audit")[0][0])
    assert _run(desk) == 0
    sent = frames(published, "task")[before + 1 :]
    assert sorted(frame["task_id"] for frame in sent) == sorted(subs)
    assert {frame["epic_id"] for frame in sent} == {second}
    assert desk.rows("SELECT count(*) FROM hub.audit WHERE seq > %s", head) == [(0,)]
    assert _state(desk, story) == ("done", 0, None, UUID(a))
    # both in one request: moved, then framed once more, and the frames still owed survive a second move meanwhile
    assert fields(desk, story, {"parent_id": first, "topic_id": b}).status_code == 200
    assert fields(desk, story, {"topic_id": a}).status_code == 200
    assert desk.rows("SELECT frames FROM hub.task_follow WHERE task_id = %s", story) == [(True,)]
    before = len(frames(published, "task"))
    assert _run(desk) == 0
    sent = frames(published, "task")[before:]
    assert sorted(frame["task_id"] for frame in sent) == sorted(subs)
    assert {frame["epic_id"] for frame in sent} == {first}
    assert _state(desk, story) == ("done", 0, None, UUID(a))
    assert _topics(desk, subs) == {a}
    # a story without sub-tasks leaves nothing to the job
    lonely = task_of(desk, "story", first, topic_id=a)
    assert fields(desk, lonely, {"parent_id": second}).status_code == 200
    assert _state(desk, lonely) is None


def test_the_frames_are_owed_until_nothing_is_left_to_move(desk: Desk) -> None:
    """A move of the parent between the step and the frames leaves the follow running: the next pass moves first."""
    a, b = topic(desk), topic(desk)
    first, second = task_of(desk, "epic", topic_id=a), task_of(desk, "epic", topic_id=a)
    story = task_of(desk, "story", first, topic_id=a)
    subs = [task_of(desk, "subtask", story) for _ in range(2)]
    assert fields(desk, story, {"parent_id": second}).status_code == 200
    with transaction(_context(desk).pool) as connection:
        due = follow.due(connection, desk.hub.clock())
    assert due is not None
    # the story moves meanwhile and leaves its sub-tasks behind (as the request does before it records the follow)
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SELECT set_config('hub.subtask_follow', %s, true)", (story,))
        connection.execute("UPDATE hub.task SET topic_id = %s WHERE id = %s", (b, story))
    follow.frame(_context(desk), due)
    assert _state(desk, story) == ("running", 0, None, UUID(a))
    assert _run(desk) == 2
    assert _state(desk, story) == ("done", 0, None, UUID(a))
    assert _topics(desk, subs) == {b}


# ---------------------------------------------------------------------------------------------- crashes and failures


def test_a_crash_between_the_request_and_the_job_loses_nothing(desk: Desk) -> None:
    """The follow is a row of the request's transaction: a hub that went down after the answer (its job never ran)
    finds it on its next start, and a step that ends with a crash is rolled back whole and done again."""
    a, b = topic(desk), topic(desk)
    story, subs = _story(desk, a, 3)
    assert fields(desk, story, {"topic_id": b}).status_code == 200
    # nothing but the database survives: the row is there, committed
    assert desk.rows("SELECT count(*) FROM hub.task_follow WHERE task_id = %s AND state = 'running'", story) == [(1,)]
    moved: list[int | None] = []

    def crash() -> None:
        with transaction(_context(desk).pool) as connection:
            due = follow.due(connection, desk.hub.clock())
            assert due is not None
            moved.append(follow.step(connection, due, desk.hub.clock(), Effects()))
            raise RuntimeError("the process ends before the commit")

    with pytest.raises(RuntimeError):
        crash()
    assert moved == [3]
    assert _topics(desk, subs) == {a}
    assert [_followed(desk, sub) for sub in subs] == [[], [], []]
    assert _run(desk) == 3
    assert _topics(desk, subs) == {b}
    assert [len(_followed(desk, sub)) for sub in subs] == [1, 1, 1]


def _failing(monkeypatch: pytest.MonkeyPatch, error: Exception, times: int) -> list[int]:
    """`follow.append_audits` fails `times` times with `error`, then works; the list counts the calls."""
    calls: list[int] = []
    real = append_audits

    def append(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) <= times:
            raise error
        return real(*args, **kwargs)

    monkeypatch.setattr(follow, "append_audits", append)
    return calls


def test_a_failed_step_is_taken_again_after_its_pause(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    a, b = topic(desk), topic(desk)
    story, subs = _story(desk, a, 2)
    assert fields(desk, story, {"topic_id": b}).status_code == 200
    _failing(monkeypatch, psycopg.errors.DeadlockDetected("deadlock detected"), 1)
    assert _run(desk) == 0
    assert _state(desk, story) == ("running", 1, None, UUID(b))
    assert _topics(desk, subs) == {a}
    # its pause: not before a second has passed
    assert _run(desk) == 0
    assert _read(desk, story).json()["follow"]["attempts"] == 1
    desk.hub.clock.advance(1)
    assert _run(desk) == 2
    assert _topics(desk, subs) == {b}
    assert _run(desk) == 0
    # the step that moved them did not fail: the failed steps in a row are 0 again
    assert _state(desk, story) == ("done", 0, None, UUID(b))


def test_only_failures_in_a_row_end_the_follow(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every other step fails: a step that moves sub-tasks sets the count back, so scattered failures never add up to
    five, and every sub-task follows."""
    a, b = topic(desk), topic(desk)
    monkeypatch.setattr(follow, "BATCH", 1)
    story, subs = _story(desk, a, 6)
    assert fields(desk, story, {"topic_id": b}).status_code == 200
    calls: list[int] = []

    def append(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) % 2:
            raise psycopg.errors.DeadlockDetected("deadlock detected")
        return append_audits(*args, **kwargs)

    monkeypatch.setattr(follow, "append_audits", append)
    for _ in range(12):
        _run(desk)
        assert cast(tuple[Any, ...], _state(desk, story))[:3] in {
            ("running", 0, None),
            ("running", 1, None),
            ("done", 0, None),
        }
        desk.hub.clock.advance(8)
    assert len(calls) >= 11
    assert _state(desk, story) == ("done", 0, None, UUID(b))
    assert _topics(desk, subs) == {b}


@pytest.mark.parametrize(
    "error",
    [
        psycopg.errors.SerializationFailure("could not serialize"),
        psycopg.errors.LockNotAvailable("lock timeout"),
        psycopg.OperationalError("the connection is gone"),
        RuntimeError("no failure a step expects"),
    ],
)
def test_five_failed_steps_end_the_follow_failed(desk: Desk, monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    a, b = topic(desk), topic(desk)
    story, subs = _story(desk, a, 2)
    assert fields(desk, story, {"topic_id": b}).status_code == 200
    calls = _failing(monkeypatch, error, 10)
    for pause in (1, 2, 4, 8, 0):
        assert _run(desk) == 0
        desk.hub.clock.advance(pause)
    assert len(calls) == 5
    assert _state(desk, story) == ("failed", 5, "attempts_exhausted", UUID(b))
    found = _read(desk, story).json()["follow"]
    assert (found["state"], found["reason"], found["attempts"], found["pending"]) == (
        "failed",
        "attempts_exhausted",
        5,
        2,
    )
    assert found["finished_at"] is not None
    # a failed follow is final; a new move of the parent starts a new one
    desk.hub.clock.advance(60)
    assert _run(desk) == 0
    assert _topics(desk, subs) == {a}
    monkeypatch.undo()
    assert fields(desk, story, {"topic_id": a}).status_code == 200
    assert fields(desk, story, {"topic_id": b}).status_code == 200
    assert _state(desk, story) == ("running", 0, None, UUID(b))
    assert _run(desk) == 2
    assert _topics(desk, subs) == {b}


def test_numbers_that_ran_out_meanwhile_end_the_follow_failed(desk: Desk) -> None:
    a, b = topic(desk), topic(desk)
    assert start(desk, b).status_code == 200
    story, subs = _story(desk, a, 2)
    assert fields(desk, story, {"topic_id": b}).status_code == 200
    # another task took the last numbers after the request
    desk.execute("UPDATE hub.topic_key_counter SET last = %s WHERE topic_id = %s", KEY_NUMBER_MAX, b)
    assert _run(desk) == 0
    assert _state(desk, story) == ("failed", 1, "keys_exhausted", UUID(b))
    assert _topics(desk, subs) == {a}


def test_the_pause_grows_and_stays_at_its_longest() -> None:
    assert [follow.backoff(n).total_seconds() for n in (1, 2, 3, 4, 5, 9)] == [1, 2, 4, 8, 8, 8]
    assert follow.backoff(1) == timedelta(seconds=1)


# ------------------------------------------------------------------------------------------------------- concurrency


def _waiting(desk: Desk) -> int:
    with desk.hub.pool.connection() as connection:
        found = connection.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND datname = current_database()"
        ).fetchone()
    return int(found[0]) if found else 0


def _race(desk: Desk, first: Callable[[Any], None], second: Callable[[], Any]) -> Any:
    """`first(connection)` in an open transaction, then `second()` in a thread, which must wait for a lock `first`
    holds; then `first` commits. The result of `second`."""
    out: dict[str, Any] = {}

    def run() -> None:
        try:
            out["result"] = second()
        except BaseException as error:
            out["error"] = error

    with desk.hub.pool.connection() as connection:
        with connection.transaction():
            first(connection)
            thread = threading.Thread(target=run)
            thread.start()
            deadline = time.monotonic() + 10
            while _waiting(desk) == 0:
                assert time.monotonic() < deadline, "the second writer never waited"
                time.sleep(0.02)
        thread.join(30)
    assert not thread.is_alive()
    if "error" in out:
        raise out["error"]
    return out["result"]


def _step(desk: Desk, story: str) -> Callable[[Any], None]:
    def run(connection: Any) -> None:
        due = follow.due(connection, desk.hub.clock())
        assert due is not None
        assert str(due.task_id) == story
        assert follow.step(connection, due, desk.hub.clock(), Effects()) is not None

    return run


def test_a_second_move_while_a_step_runs_waits_and_replaces_the_follow(desk: Desk) -> None:
    a, b, c = topic(desk), topic(desk), topic(desk)
    story, subs = _story(desk, a, 3)
    assert fields(desk, story, {"topic_id": b}).status_code == 200
    # a step holds the trees' lock and the sub-tasks' rows; the second move waits for it, no deadlock
    found = _race(desk, _step(desk, story), lambda: fields(desk, story, {"topic_id": c}))
    assert found.status_code == 200, found.text
    assert _topics(desk, subs) == {b}
    assert _state(desk, story) == ("running", 0, None, UUID(c))
    assert _run(desk) == 3
    assert _topics(desk, [story, *subs]) == {c}
    assert [[detail["topic_id"] for detail in _followed(desk, sub)] for sub in subs] == [[b, c]] * 3
    # the replaced follow is kept (E-66)
    kept = desk.rows(
        "SELECT old_values ->> 'topic_id' FROM hub.row_history WHERE table_name = 'task_follow'"
        " AND row_key ->> 'task_id' = %s ORDER BY changed_at",
        story,
    )
    assert (b,) in kept


def _move_after_due(desk: Desk, monkeypatch: pytest.MonkeyPatch, story: str, topic_id: str, actor: Any) -> None:
    """The job's next `due` reads the follow, then a move of the parent by `actor` commits, before the step takes its
    locks (the move a step waits for at `TREE_LOCK`)."""
    real = follow.due
    moved: list[int] = []

    def due(connection: Any, now: Any) -> Any:
        found = real(connection, now)
        if found is not None and not moved:
            moved.append(1)
            desk.hub.clock.advance(1)
            answer = fields(desk, story, {"topic_id": topic_id}, actor)
            assert answer.status_code == 200, answer.text
        return found

    monkeypatch.setattr(follow, "due", due)


def test_a_move_after_the_job_read_the_follow_is_audited_under_its_person(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b, c = topic(desk), topic(desk), topic(desk)
    story, subs = _story(desk, a, 2)
    writer, admin = desk.scene.writer, desk.scene.admin
    assert fields(desk, story, {"topic_id": b}).status_code == 200
    _move_after_due(desk, monkeypatch, story, c, admin)
    assert _run(desk) == 2
    assert _topics(desk, subs) == {c}
    assert desk.rows("SELECT requested_by FROM hub.task_follow WHERE task_id = %s", story) == [(UUID(admin.id),)]
    actors = desk.rows(
        "SELECT actor_id, detail ->> 'topic_id' FROM hub.audit WHERE task_id = ANY(%s::uuid[])"
        " AND action = 'task.fields' AND detail ->> 'cause' = 'parent_moved'",
        subs,
    )
    assert actors == [(UUID(admin.id), c)] * 2
    assert UUID(writer.id) not in {actor for actor, _topic in actors}


def test_a_failure_of_a_replaced_follow_does_not_count_against_the_new_one(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b, c = topic(desk), topic(desk), topic(desk)
    story, subs = _story(desk, a, 2)
    assert fields(desk, story, {"topic_id": b}).status_code == 200
    # four failures in a row, then the job reads the follow, a new move replaces it, and the step fails once more
    calls = _failing(monkeypatch, psycopg.errors.DeadlockDetected("deadlock detected"), 5)
    for pause in (1, 2, 4, 8):
        assert _run(desk) == 0
        desk.hub.clock.advance(pause)
    assert _state(desk, story) == ("running", 4, None, UUID(b))
    _move_after_due(desk, monkeypatch, story, c, desk.scene.writer)
    # the fifth failure was a step of the replaced follow: the new one is untouched and its next step moves them
    assert _run(desk) == 2
    assert len(calls) == 6
    assert _state(desk, story) == ("done", 0, None, UUID(c))
    assert _topics(desk, subs) == {c}


def test_a_plain_write_of_a_sub_task_never_waits_for_the_trees(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review of #1957: a write that names no field of the hierarchy holds the sub-task's row - since #2562 after the
    global audit lock (`taskstate.lock_task`) - and reads the parent; the parent's move, sent meanwhile, waits for that
    audit lock (its `lock_fields` holds the trees' lock first), and the job's pass after it moves the sub-tasks. The
    write leaves the topic as it is and never takes the trees' lock after its row's, so no circle of waits: the move
    waits for the write's own backend and nothing else; the time of the whole is printed and judged by no test
    (ADR-3753). The move runs in a thread of its own, as two requests do: sent from inside the write's
    transaction in the same thread, it would wait for a lock its own caller holds."""
    a, b = topic(desk), topic(desk)
    story, subs = _story(desk, a, 2)
    real = task_fields._parent
    moved: list[Any] = []
    threads: list[threading.Thread] = []

    def blocked_by(holder: int) -> int:
        with desk.hub.pool.connection() as connection:
            found = connection.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'"
                " AND datname = current_database() AND %s = ANY(pg_blocking_pids(pid))",
                (holder,),
            ).fetchone()
        return int(found[0]) if found else 0

    def parent(connection: Any, task: Any, parent_id: Any) -> Any:
        if str(task.id) == subs[0] and not threads:
            # the parent's move is sent now, while the write holds the audit lock and the sub-task's row
            holder = connection.info.backend_pid
            threads.append(threading.Thread(target=lambda: moved.append(fields(desk, story, {"topic_id": b}))))
            threads[0].start()
            deadline = time.monotonic() + 10
            while blocked_by(holder) == 0:
                assert time.monotonic() < deadline, "the parent's move never waited for the write"
                time.sleep(0.02)
            # it waits for the write alone: nothing else holds what it waits for
            assert _waiting(desk) == 1
        return real(connection, task, parent_id)

    monkeypatch.setattr(task_fields, "_parent", parent)
    started = time.monotonic()
    answer = fields(desk, subs[0], {"urgency": "high"})
    assert answer.status_code == 200, answer.text
    assert answer.json()["task"]["topic_id"] == a
    threads[0].join(30)
    assert not threads[0].is_alive()
    # the move committed once the write did, and the job's step then moved both sub-tasks: no failed step
    assert len(moved) == 1, moved
    assert moved[0].status_code == 200, moved[0].text
    job = [_run(desk)]
    took = time.monotonic() - started
    assert job == [2]
    assert _state(desk, story) == ("done", 0, None, UUID(b))
    assert _topics(desk, subs) == {b}
    print(f"the write, the move and the job's step: {took * 1000:.1f} ms")


def test_a_sub_task_left_behind_by_a_failed_follow_is_still_written(desk: Desk) -> None:
    """Review of #1957: after a follow failed `keys_exhausted`, a write of a sub-task it left behind that names no
    field of the hierarchy does what it names; only a write of its topic brings it to its parent's."""
    a, b = topic(desk), topic(desk)
    assert start(desk, b).status_code == 200
    story, subs = _story(desk, a, 2)
    assert fields(desk, story, {"topic_id": b}).status_code == 200
    desk.execute("UPDATE hub.topic_key_counter SET last = %s WHERE topic_id = %s", KEY_NUMBER_MAX, b)
    assert _run(desk) == 0
    assert _state(desk, story) == ("failed", 1, "keys_exhausted", UUID(b))
    answer = fields(desk, subs[0], {"urgency": "high"})
    assert answer.status_code == 200, answer.text
    assert desk.rows("SELECT urgency, topic_id FROM hub.task WHERE id = %s", subs[0])[0] == ("high", UUID(a))
    # an explicit write of its topic is refused by the keys, as a move of it would be
    assert refusal(fields(desk, subs[0], {"topic_id": b})) == (409, "conflict", {"reason": "keys_exhausted"})


def test_a_move_after_a_failed_follow_starts_a_new_one(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review of #1957: a move of the parent that finds a failed follow records a new one, also when every sub-task
    has the new topic already (it ends `done` in the request); the next move of the parent tries again."""
    a, b, c = topic(desk), topic(desk), topic(desk)
    assert start(desk, b).status_code == 200
    story, subs = _story(desk, a, 2)
    assert fields(desk, story, {"topic_id": b}).status_code == 200
    desk.execute("UPDATE hub.topic_key_counter SET last = %s WHERE topic_id = %s", KEY_NUMBER_MAX, b)
    assert _run(desk) == 0
    assert _state(desk, story) == ("failed", 1, "keys_exhausted", UUID(b))
    # back to the topic the sub-tasks still have: a new follow, done at once - no failed answer stays
    desk.hub.clock.advance(1)
    assert fields(desk, story, {"topic_id": a}).status_code == 200
    assert _state(desk, story) == ("done", 0, None, UUID(a))
    found = _read(desk, story).json()["follow"]
    assert (found["state"], found["pending"], found["reason"]) == ("done", 0, None)
    assert found["finished_at"] is not None
    assert _run(desk) == 0
    # attempts exhausted, then each sub-task written to the parent's topic: the failed follow has nothing pending, and
    # the next move of the parent starts a new follow again
    assert fields(desk, story, {"topic_id": c}).status_code == 200
    _failing(monkeypatch, psycopg.errors.DeadlockDetected("deadlock detected"), 10)
    for pause in (1, 2, 4, 8, 0):
        assert _run(desk) == 0
        desk.hub.clock.advance(pause)
    assert _state(desk, story) == ("failed", 5, "attempts_exhausted", UUID(c))
    monkeypatch.undo()
    for sub in subs:
        assert fields(desk, sub, {"topic_id": c}).status_code == 200
    found = _read(desk, story).json()["follow"]
    assert (found["state"], found["pending"]) == ("failed", 0)
    desk.hub.clock.advance(1)
    assert fields(desk, story, {"topic_id": a}).status_code == 200
    assert _state(desk, story) == ("running", 0, None, UUID(a))
    assert _run(desk) == 2
    assert _topics(desk, subs) == {a}


def test_the_end_of_the_frames_never_ends_the_follow_of_a_newer_move(desk: Desk) -> None:
    """Review of #1957: the job read a follow that owes only frames; a topic move of the parent records a new follow
    and holds its row while the end of the frames waits for it. The end then sees the new row, but the sub-tasks as
    they were before the move: only the follow's generation keeps it from ending the new follow with every sub-task
    off the new topic. The clock stands still: the two follows share their `requested_at`."""
    a, b = topic(desk), topic(desk)
    first, second = task_of(desk, "epic", topic_id=a), task_of(desk, "epic", topic_id=a)
    story = task_of(desk, "story", first, topic_id=a)
    subs = [task_of(desk, "subtask", story) for _ in range(2)]
    assert fields(desk, story, {"parent_id": second}).status_code == 200
    assert _state(desk, story) == ("running", 0, None, UUID(a))
    with transaction(_context(desk).pool) as connection:
        due = follow.due(connection, desk.hub.clock())
    assert due is not None

    def move(connection: Any) -> None:
        # what the fields route does for a topic move: the setting, the update, the follow
        follow.defer(connection, UUID(story))
        connection.execute("UPDATE hub.task SET topic_id = %s WHERE id = %s", (b, story))
        task = cast(TaskRow, lock_task(connection, story))
        follow.record(
            connection, task, UUID(b), Actor("user", UUID(desk.scene.writer.id)), desk.hub.clock(), frames=False
        )

    def end() -> None:
        with transaction(_context(desk).pool) as connection:
            # the job's transactions run at the hub's default isolation, which `ended` relies on (a new snapshot for
            # each statement, so its look at the sub-tasks comes after the lock of the follow's row)
            assert connection.execute("SHOW transaction_isolation").fetchone() == ("read committed",)
            follow.ended(connection, due, desk.hub.clock())

    _race(desk, move, end)
    assert _state(desk, story) == ("running", 0, None, UUID(b))
    assert desk.rows("SELECT generation FROM hub.task_follow WHERE task_id = %s", story) == [(2,)]
    assert _topics(desk, subs) == {a}
    assert _read(desk, story).json()["follow"]["pending"] == 2
    # the next pass takes the new follow
    assert _run(desk) == 2
    assert _state(desk, story) == ("done", 0, None, UUID(b))
    assert _topics(desk, subs) == {b}


def test_a_sub_task_s_topic_is_the_job_s_while_its_parent_follows(desk: Desk) -> None:
    a, b = topic(desk), topic(desk)
    story, subs = _story(desk, a, 2)
    other = task_of(desk, "story", topic_id=a)
    assert fields(desk, story, {"topic_id": b}).status_code == 200
    for changes in ({"parent_id": other}, {"issue_type": "task", "parent_id": None}):
        assert refusal(fields(desk, subs[0], changes)) == (409, "conflict", {"reason": "follow_running"})
    # a write that leaves its topic alone lands, and a parent named again unchanged is no change of its topic
    assert fields(desk, subs[0], {"urgency": "high", "parent_id": story}).status_code == 200
    # a sub-task's own write holds its row; the step waits for it and then moves it too
    found = _race(
        desk,
        lambda connection: connection.execute("UPDATE hub.task SET urgency = 'urgent' WHERE id = %s", (subs[1],)),
        lambda: _run(desk),
    )
    assert found == 2
    assert desk.rows("SELECT urgency, topic_id FROM hub.task WHERE id = %s", subs[1])[0] == ("urgent", UUID(b))
    assert _run(desk) == 0
    assert fields(desk, subs[0], {"parent_id": other}).status_code == 200
    assert stored(desk, subs[0])[4] == a


def test_two_parents_follow_at_once(desk: Desk) -> None:
    a, b = topic(desk), topic(desk)
    assert start(desk, b).status_code == 200
    one, one_subs = _story(desk, a, 4)
    two, two_subs = _story(desk, a, 4)
    answers: list[Any] = []
    gate = threading.Barrier(2)

    def send(task: str) -> None:
        gate.wait()
        answers.append(fields(desk, task, {"topic_id": b}))

    threads = [threading.Thread(target=send, args=(task,)) for task in (one, two)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(answer.status_code for answer in answers) == [200, 200]
    assert _run(desk) == 8
    assert _topics(desk, [*one_subs, *two_subs]) == {b}
    assert [len(_followed(desk, sub)) for sub in (*one_subs, *two_subs)] == [1] * 8
    numbers = [keys(desk, sub)[-1][1] for sub in (*one_subs, *two_subs)]
    assert len(set(numbers)) == 8


def test_a_large_follow_takes_several_steps(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    a, b = topic(desk), topic(desk)
    monkeypatch.setattr(follow, "BATCH", 2)
    monkeypatch.setattr(follow, "PASS_STEPS", 2)
    story, subs = _story(desk, a, 5)
    assert fields(desk, story, {"topic_id": b}).status_code == 200
    assert _run(desk) == 4
    assert _read(desk, story).json()["follow"]["pending"] == 1
    assert _run(desk) == 1
    assert _topics(desk, subs) == {b}


def test_a_step_of_an_ended_follow_does_nothing(desk: Desk) -> None:
    a, b = topic(desk), topic(desk)
    story, _subs = _story(desk, a, 1)
    assert fields(desk, story, {"topic_id": b}).status_code == 200
    with transaction(_context(desk).pool) as connection:
        due = follow.due(connection, desk.hub.clock())
    assert due is not None
    assert _run(desk) == 1
    assert _run(desk) == 0
    with transaction(_context(desk).pool) as connection:
        assert follow.step(connection, due, desk.hub.clock(), Effects()) is None
        assert follow.due(connection, desk.hub.clock()) is None


# -------------------------------------------------------------------------------------------------------- invariant 2


@pytest.mark.parametrize("count", [0, 1, 50])
def test_the_follow_reveals_no_task_its_reader_does_not_read(desk: Desk, count: int) -> None:
    a, b = topic(desk), topic(desk)
    assert start(desk, b).status_code == 200
    # a tree of the same topic in a workgroup the writer does not read (the admin's): never moved, never counted
    hidden, admin = second_wg(desk), desk.scene.admin
    hidden_story = capture(desk, admin, hidden)
    assert fields(desk, hidden_story, {"issue_type": "story", "topic_id": a}, actor=admin).status_code == 200
    for _ in range(3):
        sub = capture(desk, admin, hidden)
        assert fields(desk, sub, {"issue_type": "subtask", "parent_id": hidden_story}, actor=admin).status_code == 200
    story, subs = _story(desk, a, count)
    assert fields(desk, story, {"topic_id": b}).status_code == 200
    head = int(desk.rows("SELECT max(seq) FROM hub.audit")[0][0])
    assert _run(desk) == count
    found = desk.rows("SELECT seq, task_id, wg_id FROM hub.audit WHERE seq > %s ORDER BY seq", head)
    seqs = [row[0] for row in found]
    assert seqs == list(range(head + 1, head + 1 + len(found))), "the job's rows do not stand together"
    assert {str(row[1]) for row in found} == set(subs)
    assert {str(row[2]) for row in found} <= {desk.wg}
    assert len(found) == count
    assert _topics(desk, [hidden_story]) == {a}
    answer = _read(desk, story).json()["follow"]
    if count == 0:
        assert answer is None
    else:
        assert (answer["subtasks"], answer["pending"]) == (count, 0)
    # a person who does not read the story's workgroup: the answer of an unknown task
    unknown = _read(desk, new_id(), desk.scene.stranger)
    refused = _read(desk, story, desk.scene.stranger)
    assert (refused.status_code, refused.json()) == (unknown.status_code, unknown.json())
    assert refused.status_code == 404


# ------------------------------------------------------------------------------------------------- the switch, rollout


def _tree_by_rows(desk: Desk, topic_id: str, count: int) -> tuple[str, list[str]]:
    """A story with sub-tasks written straight into the rows (the fields of the hierarchy are the feature's)."""
    story = capture(desk)
    desk.execute("UPDATE hub.task SET issue_type = 'story', topic_id = %s WHERE id = %s", topic_id, story)
    subs = [capture(desk) for _ in range(count)]
    for sub in subs:
        desk.execute("UPDATE hub.task SET issue_type = 'subtask', parent_id = %s WHERE id = %s", story, sub)
    return story, subs


@switched_off
def test_with_the_switch_off_the_move_and_the_job_still_run(desk: Desk) -> None:
    a, b = topic(desk), topic(desk)
    story, subs = _tree_by_rows(desk, a, 2)
    assert _topics(desk, subs) == {a}
    assert fields(desk, story, {"topic_id": b}).status_code == 200
    assert _topics(desk, subs) == {a}
    assert _read(desk, story).status_code == 404
    assert _run(desk) == 2
    assert _topics(desk, subs) == {b}


def test_the_previous_hub_code_still_moves_the_sub_tasks_in_its_update(desk: Desk) -> None:
    """A writer that sets nothing (the previous hub code, a session of the owner) moves the sub-tasks in its update
    as before; a setting that names another task skips nothing."""
    a, b, c = topic(desk), topic(desk), topic(desk)
    story, subs = _story(desk, a, 2)
    desk.execute("UPDATE hub.task SET topic_id = %s WHERE id = %s", b, story)
    assert _topics(desk, subs) == {b}
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SELECT set_config('hub.subtask_follow', %s, true)", (new_id(),))
        connection.execute("UPDATE hub.task SET topic_id = %s WHERE id = %s", (c, story))
    assert _topics(desk, subs) == {c}
    assert _state(desk, story) is None


BAD_REQUESTERS = {
    "a person without an ID": ("user", None, None, None),
    "a rule without a run": ("hub", None, "rule", None),
    "a run without a rule": ("hub", None, None, "run"),
    "an unknown kind": ("device", None, None, None),
}
"""Rows without a person, which the trigger `task_follow_requester_kind` leaves as written."""
NORMALISED_REQUESTERS = {
    "the hub with a person": ("hub", "person", None, None),
    "a person with a rule": ("user", "person", "rule", "run"),
}
"""Rows that name a person, which the trigger makes a person's (`user`, no rule, no run) before the CHECKs."""
PREVIOUS_RECORD = (
    "INSERT INTO hub.task_follow (task_id, org_id, wg_id, topic_id, requested_by, requested_at, state, attempts,"
    " next_at, finished_at, reason, frames, generation)"
    " VALUES (%s, %s, %s, %s, %s, %s, 'running', 0, %s, NULL, NULL, %s, 1)"
    " ON CONFLICT (task_id) DO UPDATE SET topic_id = EXCLUDED.topic_id, requested_by = EXCLUDED.requested_by,"
    " requested_at = EXCLUDED.requested_at, state = 'running', attempts = 0, next_at = EXCLUDED.next_at,"
    " finished_at = NULL, reason = NULL, generation = hub.task_follow.generation + 1,"
    " frames = EXCLUDED.frames OR (hub.task_follow.state = 'running' AND hub.task_follow.frames)"
)
"""The upsert of `follow.record` of the previous hub release (develop before WM-14), which knows none of the columns
of migration `20261222223457_task_follow_requester`."""


def _requester(desk: Desk, task: str) -> tuple[Any, ...]:
    found = desk.rows(
        "SELECT requested_kind, requested_by::text, rule_id::text, run_id::text, generation, state"
        " FROM hub.task_follow WHERE task_id = %s",
        task,
    )
    return tuple(found[0])


def _moved(desk: Desk, story: str, actor: Actor, rule_run: tuple[UUID, UUID] | None = None) -> str:
    """A move of `story` to a new topic as the fields route makes it (the setting, the update, the follow), by this
    release's `follow.record` for `actor`, while a rule acts when `rule_run` is given; the new topic."""
    target = topic(desk)
    token = RULE_RUN.set(rule_run)
    try:
        with transaction(desk.hub.pool) as connection:
            follow.defer(connection, UUID(story))
            connection.execute("UPDATE hub.task SET topic_id = %s WHERE id = %s", (target, story))
            task = cast(TaskRow, lock_task(connection, story))
            follow.record(connection, task, UUID(target), actor, desk.hub.clock(), frames=False)
    finally:
        RULE_RUN.reset(token)
    return target


def test_the_previous_hub_code_moves_a_parent_a_rule_moved_before(desk: Desk) -> None:
    """ADR-906 section 12, invariant 6: during a rollout the previous hub code's move of a parent whose follow a rule's
    action wrote (`hub`, rule and run) overwrites `requested_by` alone; the trigger `task_follow_requester_kind` makes
    the row a person's, so the move is not refused, and the next generation is the person's follow."""
    story, _subs = _story(desk, topic(desk), 2)
    rule, run = UUID(new_id()), UUID(new_id())
    _moved(desk, story, HUB, (rule, run))
    assert _requester(desk, story) == ("hub", None, str(rule), str(run), 1, "running")
    target, person = topic(desk), desk.scene.writer.id
    with transaction(desk.hub.pool) as connection:
        connection.execute("SELECT set_config(%s, %s, true)", (follow.SETTING, story))
        connection.execute("UPDATE hub.task SET topic_id = %s WHERE id = %s", (target, story))
        task = cast(TaskRow, lock_task(connection, story))
        now = desk.hub.clock()
        connection.execute(PREVIOUS_RECORD, (task.id, task.org_id, task.wg_id, target, person, now, now, False))
        connection.execute("SELECT set_config(%s, '', true)", (follow.SETTING,))
    assert _requester(desk, story) == ("user", person, None, None, 2, "running")


def test_the_four_writes_of_this_release_keep_their_requester(desk: Desk) -> None:
    """This release names all four columns: a first follow by a person or by a rule, and a person's follow over a
    rule's and a rule's over a person's, each as written (the trigger changes none of them)."""
    person = desk.scene.writer.id
    rule, run = UUID(new_id()), UUID(new_id())
    first, _subs = _story(desk, topic(desk), 1)
    _moved(desk, first, Actor("user", UUID(person)))
    assert _requester(desk, first)[:5] == ("user", person, None, None, 1)
    _moved(desk, first, HUB, (rule, run))
    assert _requester(desk, first)[:5] == ("hub", None, str(rule), str(run), 2)
    second, _subs = _story(desk, topic(desk), 1)
    _moved(desk, second, HUB, (rule, run))
    assert _requester(desk, second)[:5] == ("hub", None, str(rule), str(run), 1)
    _moved(desk, second, Actor("user", UUID(person)))
    assert _requester(desk, second)[:5] == ("user", person, None, None, 2)


@pytest.mark.parametrize("name", sorted(NORMALISED_REQUESTERS))
def test_a_row_that_names_a_person_is_a_person_s(desk: Desk, name: str) -> None:
    """The trigger `task_follow_requester_kind`: a write that names a person makes the follow the person's."""
    story, _subs = _story(desk, topic(desk), 1)
    moved = fields(desk, story, {"topic_id": topic(desk)})
    assert moved.status_code == 200, moved.text
    ids = {"person": desk.scene.writer.id, "rule": new_id(), "run": new_id(), None: None}
    kind, person, rule, run = NORMALISED_REQUESTERS[name]
    desk.execute(
        "UPDATE hub.task_follow SET requested_kind = %s, requested_by = %s, rule_id = %s, run_id = %s"
        " WHERE task_id = %s",
        kind,
        ids[person],
        ids[rule],
        ids[run],
        story,
    )
    assert _requester(desk, story)[:4] == ("user", desk.scene.writer.id, None, None)


@pytest.mark.parametrize("name", sorted(BAD_REQUESTERS))
def test_the_requester_of_a_follow_is_checked(desk: Desk, name: str) -> None:
    """Migration `20261222223457_task_follow_requester`: a person names the person, the hub names nobody and may name
    a rule with its run (CHECK `task_follow_requester`, `task_follow_rule` and the kinds); every other row without a
    person is refused."""
    story, _subs = _story(desk, topic(desk), 1)
    moved = fields(desk, story, {"topic_id": topic(desk)})
    assert moved.status_code == 200, moved.text
    ids = {"person": desk.scene.writer.id, "rule": new_id(), "run": new_id(), None: None}
    kind, person, rule, run = BAD_REQUESTERS[name]
    with pytest.raises(psycopg.errors.CheckViolation):
        desk.execute(
            "UPDATE hub.task_follow SET requested_kind = %s, requested_by = %s, rule_id = %s, run_id = %s"
            " WHERE task_id = %s",
            kind,
            ids[person],
            ids[rule],
            ids[run],
            story,
        )
    desk.execute(
        "UPDATE hub.task_follow SET requested_kind = 'hub', requested_by = NULL, rule_id = %s, run_id = %s"
        " WHERE task_id = %s",
        new_id(),
        new_id(),
        story,
    )


def test_the_requester_is_the_actor_of_the_move() -> None:
    """`follow.requester`: a person; the hub with the rule and the run while a rule acts (`RULE_RUN`); the hub alone
    outside a rule."""
    person, rule, run = UUID(new_id()), UUID(new_id()), UUID(new_id())
    assert follow.requester(Actor("user", person)) == ("user", person, None, None)
    assert follow.requester(HUB) == ("hub", None, None, None)
    token = RULE_RUN.set((rule, run))
    try:
        assert follow.requester(HUB) == ("hub", None, rule, run)
    finally:
        RULE_RUN.reset(token)
