"""U-HUB-operations (ADR-1191 sections 2 and 4): the audit lookup of a repeated registration
(`agent_hub.operations.register.REPLAY_AUDIT`, #2328) answers as before and reads its index in its generic plan. The
tests marked `timing` hold it below the maximum in every execution beside a long audit history of the operation's task,
and so the repetition through `POST /v1/device/operations`.

Before #2328 the lookup read `WHERE task_id = %s AND target_kind = 'operation' AND target_id = %s ORDER BY seq LIMIT
1`: no index held the operation, so the plan walked `audit_task` (task, seq) from the task's oldest row and filtered
row by row, through the whole history when the operation is the task's newest. Now an inner select of its own names the
organization and the operation, the key of the indexes of a target (`INDEXES`): it reads the few rows of one operation.

The scene: one task with `HISTORY` audit rows of other operations (`PLAN_HISTORY` in the test of every run, which
judges the answers and the plan and no time, ADR-3753), a second task of the same organization as long, and
the looked-up operation's rows after them, the newest of the task (the far end of the old walk). The statement runs
`EXECUTIONS` times on one connection with the hub's defaults and as often with `plan_cache_mode = force_generic_plan`
(`_timed` of `test_rare_audit_plan_timing`, whose history size, plans and bound this test takes); every execution is
timed from the call to the last row and must stay below `BOUND_MS` in the measurement - no average, percentile or
repetition excuses one.
The generic plan must enter one of these indexes by the organization and the operation, with no sequential scan of
`hub.audit`. The registration test repeats `TRIES` registrations of the task beside the same history and times each
repetition."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.operations import register
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet
from tests.platform.hub.tasks.test_rare_audit_plan_timing import BOUND_MS, HISTORY, _generic_plan, _timed

PLAN_HISTORY = 20_000
"""`HISTORY` in the test of every run: enough rows that the planner's choice is that of the long history."""
TRIES = 20
"""Repeated registrations, each timed on its own."""
INDEXES = ("audit_org_target_ranges", "audit_org_target_action_newest")
"""Both begin with the organization and the target; the few rows of an operation cost the same in either."""
BEFORE = (
    "SELECT detail->>'local_check', detail->>'review_record', detail->>'task_todo', detail->>'task_todo_refused',"
    " detail->>'review_ended'"
    " FROM hub.audit WHERE task_id = %s AND target_kind = 'operation' AND target_id = %s ORDER BY seq LIMIT 1"
)
"""The lookup before #2328, which the new one must answer alike."""

_SEED = """
INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, task_id, target_kind, target_id, detail, prev_hash,
  hash)
SELECT s.base + k, date_trunc('milliseconds', now() - make_interval(secs => %(n)s - k)), 'hub',
  CASE WHEN k = 1 THEN 'operation.rejected' ELSE 'operation.transition' END, 'ok',
  %(org)s::uuid, %(task)s::uuid, 'operation', coalesce(%(target)s, %(task)s || '-' || (k / 4)),
  CASE WHEN k = 1 THEN jsonb_build_object('local_check', %(check)s::text) ELSE '{}'::jsonb END,
  md5(%(task)s || 'p' || k || '-' || s.base) || md5(%(task)s || 'q' || k || '-' || s.base),
  md5(%(task)s || 'h' || k || '-' || s.base) || md5(%(task)s || 'j' || k || '-' || s.base)
FROM (SELECT coalesce(max(seq), 1) AS base FROM hub.audit) s, generate_series(1, %(n)s) k
"""
"""`n` audit rows of one task, oldest first: of `target` when it is given, else of other operations, four rows each;
the oldest row is that of the decision and keeps `check` as its `local_check`, as the audit row of a registration does.
The hashes name `k` and the base apart (`-`), so no two seeds of one task share one."""


def _publish(text: str) -> None:
    """Print `text` and append it to the job summary of a GitHub Actions run (`timing_links.job_summary`),
    where pytest's capture keeps no print of a passing test: the figures A3 records come from there."""
    print(f"\n{text}")
    job_summary(text)


def _seed(database: HubDatabase, org: str, task: str, history: int) -> None:
    """The long history of `task` and of a second task of `org`, `history` audit rows each (module docstring)."""
    with database.admin() as admin:
        for owner in (task, str(uuid7())):
            admin.execute(_SEED, {"org": org, "task": owner, "n": history, "target": None, "check": "passed"})


