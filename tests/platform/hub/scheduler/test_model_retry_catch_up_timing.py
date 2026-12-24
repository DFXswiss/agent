"""U-HUB-scheduler (timing, ADR-1191, ADR-2431): the reads of the attempts after a model credential stay within 100 ms
per statement whatever the history: the credential write's read of the owner's failed tasks (`model_retry.FAILED_SQL`,
at most `IN_REQUEST + 1` rows), and the job `scheduler.reschedule` (`model_retry.catch_up`) when nothing is due and when
a write's mark is due.

The scene, chosen, not read from production (production records how often a task fails for want of model access, not
this history):

- `OWNER_TASKS` further tasks of the owner, idle or closed (the owner's history the write's read must not go through);
- `HISTORIC` tasks of `HISTORIC_OWNERS` other owners that failed for want of model access and stayed failed, each with
  a failed main session (entries of the partial index `task_model_access_failed` of other owners);
- `DONE_MARKS` done marks of other owners in `hub.model_retry_due` (credential writes whose tasks were continued);
- `TASKS` real tasks of the owner whose newest main session failed for want of model access, each with `HISTORY` older
  failed main sessions, and the owner's model credential stored after them.

Measured, each strict below 100 ms, no percentile:

1. the write's read alone, `READS` times over the owner's history;
2. `READS` runs of the job with nothing due (no open mark): every statement of the job (owner `job
   scheduler.reschedule`, a fresh `timing.TIMINGS`), and the job's read of the marks alone;
3. a credential write's mark due for the owner (written as the write writes it, the worker never ran): the job runs
   until every task is continued and placed, every statement of the job.
"""

from __future__ import annotations

import time
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.db.arrays import uuid_array
from agent_hub.http import timing
from agent_hub.scheduler import jobs
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.sessions import model_retry
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.test_admin_private_access_timing import BOUND
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_after_answer_timing import ROOM
from tests.platform.hub.tasks.support import Desk

pytestmark = pytest.mark.timing

TASKS = 60
"""Due tasks of the owner, continued by one run of the job once its mark is due."""
HISTORY = 100
"""Older failed main sessions per due task: 6,000 in all, half of them failed for want of model access."""
OWNER_TASKS = 20_000
"""Further tasks of the owner, idle or closed."""
HISTORIC = 20_000
"""Tasks of other owners that failed for want of model access and stayed failed, one failed main session each."""
HISTORIC_OWNERS = 2_000
DONE_MARKS = 10_000
"""Done marks of other owners."""
READS = 20
"""Runs of each read alone, and of the job with nothing due."""
OWNER = "job scheduler.reschedule"
"""The owner of the job's statements (`agent_hub.jobs`)."""

_HISTORY_SEED = (
    # the owner's further tasks
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, closed_at)"
    " SELECT gen_random_uuid(), %(org)s, %(wg)s, %(owner)s, (ARRAY['idle', 'closed'])[1 + g %% 2],"
    " %(at)s - make_interval(secs => g), %(at)s - make_interval(secs => g), %(at)s,"
    " CASE WHEN g %% 2 = 1 THEN %(at)s END FROM generate_series(1, %(owner_tasks)s) g",
    # the other owners' tasks that failed for want of model access, and their failed main sessions
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, state_reason, created_at, state_at, last_activity_at)"
    " SELECT md5('mf-t' || g)::uuid, %(org)s, %(wg)s, md5('mf-o' || (g %% %(historic_owners)s))::uuid, 'failed',"
    " 'model_access_unavailable', %(at)s - make_interval(secs => g), %(at)s - make_interval(secs => g), %(at)s"
    " FROM generate_series(1, %(historic)s) g",
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, state_reason, created_at, ended_at)"
    " SELECT md5('mf-s' || g)::uuid, md5('mf-t' || g)::uuid, %(org)s, %(wg)s,"
    " md5('mf-o' || (g %% %(historic_owners)s))::uuid, 0, 'failed', 'model_access_unavailable',"
    " %(at)s - make_interval(secs => g), %(at)s - make_interval(secs => g) FROM generate_series(1, %(historic)s) g",
    # the done marks of other owners
    "INSERT INTO hub.model_retry_due (owner_id, written_at, done_at, writes)"
    " SELECT md5('mf-m' || g)::uuid, %(at)s - make_interval(secs => g), %(at)s, 1"
    " FROM generate_series(1, %(done_marks)s) g",
)


@pytest.fixture
def statements(monkeypatch: pytest.MonkeyPatch) -> timing.Timings:
    """A fresh measure of the hub's statements, so only those of this test count."""
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    monkeypatch.setattr(model_retry._Cursor, "last", model_retry._FIRST)
    return found


