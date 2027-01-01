"""U-HUB-attention (backfill): `attention.backfill` derives the record of every task without one, in batches, without
announcing anything, and is idempotent (ADR-076 section 4; KOR-39)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from agent_hub import signals
from agent_hub.attention import jobs, store
from agent_hub.attention.derive import QUIET_WAITS
from agent_hub.crypto.encoding import format_time
from agent_hub.jobs import Job
from agent_hub.orchestration import events
from agent_hub.registry import JOBS, concat_sequences
from agent_hub.sessions.effects import Effects
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.attention.support import Situation, attention_frames
from tests.platform.hub.held_lock import brief, held, passes_until, queued


def test_the_job_is_discovered() -> None:
    found = [job for job in concat_sequences(JOBS) if job.name == "attention.backfill"]
    assert len(found) == 1
    assert isinstance(found[0], Job)
    assert found[0].run is jobs.backfill


def test_backfill_derives_missing_records_in_batches(
    situation: Situation, published: MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs, "BATCH", 2)
    known, session = situation.working()
    situation.step(session, "idle")
    kept = situation.record(known)
    wg, owner = situation.desk.wg, situation.scene.writer.id
    older = [situation.insert_task(wg, owner, state=state) for state in ("working", "idle", "closed", "failed", "idle")]
    published.clear()
    context = situation.hub.app.state.hub
    assert jobs.backfill(context) == len(older)
    assert situation.record(known) == kept
    kinds = [situation.kind(task) for task in older]
    assert kinds == [
        ("working", "working"),
        ("done", "idle"),
        ("done", "closed"),
        ("blocked", "session_failed"),
        ("done", "idle"),
    ]
    assert attention_frames(published) == []
    assert jobs.backfill(context) == 0


def test_the_recheck_job_is_discovered() -> None:
    found = [job for job in concat_sequences(JOBS) if job.name == "attention.recheck"]
    assert len(found) == 1
    assert found[0].run is jobs.recheck


def test_recheck_follows_the_device_assignment_of_a_waiting_task(
    situation: Situation, published: MemoryPublisher
) -> None:
    wg, owner = situation.desk.wg, situation.scene.writer.id
    waiting = situation.insert_task(wg, owner, state="scheduling")
    idle = situation.insert_task(wg, owner, state="idle")
    context = situation.hub.app.state.hub
    jobs.backfill(context)
    assert situation.kind(waiting) == ("working", "queued")
    published.clear()
    assert jobs.recheck(context) == 1
    assert attention_frames(published) == []
    situation.desk.execute("UPDATE hub.wg_device SET unassigned_seq = 1 WHERE wg_id = %s", wg)
    assert jobs.recheck(context) == 1
    assert situation.kind(waiting) == ("needs_decision", "device_missing")
    assert situation.kind(idle) == ("done", "idle")
    assert [data["task_id"] for _, data in attention_frames(published)] == [waiting]


@pytest.mark.parametrize(("column", "shown"), [("github_wait_until", "github_wait"), ("retry_wait_until", "working")])
def test_recheck_ends_a_timed_wait_whose_time_passed(
    situation: Situation, published: MemoryPublisher, column: str, shown: str
) -> None:
    """HOT-52, review of stage 3b: a runner restarted during a reported GitHub wait never reports its end; once the
    time has passed the recheck derives the task again, without any further report. The time of a continuation after a
    refusal of the model provider is no such wait while a session of the task works: it shows its work (ADR-4686; the
    task that only waits is `test_task_works.py`'s)."""
    task, session = situation.working()
    context = situation.hub.app.state.hub
    now = context.clock()
    future = now + timedelta(minutes=20)
    situation.desk.execute(f"UPDATE hub.session SET {column} = %s WHERE id = %s", future, session)
    assert jobs.recheck(context) == 0  # nothing passed yet, no task waits for a device
    effects = Effects()
    with context.pool.connection() as connection, connection.transaction():
        store.refresh(connection, task, now, effects)
    effects.flush()
    assert situation.kind(task) == ("working", shown)
    if shown == "working":
        return
    published.clear()
    # the time passes without a report: the session's column still holds it
    situation.desk.execute("UPDATE hub.task_attention SET wait_until = %s WHERE task_id = %s", now, task)
    situation.desk.execute(f"UPDATE hub.session SET {column} = %s WHERE id = %s", now, session)
    assert jobs.recheck(context) == 1
    assert situation.kind(task) == ("working", "working")
    assert [data["task_id"] for _, data in attention_frames(published)] == [task]
    assert jobs.recheck(context) == 0


def test_a_wait_without_a_turn_begins_its_own_since_and_ends_it(situation: Situation) -> None:
    """ADR-4783, KONZEPT E-106: `since` of a wait is the beginning of the wait, not of the work before it, and the work
    after it is not counted from before it; beside a running turn the wait changes nothing. `stands_since` is null
    while the turn runs and names the beginning of the standstill after it."""
    task, session = situation.working()
    began = situation.record(task)
    assert began is not None

    def stands() -> object:
        [(found,)] = situation.desk.rows("SELECT stands_since FROM hub.task_attention WHERE task_id = %s", task)
        return found

    def wait(minutes: int | None) -> tuple[object, int, str]:
        situation.hub.clock.advance(60)
        until = None if minutes is None else situation.hub.clock() + timedelta(minutes=minutes)
        situation.desk.execute("UPDATE hub.session SET github_wait_until = %s WHERE id = %s", until, session)
        situation.refresh(task)
        record = situation.record(task)
        assert record is not None
        answer = situation.scene.writer.browser.get(f"/v1/tasks/{task}").json()["attention"]
        return record.since, record.seq, answer["agent_state"]

    assert wait(20) == (began.since, began.seq, "working")  # the turn runs while an operation waits
    assert stands() is None
    situation.step(session, "idle")
    waits = situation.record(task)
    assert waits is not None
    assert (waits.kind, waits.since) == (("blocked", "github_wait"), situation.hub.clock())
    assert stands() == waits.since
    assert wait(40) == (waits.since, waits.seq, "paused")  # another time of the same wait
    # the wait ends and nobody works yet: the rest begins now, the standstill began with the wait
    rests = wait(None)
    assert (rests[0], rests[2], stands()) == (situation.hub.clock(), "result", waits.since)
    situation.step(session, "working")
    again = situation.record(task)
    assert again is not None
    assert (again.kind, again.since, stands()) == (("working", "working"), situation.hub.clock(), None)


def test_a_wait_that_ends_by_itself_tells_nobody(situation: Situation) -> None:
    """ADR-4783: no signal of the notifications and no event of an orchestrator, as while it stood in `working`."""
    task, session = situation.working()
    situation.step(session, "idle")
    seen: list[str] = []
    found = {name: list(items) for name, items in signals.configure().items()}
    found.setdefault(store.SIGNAL, []).append(lambda _name, ids: seen.append(str(ids["reason"])))
    signals.configure(found)
    try:
        until = situation.hub.clock() + timedelta(minutes=20)
        situation.desk.execute("UPDATE hub.session SET retry_wait_until = %s WHERE id = %s", until, session)
        situation.refresh(task)
    finally:
        signals.configure()
    assert situation.kind(task) == ("blocked", "model_retry")
    assert seen == []
    assert {events.kind_of(*wait) for wait in QUIET_WAITS} == {None}


def test_recheck_finds_a_session_whose_device_went_silent_without_a_word(
    situation: Situation, published: MemoryPublisher
) -> None:
    """ADR-4783: a task whose device is silent is not said to work; the record names when the device went silent."""
    _task, session = situation.working()
    context = situation.hub.app.state.hub
    assert jobs.recheck(context) == 0
    situation.hub.clock.advance(60)
    silent = situation.hub.clock()
    situation.desk.execute(
        "UPDATE hub.device SET offline_since = %s WHERE id = (SELECT device_id FROM hub.session WHERE id = %s)",
        silent,
        session,
    )
    situation.hub.clock.advance(60)
    published.clear()
    assert jobs.recheck(context) == 1
    [(_wg, frame)] = attention_frames(published)
    assert (frame["hub_next"], frame["since"], frame["stands_since"]) == (
        "unknown",
        format_time(silent),
        format_time(silent),
    )
    situation.desk.execute("UPDATE hub.device SET offline_since = NULL")
    published.clear()
    jobs.recheck(context)
    [(_wg, frame)] = attention_frames(published)
    assert (frame["hub_next"], frame["stands_since"]) == ("works", None)


def test_a_device_of_the_whole_organization_counts_as_assigned(situation: Situation) -> None:
    """KOR-41: a device given to the organization serves every workgroup; a waiting task does not need one."""
    wg, owner = situation.desk.wg, situation.scene.writer.id
    waiting = situation.insert_task(wg, owner, state="scheduling")
    situation.desk.execute("UPDATE hub.wg_device SET unassigned_seq = 1 WHERE wg_id = %s", wg)
    context = situation.hub.app.state.hub
    jobs.backfill(context)
    assert situation.kind(waiting) == ("needs_decision", "device_missing")
    situation.desk.execute(
        "INSERT INTO hub.org_device (org_id, device_id, assigned_seq) VALUES (%s, %s, 1)",
        situation.desk.org,
        situation.scene.device.id,
    )
    jobs.recheck(context)
    assert situation.kind(waiting) == ("working", "queued")


def test_recheck_rederives_a_task_nobody_started_once(situation: Situation) -> None:
    """HOT-53: a release before stage 2 derived `done/idle` for a task without a main session; the recheck makes it
    `done/unstarted` ("Not started") and leaves it alone afterwards."""
    wg, owner = situation.desk.wg, situation.scene.writer.id
    task = situation.insert_task(wg, owner, state="idle")
    context = situation.hub.app.state.hub
    jobs.backfill(context)
    situation.desk.execute("DELETE FROM hub.session WHERE task_id = %s", task)
    situation.desk.execute("UPDATE hub.task_attention SET reason = 'idle' WHERE task_id = %s", task)
    assert situation.kind(task) == ("done", "idle")
    assert jobs.recheck(context) == 1
    assert situation.kind(task) == ("done", "unstarted")
    assert jobs.recheck(context) == 0


def test_a_held_audit_lock_neither_holds_the_recheck_nor_loses_its_work(
    situation: Situation, published: MemoryPublisher
) -> None:
    """ADR-4716 section 7: a task whose record stays needs no lock; the one that changes is left over within a moment
    and derived by the next pass."""
    wg, owner = situation.desk.wg, situation.scene.writer.id
    waiting = situation.insert_task(wg, owner, state="scheduling")
    context = situation.hub.app.state.hub
    jobs.backfill(context)
    with held(context.pool):
        assert brief(lambda: jobs.recheck(context)) == 1
        assert jobs.RECORDS.left() == {}
        situation.desk.execute("UPDATE hub.wg_device SET unassigned_seq = 1 WHERE wg_id = %s", wg)
        assert brief(lambda: jobs.recheck(context)) == 1
        assert [str(task) for task in jobs.RECORDS.left()] == [waiting]
        assert situation.kind(waiting) == ("working", "queued")
        assert attention_frames(published) == []
    jobs.recheck(context)
    assert situation.kind(waiting) == ("needs_decision", "device_missing")
    assert [data["task_id"] for _, data in attention_frames(published)] == [waiting]
    assert jobs.RECORDS.left() == {}


def test_the_recheck_derives_every_record_while_writers_queue_for_the_audit_lock(
    situation: Situation, published: MemoryPublisher
) -> None:
    """ADR-4716 section 7: the audit lock is never free and several writers wait for it; every record that changes is
    derived all the same, and each change is announced once."""
    wg, owner = situation.desk.wg, situation.scene.writer.id
    waiting = [situation.insert_task(wg, owner, state="scheduling") for _ in range(3)]
    context = situation.hub.app.state.hub
    jobs.backfill(context)
    situation.desk.execute("UPDATE hub.wg_device SET unassigned_seq = 1 WHERE wg_id = %s", wg)
    published.clear()

    def derived() -> bool:
        return all(situation.kind(task) == ("needs_decision", "device_missing") for task in waiting)

    with queued(context.config.database):
        passes_until(derived, lambda: jobs.recheck(context))
    jobs.recheck(context)
    assert sorted(data["task_id"] for _, data in attention_frames(published)) == sorted(waiting)
    assert jobs.RECORDS.left() == {}


def test_an_old_record_of_a_task_nobody_started_is_served_as_not_started(situation: Situation) -> None:
    """ADR-076 section 9 (review of #644): a `done/idle` record of a task without a session, written before HOT-53,
    would read `result` ("Result ready"); the recheck re-derives it, and the hub then serves `none`/`todo`."""
    wg, owner = situation.desk.wg, situation.scene.writer.id
    task = situation.insert_task(wg, owner, state="idle")
    situation.desk.execute("DELETE FROM hub.session WHERE task_id = %s", task)
    situation.insert_record(task, wg, owner, ("done", "idle"), situation.hub.clock())

    def served() -> dict[str, object]:
        response = situation.scene.writer.browser.get(f"/v1/tasks/{task}")
        assert response.status_code == 200, response.text
        return dict(response.json()["attention"])

    assert served()["agent_state"] == "result"
    assert jobs.recheck(situation.hub.app.state.hub) == 1
    attention = served()
    assert (attention["reason"], attention["agent_state"], attention["situation"]) == ("unstarted", "none", "todo")
    assert attention["overview"] == "no_agent"