def _vacuumed(database: HubDatabase) -> None:
    """The statistics and the visibility map the plans need, for the test of every run: the part of `quiet` that waits
    for nothing. How long an autovacuum worker runs says nothing about a plan."""
    with database.admin() as admin:
        admin.execute("VACUUM (ANALYZE, PARALLEL 0) hub.audit")


def _lookups(database: HubDatabase, history: int, settle: Callable[[], None]) -> list[tuple[str, str, float]]:
    """Every lookup beside `history` audit rows per task, which `settle` gives their statistics, its answers and its
    generic plan checked; returns the executions at or over `BOUND_MS`, which only the measurement judges (ADR-3753)."""
    org, task = str(uuid7()), str(uuid7())
    operation, missing = str(uuid7()), str(uuid7())
    _seed(database, org, task, history)
    with database.admin() as admin:  # the operation's own rows, the task's newest
        admin.execute(_SEED, {"org": org, "task": task, "n": 3, "target": operation, "check": "rejected"})
    settle()
    over: list[tuple[str, str, float]] = []
    for mode in ("auto", "force_generic_plan"):
        with database.connect(database.writer_role, autocommit=True) as connection:
            connection.execute(f"SET plan_cache_mode = {mode}")
            cases: tuple[tuple[str, str, list[tuple[Any, ...]]], ...] = (
                ("operation", operation, [("rejected", *[None] * 11)]),
                ("missing", missing, []),
            )
            for name, target, expected in cases:
                took, rows = _timed(connection, register.REPLAY_AUDIT, (org, target, task))
                assert rows == expected, (name, rows)
                # the lookup before #2328 names no `local_ci_record`, `notice_record` or `release_record`: its first
                # four columns and its last, `review_ended`, are the first four and the eighth of the new one, whose
                # last four (`review_records.NOTES`, ADR-4405) it does not name either
                before = [(*row[:4], row[7]) for row in expected]
                assert connection.execute(BEFORE, (task, target)).fetchall() == before, name
                over += [(mode, name, round(value, 1)) for value in took if value >= BOUND_MS]
                _publish(f"ADR-1191 replay audit {mode} {name}: every execution ms {[round(v, 1) for v in took]}")
            if mode == "force_generic_plan":
                plan = _generic_plan(connection, register.REPLAY_AUDIT)
    _publish(f"ADR-1191 replay audit generic plan:\n```\n{plan}\n```")
    assert any(f"{index} " in plan for index in INDEXES), plan
    # both columns are the key the plan enters by; as a `Filter` they would be judged row by row along the index
    [entered] = [line for line in plan.splitlines() if "Index Cond: " in line]
    assert "(org_id = $1)" in entered, plan
    assert "(target_id = $2)" in entered, plan
    assert "Seq Scan on audit" not in plan, plan
    return over


def test_the_replay_audit_lookup_answers_as_before_and_reads_its_index_in_its_generic_plan(
    migrated_db: HubDatabase,
) -> None:
    _lookups(migrated_db, PLAN_HISTORY, lambda: _vacuumed(migrated_db))


@pytest.mark.timing
def test_the_replay_audit_lookup_reads_its_index_within_the_bound_in_its_generic_plan(
    migrated_db: HubDatabase,
) -> None:
    over = _lookups(migrated_db, HISTORY, lambda: quiet(migrated_db, "hub.audit"))
    assert over == [], f"executions at or over {BOUND_MS} ms: {over}"


@pytest.mark.timing
def test_the_repetition_of_a_registration_answers_within_the_maximum_beside_a_long_task_history(
    ops: Ops, migrated_db: HubDatabase
) -> None:
    task, session = ops.session()
    org = str(ops.desk.rows("SELECT org_id::text FROM hub.task WHERE id = %s", task)[0][0])
    _seed(migrated_db, org, task, HISTORY)
    quiet(migrated_db, "hub.audit")
    bodies = [ops.request(session) for _ in range(TRIES)]
    for body in bodies:
        response = ops.register(body)
        assert response.status_code == 200, response.text
        assert response.json().get("replayed", False) is False
    took: list[float] = []
    for body in bodies:
        started = time.perf_counter()
        response = ops.register(body)
        took.append((time.perf_counter() - started) * 1000)
        assert response.status_code == 200, response.text
        assert response.json()["replayed"] is True
    _publish(f"ADR-1191 POST /v1/device/operations repetition: every call ms {[round(value, 1) for value in took]}")
    over = [round(value, 1) for value in took if value >= BOUND_MS]
    assert over == [], f"repetitions at or over {BOUND_MS} ms: {over}"