def _scene(desk: Desk, database: HubDatabase) -> list[tuple[str, str]]:
    """The scene of the module docstring; the owner's model credential is stored after the due tasks failed, as data,
    so no path continued them and no mark is open yet."""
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
    at = desk.hub.clock.advance(1)
    desk.execute(
        "UPDATE hub.task SET state = 'failed', state_reason = %s, state_at = %s WHERE id = ANY(%s::uuid[])",
        model_retry.REASON,
        at,
        [task for task, _ in started],
    )
    [(org, wg)] = desk.rows("SELECT org_id, wg_id FROM hub.task WHERE id = %s", started[0][0])
    # the history as the test server's superuser, outside the hub's measure, then a quiet database
    with database.admin() as admin:
        for statement in _HISTORY_SEED:
            admin.execute(
                statement,
                {
                    "org": org,
                    "wg": wg,
                    "owner": UUID(desk.scene.writer.id),
                    "at": at,
                    "owner_tasks": OWNER_TASKS,
                    "historic": HISTORIC,
                    "historic_owners": HISTORIC_OWNERS,
                    "done_marks": DONE_MARKS,
                },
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
    quiet(database, "hub.task", "hub.session", "hub.model_retry_due", "hub.credential")
    return started


def _continued(desk: Desk, tasks: list[str]) -> int:
    [(count,)] = desk.rows(
        "SELECT count(*) FROM hub.session s JOIN hub.session_transition t ON t.session_id = s.id AND t.seq = 1"
        " WHERE s.task_id = ANY(%s::uuid[]) AND t.reason = %s AND s.device_id IS NOT NULL",
        tasks,
        model_retry.REASON,
    )
    return int(count)


def _timed(desk: Desk, statement: str, params: tuple[Any, ...]) -> tuple[list[float], list[Any]]:
    reads: list[float] = []
    found: list[Any] = []
    with desk.hub.pool.connection() as connection:
        for _ in range(READS):
            begun = time.perf_counter()
            found = connection.execute(statement, params).fetchall()
            reads.append(time.perf_counter() - begun)
    return reads, found


def _ms(values: list[float]) -> str:
    return ", ".join(f"{value * 1000:.1f}" for value in values)


@pytest.mark.timeout(900)
def test_the_reads_after_a_credential_stay_within_100_ms(
    desk: Desk, migrated_db: HubDatabase, statements: timing.Timings
) -> None:
    started = _scene(desk, migrated_db)
    tasks = [task for task, _ in started]
    owner = desk.scene.writer.id
    [(owned,)] = desk.rows("SELECT count(*) FROM hub.task WHERE owner_id = %s", owner)
    [(entries,)] = desk.rows(
        "SELECT count(*) FROM hub.task WHERE state = 'failed' AND state_reason = %s", model_retry.REASON
    )
    [(failed_sessions,)] = desk.rows(
        "SELECT count(*) FROM hub.session WHERE depth = 0 AND state = 'failed' AND state_reason = %s",
        model_retry.REASON,
    )
    [(done,)] = desk.rows("SELECT count(*) FROM hub.model_retry_due WHERE done_at IS NOT NULL")
    assert owned == TASKS + OWNER_TASKS
    assert entries == TASKS + HISTORIC
    assert done == DONE_MARKS

    # 1. the credential write's read of the owner's failed tasks: at most `IN_REQUEST + 1` rows, from the index
    write_reads, found = _timed(desk, model_retry.FAILED_SQL, (owner, model_retry.IN_REQUEST + 1))
    assert len(found) == model_retry.IN_REQUEST + 1
    assert {str(task) for task, _session in found} <= set(tasks)

    # 2. the job with nothing due: no open mark
    context: Any = desk.hub.app.state.hub
    sweep = timing.owned("job", "scheduler.reschedule", jobs.sweep)
    mark_reads, found = _timed(desk, model_retry.CATCH_UP_SQL, (model_retry._FIRST, model_retry.CATCH_UP_BATCH))
    assert found == []
    for _ in range(READS):
        sweep(context)
        scheduler_signals.wait()
    idle = [item for item in statements.snapshot().statements if item.owner == OWNER]
    assert _continued(desk, tasks) == 0

    # 3. a credential write's mark due (the worker never ran): the job continues the owner's tasks and places them
    at = desk.hub.clock.advance(1)
    desk.execute("INSERT INTO hub.model_retry_due (owner_id, written_at) VALUES (%s, %s)", owner, at)
    due_reads, found = _timed(desk, model_retry.DUE_SQL, (owner, at))
    assert len(found) == TASKS
    runs = 0
    while _continued(desk, tasks) < TASKS:
        runs += 1
        assert runs <= 2
        sweep(context)
        scheduler_signals.wait()
    # every statement of the job in both parts (the measure accumulates)
    job = [item for item in statements.snapshot().statements if item.owner == OWNER]
    [(still_open,)] = desk.rows("SELECT count(*) FROM hub.model_retry_due WHERE done_at IS NULL")
    largest_idle = max(item.largest for item in idle)
    largest = max(item.largest for item in job)
    heaviest = max(job, key=lambda item: item.largest)
    print(
        f"ADR-2431 model_retry: owner {owned} tasks, {entries} tasks failed for want of model access"
        f" ({failed_sessions} such main sessions), {done} done marks;"
        f" the write's read (FAILED_SQL, limit {model_retry.IN_REQUEST + 1}) slowest {max(write_reads) * 1000:.1f} ms"
        f" of {READS} ({_ms(write_reads)});"
        f" nothing due: the job's read of the marks alone slowest {max(mark_reads) * 1000:.1f} ms ({_ms(mark_reads)}),"
        f" {READS} runs of the job, {sum(i.count for i in idle)} statements, largest {largest_idle * 1000:.1f} ms;"
        f" a mark due: the read of the owner's due tasks (DUE_SQL) slowest {max(due_reads) * 1000:.1f} ms"
        f" ({_ms(due_reads)}), {runs} run(s) of the job continued and placed {TASKS} tasks, all job statements"
        f" {sum(i.count for i in job)}, largest {largest * 1000:.1f} ms ({heaviest.shape.text[:160]})"
    )
    assert still_open == 0
    assert max(write_reads) < BOUND
    assert max(mark_reads) < BOUND
    assert max(due_reads) < BOUND
    over = [(item.shape.text, round(item.largest * 1000, 1)) for item in job if item.largest >= BOUND]
    assert over == []
    assert model_retry.catch_up(context) == 0
