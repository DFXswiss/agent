"""U-HUB-attention (backfill): `attention.backfill` derives the record of every task without one, in batches, without
announcing anything, and is idempotent (ADR-076 section 4; KOR-39)."""

from __future__ import annotations

import logging
from datetime import timedelta

import pytest

from agent_hub.attention import jobs
from agent_hub.attention.derive import BEFORE_4759
from agent_hub.jobs import Job
from agent_hub.operations import jobs as operation_jobs
from agent_hub.registry import JOBS, concat_sequences
from agent_hub.sessions import work
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, lock_task, refresh_task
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
    assert situation.kind(waiting) == ("pending", "queued")
    published.clear()
    assert jobs.recheck(context) == 1
    assert attention_frames(published) == []
    situation.desk.execute("UPDATE hub.wg_device SET unassigned_seq = 1 WHERE wg_id = %s", wg)
    assert jobs.recheck(context) == 1
    assert situation.kind(waiting) == ("needs_decision", "device_missing")
    assert situation.kind(idle) == ("done", "idle")
    assert [data["task_id"] for _, data in attention_frames(published)] == [waiting]


@pytest.mark.parametrize(
    ("wait", "reason"),
    [("github_wait", "github_wait"), ("retry_wait", "model_retry")],
)
def test_a_timed_wait_whose_time_passed_ends_without_a_report(
    situation: Situation,
    published: MemoryPublisher,
    caplog: pytest.LogCaptureFixture,
    wait: str,
    reason: str,
) -> None:
    """HOT-52, ADR-4759: a runner restarted during a reported wait never reports its end; once the time has passed the
    comparison of the operations' job derives the task and its record again, without a report and without the warning
    of a lost event."""
    task, session = situation.working()
    retried = reason == "model_retry"
    # a continued turn is one the model provider refused: its task rests with that reason (ADR-4686)
    situation.step(session, "idle", "model_rate_limit" if retried else None)
    context = situation.hub.app.state.hub
    begun = context.clock()
    until = begun + timedelta(minutes=20)
    situation.desk.execute(
        f"UPDATE hub.session SET {wait}_until = %s, {wait}_at = %s WHERE id = %s", until, begun, session
    )
    effects = Effects()
    with context.pool.connection() as connection, connection.transaction():
        row = lock_task(connection, task)
        assert row is not None
        refresh_task(connection, row, begun, HUB, effects)
    effects.flush()
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.since) == (("blocked" if retried else "pending", reason), begun)
    assert operation_jobs.settle_lagging(context) == 0
    published.clear()
    # a continuation is still due while its turn starts (`RETRY_STARTS`)
    situation.hub.clock.advance(20 * 60 + (work.RETRY_STARTS.total_seconds() if retried else 0))
    with caplog.at_level(logging.WARNING, logger="agent_hub.operations"):
        assert operation_jobs.settle_lagging(context) == 1
    assert operation_jobs.LAGGING_METRIC not in caplog.text
    assert situation.kind(task) == (("needs_decision", "model_refused") if retried else ("done", "idle"))
    assert situation.desk.rows("SELECT waits FROM hub.task WHERE id = %s", task) == [([],)]
    assert [data["task_id"] for _, data in attention_frames(published)] == [task]
    assert operation_jobs.settle_lagging(context) == 0


@pytest.mark.parametrize("stored", sorted(BEFORE_4759))
def test_recheck_derives_a_record_of_before_adr_4759_once(situation: Situation, stored: tuple[str, str]) -> None:
    task, session = situation.working()
    situation.step(session, "idle")
    situation.desk.execute(
        "UPDATE hub.task_attention SET category = %s, reason = %s WHERE task_id = %s", stored[0], stored[1], task
    )
    context = situation.hub.app.state.hub
    assert jobs.recheck(context) == 1
    assert situation.kind(task) == ("done", "idle")
    assert jobs.recheck(context) == 0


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
    assert situation.kind(waiting) == ("pending", "queued")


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
        assert situation.kind(waiting) == ("pending", "queued")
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
