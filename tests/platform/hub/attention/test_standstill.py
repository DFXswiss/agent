"""The count of the standstills with open work (ADR-4783, `agent_hub.attention.standstill`): once per standstill after
ten minutes, with whether the record names a reason; the next step of the hub is stored and derived once for old
records."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.attention import jobs, standstill
from agent_hub.attention.derive import UNNAMED_REASONS
from agent_hub.audit import chain
from agent_hub.registry import JOBS, concat_sequences
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.attention.support import Situation, attention_frames
from tests.platform.hub.attention.test_pulls import Pulls
from tests.platform.hub.tasks.support import audit_rows


def _run(situation: Situation) -> int:
    return standstill.count(situation.hub.app.state.hub)


def _details(situation: Situation) -> list[dict[str, Any]]:
    return [row[3] for row in audit_rows(situation.desk, standstill.AUDIT)]


def _resting(situation: Situation, *, todos: int = 0) -> str:
    """An idle task with `todos` open to-dos and its derived record."""
    task = situation.insert_task(situation.desk.wg, situation.scene.writer.id, state="idle")
    situation.desk.execute("UPDATE hub.task SET open_todos = %s WHERE id = %s", todos, task)
    situation.refresh(task)
    return task


def _stored(situation: Situation, task: str) -> str | None:
    [(found,)] = situation.desk.rows("SELECT hub_next FROM hub.task_attention WHERE task_id = %s", task)
    return found if found is None else str(found)


def test_the_job_is_discovered() -> None:
    [found] = [job for job in concat_sequences(JOBS) if job.name == "attention.standstill"]
    assert found.run is standstill.count
    assert found.interval_seconds == jobs.INTERVAL_SECONDS


def test_a_task_with_open_work_is_counted_once_after_ten_minutes(situation: Situation) -> None:
    _resting(situation, todos=1)
    _resting(situation)  # nothing is open: no standstill
    situation.hub.clock.advance(9 * 60)
    assert _run(situation) == 0
    situation.hub.clock.advance(60)
    assert _run(situation) == 1
    assert _details(situation) == [{"reason": "idle", "named": False, "open": "todo", "stood_s": 600}]
    situation.hub.clock.advance(3600)
    assert _run(situation) == 0  # the same standstill


def test_a_named_reason_is_counted_as_named_and_a_new_standstill_again(situation: Situation) -> None:
    task = _resting(situation, todos=1)
    set_reason = "UPDATE hub.task_attention SET category = 'blocked', reason = 'model_refused' WHERE task_id = %s"
    situation.desk.execute(set_reason, task)
    situation.hub.clock.advance(601)
    assert _run(situation) == 1
    situation.refresh(task)  # back to `done/idle`: another standstill begins now
    assert _run(situation) == 0
    situation.hub.clock.advance(601)
    assert _run(situation) == 1
    assert [(row["reason"], row["named"]) for row in _details(situation)] == [("model_refused", True), ("idle", False)]


def test_a_working_and_a_closed_task_are_never_counted(situation: Situation) -> None:
    for state in ("working", "closed"):
        task = situation.insert_task(situation.desk.wg, situation.scene.writer.id, state=state)
        situation.desk.execute("UPDATE hub.task SET open_todos = 1 WHERE id = %s", task)
        situation.refresh(task)
    situation.hub.clock.advance(3600)
    assert _run(situation) == 0


def test_a_prompt_nobody_took_is_open_work(situation: Situation) -> None:
    task, session = situation.working()
    situation.step(session, "idle")
    situation.prompt(task)
    situation.desk.execute(
        "UPDATE hub.task_attention SET category = 'done', reason = 'idle', since = %s WHERE task_id = %s",
        situation.hub.clock() - timedelta(minutes=5),
        task,
    )
    situation.hub.clock.advance(9 * 60)
    assert _run(situation) == 0  # the record is old enough, the prompt is not
    situation.hub.clock.advance(61)
    assert _run(situation) == 1
    assert _details(situation)[0]["open"] == "prompt"


def test_a_prompt_sent_during_a_turn_and_never_taken_is_open_work_and_a_withdrawn_one_is_not(
    situation: Situation,
) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(5)
    situation.prompt(task)
    situation.step(session, "idle")
    [(event,)] = situation.desk.rows(
        "SELECT id FROM hub.event WHERE task_id = %s AND kind = 'prompt' ORDER BY received_at DESC LIMIT 1", task
    )
    now = situation.hub.clock()
    withdraw = (
        "INSERT INTO hub.prompt_withdrawal (event_id, task_id, requested_by, requested_at, withdrawn_at)"
        " VALUES (%s, %s, %s, %s, %s)"
    )
    situation.desk.execute(withdraw, event, task, situation.scene.writer.id, now, now)
    situation.hub.clock.advance(601)
    assert _run(situation) == 0
    situation.desk.execute("DELETE FROM hub.prompt_withdrawal WHERE event_id = %s", event)
    assert _run(situation) == 1
    assert _details(situation)[0]["open"] == "prompt"


def test_an_open_pull_request_is_open_work_and_an_ended_one_is_not(situation: Situation) -> None:
    pulls = Pulls(situation)
    pulls.link(1, state="open")
    situation.refresh(pulls.task)
    ended = Pulls(situation)
    ended.links = 10
    ended.link(2, state="closed")
    situation.refresh(ended.task)
    assert situation.kind(ended.task) == ("done", "idle")
    situation.hub.clock.advance(601)
    assert _run(situation) == 1
    [detail] = _details(situation)
    assert detail["open"] == "pull"
    assert detail["reason"].startswith("pull_")
    assert detail["named"] is (detail["reason"] not in UNNAMED_REASONS)


def test_a_wait_with_a_time_is_counted_as_named_and_a_question_of_a_working_task_is_not_counted(
    situation: Situation,
) -> None:
    task, session = situation.working()
    situation.desk.execute("UPDATE hub.task SET open_todos = 1 WHERE id = %s", task)
    until = situation.hub.clock() + timedelta(hours=1)
    situation.desk.execute("UPDATE hub.session SET github_wait_until = %s WHERE id = %s", until, session)
    situation.step(session, "idle")
    assert _stored(situation, task) == "continues"
    asks = situation.insert_task(situation.desk.wg, situation.scene.writer.id, state="working")
    situation.desk.execute("UPDATE hub.task SET open_todos = 1 WHERE id = %s", asks)
    situation.refresh(asks)
    situation.desk.execute(
        "UPDATE hub.task_attention SET category = 'needs_decision', reason = 'assigned', hub_next = 'person'"
        " WHERE task_id = %s",
        asks,
    )
    situation.hub.clock.advance(601)
    assert _run(situation) == 1
    assert _details(situation) == [{"reason": "github_wait", "named": True, "open": "todo", "stood_s": 601}]


def test_a_next_step_that_contradicts_its_category_is_derived_again(situation: Situation) -> None:
    """A hub of the release before changes the category of a record and leaves its `hub_next` (rolling start)."""
    task = _resting(situation)
    situation.desk.execute("UPDATE hub.task_attention SET hub_next = 'works' WHERE task_id = %s", task)
    assert _run(situation) == 0
    assert _stored(situation, task) == "nothing"


def test_two_passes_side_by_side_count_a_standstill_once(situation: Situation) -> None:
    _resting(situation, todos=1)
    situation.hub.clock.advance(601)
    with ThreadPoolExecutor(2) as pool:
        counted = list(pool.map(lambda _pass: _run(situation), range(2)))
    assert sum(counted) + _run(situation) == 1  # a pass that met the lock leaves the count to the next one
    assert len(_details(situation)) == 1


def test_a_record_of_an_older_release_says_unknown_until_the_job_derives_it(
    situation: Situation, published: MemoryPublisher
) -> None:
    task = _resting(situation)
    assert _stored(situation, task) == "nothing"
    situation.desk.execute("UPDATE hub.task_attention SET hub_next = NULL WHERE task_id = %s", task)
    path = f"/v1/tasks/{task}"
    assert situation.scene.writer.browser.get(path).json()["attention"]["hub_next"] == "unknown"
    published.clear()
    assert _run(situation) == 0
    assert situation.scene.writer.browser.get(path).json()["attention"]["hub_next"] == "nothing"
    assert [(data["task_id"], data["hub_next"]) for _wg, data in attention_frames(published)] == [(task, "nothing")]
    published.clear()
    assert _run(situation) == 0
    assert attention_frames(published) == []


def test_a_busy_audit_lock_ends_the_pass_and_the_next_one_counts(situation: Situation) -> None:
    _resting(situation, todos=1)
    situation.hub.clock.advance(601)
    with situation.hub.pool.connection() as holder, holder.transaction():
        holder.execute(chain.WAIT_AUDIT_LOCK, (chain.AUDIT_LOCK,))
        assert _run(situation) == 0
    assert _details(situation) == []
    assert _run(situation) == 1


def test_a_busy_audit_lock_leaves_an_old_record_to_the_next_pass(situation: Situation) -> None:
    task = _resting(situation, todos=1)
    situation.desk.execute("UPDATE hub.task_attention SET hub_next = NULL WHERE task_id = %s", task)
    situation.hub.clock.advance(601)
    with situation.hub.pool.connection() as holder, holder.transaction():
        holder.execute(chain.WAIT_AUDIT_LOCK, (chain.AUDIT_LOCK,))
        assert _run(situation) == 0
        assert _stored(situation, task) is None
    assert _run(situation) == 1  # derived and counted
    assert _stored(situation, task) == "nothing"


def test_a_failed_pass_counts_nothing_twice(situation: Situation, monkeypatch: pytest.MonkeyPatch) -> None:
    """The audit row and the mark are one transaction: neither stands without the other."""
    _resting(situation, todos=1)
    situation.hub.clock.advance(601)

    def broken(*_args: object) -> None:
        raise psycopg.errors.LockNotAvailable

    with monkeypatch.context() as patched:
        patched.setattr(standstill, "append_audits", broken)
        assert _run(situation) == 0
    assert _run(situation) == 1
    assert len(_details(situation)) == 1
