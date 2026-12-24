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
- `REFUSED` tasks of the owner that failed for want of model access before the real ones, each newest main session
  stopped by a person, so the rules refuse every attempt (`retry.planned`): an owner with many due tasks, all of them
  read and passed over by the worker and the job (finding 1 of Review 1 at 30a48f7);
- `TASKS` real tasks of the owner whose newest main session failed for want of model access, each with `HISTORY` older
  failed main sessions, and the owner's model credential stored after them.

Measured, each strict below 100 ms, no percentile:

1. the write's read alone, `READS` times over the owner's history;
2. `READS` runs of the job with nothing due (no open mark): every statement of the job (owner `job
   scheduler.reschedule`, a fresh `timing.TIMINGS`), and the job's read of the marks alone;
3. a credential write's mark due for the owner (written as the write writes it, the worker never ran): the read of the
   owner's due tasks (`DUE_SQL`, at most `RETRY_BATCH + 1` rows) alone from the mark's cursor at the start and in the
   middle of the `REFUSED`; then the job runs once and its pass queues the rest on the scheduler's worker, which runs
   one bounded pass after the other until every task is continued or refused and the real ones are placed: every
   statement of the job and of the worker (`signal scheduler`), and the statements of each pass (`continue_later`),
   counted under its own thread's owner, bounded by `PASS_STATEMENTS` whatever the owner's due tasks; the number of
   passes is the due tasks over `RETRY_BATCH`.
"""

from __future__ import annotations

import threading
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
REFUSED = 20_000
"""Due tasks of the owner whose attempts the rules refuse, older than the `TASKS`."""
READS = 20
"""Runs of each read alone, and of the job with nothing due."""
OWNER = "job scheduler.reschedule"
"""The owner of the job's statements (`agent_hub.jobs`)."""
WORKER = "signal scheduler"
"""The owner of the statements of the scheduler's worker (`agent_hub.scheduler.signals`)."""
PASS_STATEMENTS = 3_000
"""The most statements one pass of `continue_later` may run: `RETRY_BATCH` attempts of at most 150 statements each,
however many tasks of the owner are due (one pass over all `REFUSED` would run more than 100,000)."""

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
    # the owner's tasks that failed for want of model access before the due ones, each newest main session stopped by
    # a person (`session.control` `stop`): every attempt the rules refuse (`retry.planned`)
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, state_reason, created_at, state_at, last_activity_at)"
    " SELECT md5('mr-t' || g)::uuid, %(org)s, %(wg)s, %(owner)s, 'failed', 'model_access_unavailable',"
    " %(at)s - make_interval(secs => g), %(at)s - make_interval(secs => g), %(at)s"
    " FROM generate_series(1, %(refused)s) g",
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, state_reason, created_at, ended_at)"
    " SELECT md5('mr-s' || g)::uuid, md5('mr-t' || g)::uuid, %(org)s, %(wg)s, %(owner)s, 0, 'failed',"
    " 'model_access_unavailable', %(at)s - make_interval(secs => g), %(at)s - make_interval(secs => g)"
    " FROM generate_series(1, %(refused)s) g",
    "INSERT INTO hub.audit (seq, at, actor_id, actor_kind, action, result, org_id, wg_id, task_id, session_id,"
    " target_kind, target_id, detail, prev_hash, hash)"
    " SELECT %(audits)s::bigint + g, date_trunc('milliseconds', %(at)s::timestamptz), %(owner)s, 'user',"
    " 'session.control', 'ok', %(org)s, %(wg)s, md5('mr-t' || g)::uuid, md5('mr-s' || g)::uuid, 'session',"
    " md5('mr-s' || g)::uuid::text, '{\"action\": \"stop\"}'::jsonb, md5('mr-p' || g) || md5('mr-q' || g),"
    " md5('mr-h' || g) || md5('mr-j' || g) FROM generate_series(1, %(refused)s) g",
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
        head = admin.execute("SELECT coalesce(max(seq), 0) FROM hub.audit").fetchone()
        assert head is not None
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
                    "refused": REFUSED,
                    "audits": int(head[0]),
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
    quiet(database, "hub.task", "hub.session", "hub.model_retry_due", "hub.credential", "hub.audit")
    return started


