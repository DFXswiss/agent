"""U-HUB-scheduler (timing, ADR-1191, ADR-2431): the job `scheduler.reschedule` creates the attempts after a model
credential that no path created (`model_retry.catch_up`) with every statement within 100 ms, at a volume of history.

The scene: `TASKS` tasks of one owner whose newest main session failed for want of model access before the owner
stored a model credential (the credential written as data, so no path created their attempts), each with `HISTORY`
older main sessions, half of them failed for want of model access as well (an entry of the partial index
`session_model_access_failed` followed by a newer main session, which the read probes and passes over), the other half
failed otherwise. Each run of the job reads at most `model_retry.CATCH_UP_BATCH` due tasks; the job runs until every
task is continued and placed. Judged: every statement of the job (owner `job scheduler.reschedule`, a fresh
`timing.TIMINGS`) and every run of the read `CATCH_UP_SQL` alone, each below 100 ms, strict, no percentile. The volume
is chosen, not read from production: production records how often a task fails for want of model access, not this
history."""

from __future__ import annotations

import time
from typing import Any

import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.db.arrays import uuid_array
from agent_hub.http import timing
from agent_hub.scheduler import jobs
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.sessions import model_retry
from tests.platform.hub.models.test_admin_private_access_timing import BOUND
from tests.platform.hub.scheduler.test_after_answer_timing import ROOM
from tests.platform.hub.tasks.support import Desk

pytestmark = pytest.mark.timing

TASKS = 60
"""Due tasks of one owner: three runs of the job at `CATCH_UP_BATCH` 20."""
HISTORY = 100
"""Older main sessions per task: 6,000 in all, 3,000 of them entries of the partial index that are no longer due."""
READS = 20
"""Runs of the read alone, over the whole volume (nothing continued yet)."""
OWNER = "job scheduler.reschedule"
"""The owner of the job's statements (`agent_hub.jobs`)."""


@pytest.fixture
def statements(monkeypatch: pytest.MonkeyPatch) -> timing.Timings:
    """A fresh measure of the hub's statements, so only those of this test count."""
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    monkeypatch.setattr(model_retry._Cursor, "last", model_retry._FIRST)
    return found


def _scene(desk: Desk) -> list[tuple[str, str]]:
    """The tasks of the module docstring, their newest main sessions failed `model_access_unavailable`, the owner's
    credential stored after them."""
    desk.online(desk.scene.device, ROOM)
    desk.offline(desk.scene.other_device)
    started = [desk.started() for _ in range(TASKS)]
    sessions = [session for _, session in started]
    for _task, session in started:
        desk.walk(session, "vm_assigning")
    desk.online(desk.scene.other_device, ROOM)
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, state_reason,"
        " agent_kind, created_at, ended_at) SELECT gen_random_uuid(), s.task_id, s.org_id, s.wg_id, s.owner_id,"
        " s.device_id, 0, 'failed', CASE WHEN n %% 2 = 0 THEN %s ELSE 'agent_exited' END, s.agent_kind,"
        " s.created_at - make_interval(secs => n), s.created_at - make_interval(secs => n)"
        " FROM hub.session s CROSS JOIN generate_series(1, %s) n WHERE s.id = ANY(%s::uuid[])",
        model_retry.REASON,
        HISTORY,
        uuid_array(sessions),
    )
    desk.execute(
        "UPDATE hub.session SET state = 'failed', state_reason = %s WHERE id = ANY(%s::uuid[])",
        model_retry.REASON,
        uuid_array(sessions),
    )
    desk.execute(
        "UPDATE hub.task SET state = 'failed', state_reason = %s WHERE id = ANY(%s::uuid[])",
        model_retry.REASON,
        [task for task, _ in started],
    )
    at = desk.hub.clock.advance(1)
    desk.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,"
        " is_primary) VALUES (%s, %s, 'claude_subscription', 1, 1, '{}', %s, %s, %s, %s, true)",
        uuid7(),
        desk.scene.writer.id,
        b"ct",
        b"s" * 64,
        at,
        at,
    )
    desk.execute("ANALYZE hub.session")
    return started


def _continued(desk: Desk, tasks: list[str]) -> int:
    [(count,)] = desk.rows(
        "SELECT count(*) FROM hub.session s JOIN hub.session_transition t ON t.session_id = s.id AND t.seq = 1"
        " WHERE s.task_id = ANY(%s::uuid[]) AND t.reason = %s AND s.device_id IS NOT NULL",
        tasks,
        model_retry.REASON,
    )
    return int(count)


@pytest.mark.timeout(900)
def test_the_catch_up_of_the_job_stays_within_100_ms_per_statement(desk: Desk, statements: timing.Timings) -> None:
    started = _scene(desk)
    tasks = [task for task, _ in started]
    [(entries,)] = desk.rows(
        "SELECT count(*) FROM hub.session WHERE depth = 0 AND state = 'failed' AND state_reason = %s",
        model_retry.REASON,
    )
    assert entries == TASKS * (HISTORY // 2 + 1)
    reads: list[float] = []
    with desk.hub.pool.connection() as connection:
        for _ in range(READS):
            begun = time.perf_counter()
            found = connection.execute(
                model_retry.CATCH_UP_SQL, (model_retry._FIRST, model_retry.CATCH_UP_BATCH)
            ).fetchall()
            reads.append(time.perf_counter() - begun)
            assert len(found) == model_retry.CATCH_UP_BATCH
    context: Any = desk.hub.app.state.hub
    sweep = timing.owned("job", "scheduler.reschedule", jobs.sweep)
    runs = 0
    while _continued(desk, tasks) < TASKS:
        runs += 1
        assert runs <= TASKS // model_retry.CATCH_UP_BATCH + 1
        sweep(context)
        scheduler_signals.wait()
    job = [item for item in statements.snapshot().statements if item.owner == OWNER]
    read = [item for item in job if "hub.session s JOIN hub.task t" in item.shape.text]
    largest = max(item.largest for item in job)
    print(
        f"ADR-2431 catch_up: {entries} index entries, {TASKS} due tasks, {HISTORY} older sessions each;"
        f" the read alone slowest {max(reads) * 1000:.1f} ms of {READS} (every run ms"
        f" {', '.join(f'{value * 1000:.1f}' for value in reads)}); {runs} runs of the job, {sum(i.count for i in job)}"
        f" statements, largest {largest * 1000:.1f} ms, the read in the job largest"
        f" {max(item.largest for item in read) * 1000:.1f} ms"
    )
    assert read, "the job did not read the due tasks"
    assert max(reads) < BOUND
    over = [(item.shape.text, round(item.largest * 1000, 1)) for item in job if item.largest >= BOUND]
    assert over == []
    assert model_retry.catch_up(context) == 0