def _continued(desk: Desk, tasks: list[str]) -> int:
    [(count,)] = desk.rows(
        "SELECT count(*) FROM hub.session s JOIN hub.session_transition t ON t.session_id = s.id AND t.seq = 1"
        " WHERE s.task_id = ANY(%s::uuid[]) AND t.reason = %s AND s.device_id IS NOT NULL",
        tasks,
        model_retry.REASON,
    )
    return int(count)


def _refused(desk: Desk, count: int, below: int = REFUSED + 1) -> set[str]:
    """The `count` oldest tasks of the `REFUSED` newer than the one numbered `below` (`md5('mr-t' || g)`, older at a
    higher `g`)."""
    return {
        str(task)
        for (task,) in desk.rows(
            "SELECT md5('mr-t' || g)::uuid FROM generate_series(%s::int, %s::int) g", below - count, below - 1
        )
    }


def _passes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int]]:
    """Each pass of `continue_later` from now on, as `(owner, statements)`: the owner of its thread (the scheduler's
    worker or the job) and the statements it ran there, from the measure of the test (`timing.TIMINGS`)."""
    found: list[tuple[str, int]] = []
    real = model_retry.continue_later

    def counted() -> tuple[str, int]:
        owner = WORKER if threading.current_thread().name.startswith("scheduler") else OWNER
        return owner, sum(item.count for item in timing.TIMINGS.snapshot().statements if item.owner == owner)

    def one_pass(context: Any, owner: UUID) -> int:
        name, before = counted()
        created = real(context, owner)
        found.append((name, counted()[1] - before))
        return created

    monkeypatch.setattr(model_retry, "continue_later", one_pass)
    return found


def _volume(desk: Desk, owner: str) -> tuple[int, int, int, int]:
    """The scene as the test reads it: the owner's tasks, the tasks that failed for want of model access, such main
    sessions and the done marks, each asserted against the module docstring."""
    [(owned,)] = desk.rows("SELECT count(*) FROM hub.task WHERE owner_id = %s", owner)
    [(entries,)] = desk.rows(
        "SELECT count(*) FROM hub.task WHERE state = 'failed' AND state_reason = %s", model_retry.REASON
    )
    [(failed_sessions,)] = desk.rows(
        "SELECT count(*) FROM hub.session WHERE depth = 0 AND state = 'failed' AND state_reason = %s",
        model_retry.REASON,
    )
    [(done,)] = desk.rows("SELECT count(*) FROM hub.model_retry_due WHERE done_at IS NOT NULL")
    assert owned == TASKS + OWNER_TASKS + REFUSED
    assert entries == TASKS + HISTORIC + REFUSED
    assert done == DONE_MARKS
    return int(owned), int(entries), int(failed_sessions), int(done)


def _due_reads(desk: Desk, owner: str) -> tuple[list[float], list[float]]:
    """The read of the owner's due tasks (`DUE_SQL`) alone, `READS` times with the mark's cursor at the start and in the
    middle of the `REFUSED`, each reading exactly its limit; the cursor at the start again afterwards."""
    limit = model_retry.RETRY_BATCH + 1
    params = (owner, owner, owner, limit)
    start, found = _timed(desk, model_retry.DUE_SQL, params)
    assert len(found) == limit
    assert {str(task) for task, *_rest in found} == _refused(desk, limit)
    middle = REFUSED // 2
    desk.execute(
        "UPDATE hub.model_retry_due SET (after_at, after_id) = (SELECT state_at, id FROM hub.task WHERE id ="
        " md5('mr-t' || %s::text)::uuid) WHERE owner_id = %s",
        str(middle),
        owner,
    )
    halfway, found = _timed(desk, model_retry.DUE_SQL, params)
    assert {str(task) for task, *_rest in found} == _refused(desk, limit, middle)
    desk.execute("UPDATE hub.model_retry_due SET after_at = DEFAULT, after_id = DEFAULT WHERE owner_id = %s", owner)
    return start, halfway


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


@pytest.mark.timeout(2400)
def test_the_reads_after_a_credential_stay_within_100_ms(
    desk: Desk, migrated_db: HubDatabase, statements: timing.Timings, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = _scene(desk, migrated_db)
    tasks = [task for task, _ in started]
    owner = desk.scene.writer.id
    owned, entries, failed_sessions, done = _volume(desk, owner)

    # 1. the credential write's read of the owner's failed tasks: at most `IN_REQUEST + 1` rows, from the index
    write_reads, found = _timed(desk, model_retry.FAILED_SQL, (owner, model_retry.IN_REQUEST + 1))
    assert len(found) == model_retry.IN_REQUEST + 1
    # the oldest failures first: tasks of the `REFUSED`
    assert {str(task) for task, _session in found} <= _refused(desk, model_retry.IN_REQUEST + 1)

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
    limit = model_retry.RETRY_BATCH + 1
    due_reads, middle_reads = _due_reads(desk, owner)
    passes = _passes(monkeypatch)
    begun = time.perf_counter()
    runs = 0
    while _continued(desk, tasks) < TASKS:
        runs += 1
        assert runs <= 1
        sweep(context)
        scheduler_signals.wait()
    drained = time.perf_counter() - begun
    # every statement of the job in both parts (the measure accumulates) and of the worker's passes and placements
    measured = statements.snapshot().statements
    job = [item for item in measured if item.owner == OWNER]
    worker = [item for item in measured if item.owner == WORKER]
    [(still_open,)] = desk.rows("SELECT count(*) FROM hub.model_retry_due WHERE done_at IS NULL")
    largest_idle = max(item.largest for item in idle)
    largest = max(item.largest for item in job)
    heaviest = max(job, key=lambda item: item.largest)
    largest_worker = max(item.largest for item in worker)
    heaviest_worker = max(worker, key=lambda item: item.largest)
    per_pass = sorted(count for _owner, count in passes)
    print(
        f"ADR-2431 model_retry: owner {owned} tasks, {entries} tasks failed for want of model access"
        f" ({failed_sessions} such main sessions), {done} done marks;"
        f" the write's read (FAILED_SQL, limit {model_retry.IN_REQUEST + 1}) slowest {max(write_reads) * 1000:.1f} ms"
        f" of {READS} ({_ms(write_reads)});"
        f" nothing due: the job's read of the marks alone slowest {max(mark_reads) * 1000:.1f} ms ({_ms(mark_reads)}),"
        f" {READS} runs of the job, {sum(i.count for i in idle)} statements, largest {largest_idle * 1000:.1f} ms;"
        f" a mark due for {REFUSED + TASKS} tasks ({REFUSED} refused by the rules):"
        f" the read of the owner's due tasks (DUE_SQL, limit {limit}) from the start slowest"
        f" {max(due_reads) * 1000:.1f} ms ({_ms(due_reads)}), from the middle slowest {max(middle_reads) * 1000:.1f} ms"
        f" ({_ms(middle_reads)}); {runs} run of the job and {len(passes)} passes"
        f" ({sum(1 for name, _count in passes if name == OWNER)} of the job, the rest on the worker) in"
        f" {drained:.1f} s continued and placed {TASKS} tasks; statements per pass largest {per_pass[-1]}, median"
        f" {per_pass[len(per_pass) // 2]}; all job statements {sum(i.count for i in job)}, largest"
        f" {largest * 1000:.1f} ms ({heaviest.shape.text[:160]}); all worker statements"
        f" {sum(i.count for i in worker)}, largest {largest_worker * 1000:.1f} ms"
        f" ({heaviest_worker.shape.text[:160]})"
    )
    assert still_open == 0
    assert len(passes) == -(-(REFUSED + TASKS) // model_retry.RETRY_BATCH)
    assert per_pass[-1] <= PASS_STATEMENTS
    assert max(write_reads) < BOUND
    assert max(mark_reads) < BOUND
    assert max(due_reads) < BOUND
    assert max(middle_reads) < BOUND
    over = [(item.shape.text, round(item.largest * 1000, 1)) for item in job + worker if item.largest >= BOUND]
    assert over == []
    assert model_retry.catch_up(context) == 0
