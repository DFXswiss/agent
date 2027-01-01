"""U-HUB-tasks (ADR-1191 sections 2 and 4): the reads of a task's rare audit actions answer rightly and read their
index, also once PostgreSQL has switched them to a generic plan; the test marked `timing` holds every execution on one
connection below the maximum on a task with a long history.

Production 2026-12-19 (live commit 0ebd5e0): the newest model switch of `GET /v1/tasks/{task}`
(`agent_hub.tasks.read.model_switch`, statement 283a68a9c3df) took up to 1,961.9 ms, 89 executions over 100 ms in four
minutes; the restart check of the pr-watch (`agent_hub.contexts.watch._may_restart`, 6bb084a05aac) up to 989.6 ms. Both
walked `audit_task` (task, seq) and filtered the action row by row: the model switch named its action as a parameter,
which a generic plan cannot match to a partial index, and no index held `task.close` by task. A task without the
action - the common case - read its whole history.

The scene: one task with `HISTORY` audit rows of other actions (`PLAN_HISTORY` in the test of every run, which judges
the answers and the plans and no time, ADR-3753), a second task of the same size whose only model switch and closing
are its oldest rows (the rare event at the far end of the walk), and a third without any history. Every
audit row names one of `SESSIONS` sessions, some of them a `session.control`, and the other tables the plans read hold
`ROWS` tasks with a session each, their transitions, their owners' credentials and a watch row per link: over an empty
table the planner takes a sequential scan or an index as its statistics happen to be - autovacuum wrote them during the
seed or did not -, and of two indexes without a row any. Every seeded table is analyzed before the plans are read. Both
tests run each statement `EXECUTIONS` times on one connection with the hub's defaults and as often with `plan_cache_mode
= force_generic_plan` (`_reads`), and the generic plans must read `audit_task_rare`. In the test marked `timing` every
execution, timed from the call to the last row, must stay below `BOUND_MS` - no average, percentile or repetition
excuses one."""

from __future__ import annotations

import re
import time
from typing import Any

import psycopg
import pytest

from agent_hub.contexts import watch as hub_watch
from agent_hub.crypto.ids import uuid7
from agent_hub.http import maximum
from agent_hub.sessions import rows as session_rows
from agent_hub.tasks import read as task_read
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.quiet import quiet

HISTORY = 400_000
"""Audit rows of other actions per large task (production's longest task histories are of this order)."""
PLAN_HISTORY = 20_000
"""The same in the test of every run: enough rows that the planner's choice is that of the long history."""
SESSIONS = 1_000
"""The sessions the audit rows of a large task name."""
ROWS = 5_000
"""Tasks, sessions, credentials and watch rows of the scene, enough that an index beats the scan of the table."""
EXECUTIONS = 16
"""Executions per connection: the first five custom, from the sixth prepared on the server, then generic plans."""
BOUND_MS = maximum.DEFAULT_MS
CLOSE_SQL = "SELECT EXISTS (SELECT 1 FROM hub.audit a WHERE a.task_id = %s AND a.action = 'task.close' AND a.at >= %s)"
"""The audit part of `watch._RESTART_FACTS` for one task and session start, as the statement correlates it."""

_SEED = """
INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, task_id, session_id, target_kind, target_id, detail,
  prev_hash, hash)
SELECT s.base + row_number() OVER (), date_trunc('milliseconds', now() - make_interval(secs => %(n)s - k)), 'hub',
  CASE WHEN %(rare)s AND k = 1 THEN 'session.model_switched' WHEN %(rare)s AND k = 2 THEN 'task.close'
    WHEN k %% 500 = 3 THEN 'session.control'
    ELSE (ARRAY['event.append', 'session.transition', 'task.fields', 'pr.outcome'])[1 + k %% 4] END,
  'ok', %(org)s::uuid, %(task)s::uuid, md5(%(task)s || 's' || k %% %(sessions)s)::uuid, 'task', %(task)s,
  CASE WHEN %(rare)s AND k = 1 THEN jsonb_build_object('from_access', 'a', 'to_access', 'b', 'from_model', 'm1',
    'to_model', 'm2', 'cause', 'limit', 'until', NULL) ELSE '{}'::jsonb END,
  md5(%(task)s || 'p' || k || s.base) || md5(%(task)s || 'q' || k || s.base),
  md5(%(task)s || 'h' || k || s.base) || md5(%(task)s || 'j' || k || s.base)
FROM (SELECT coalesce(max(seq), 1) AS base FROM hub.audit) s, generate_series(1, %(n)s) k
"""
"""`n` audit rows of one task, oldest first; with `rare` its two oldest rows are a model switch and a closing."""

_SCENE = """
SET session_replication_role = replica;
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number, status,
  urgency, status_at, rank)
SELECT md5('task' || g)::uuid, %(org)s, md5('wg' || g %% 50)::uuid, md5('user' || g %% 500)::uuid, 'idle', now(), now(),
  now(), g, 'inProgress', 'normal', now(), lpad(g::text, 8, '0') || '1' FROM generate_series(1, %(rows)s) g;
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at, active_at)
SELECT md5('session' || t.number)::uuid, t.id, t.org_id, t.wg_id, t.owner_id, 0, 'idle', now(), now() FROM hub.task t;
INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)
SELECT s.id, n, (ARRAY['requested', 'working', 'idle'])[n], 'prompt', now(), now()
FROM hub.session s, generate_series(1, 3) n;
INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,
  is_primary, record_digest, address, address_epoch)
SELECT md5('credential' || g)::uuid, md5('user' || g)::uuid, 'claude_subscription', 1, 1, 'h', '\\x01',
  decode(repeat('01', 64), 'hex'), now(), now(), true, '\\x01', repeat('A', 496), 1
FROM generate_series(1, %(rows)s) g;
INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at)
SELECT md5('wg' || g %% 50)::uuid, 1, md5('tag' || g), 'clean', now(), now() FROM generate_series(1, %(rows)s) g;
SET session_replication_role = origin
"""
"""The rows beside the audit log that the facts of a start read (module docstring), written without the triggers."""
SEEDED = ("hub.audit", "hub.task", "hub.session", "hub.session_transition", "hub.credential", "hub.pr_link_watch")


def _seed(database: HubDatabase, history: int) -> tuple[str, str, str]:
    """The three tasks of the scene (module docstring), the first two with `history` audit rows: without the actions,
    with them at the oldest end, empty."""
    org = str(uuid7())
    missing, rare, empty = (str(uuid7()) for _ in range(3))
    with database.admin() as admin:
        for task, holds in ((missing, False), (rare, True)):
            admin.execute(_SEED, {"org": org, "task": task, "n": history, "rare": holds, "sessions": SESSIONS})
        for statement in _SCENE.split(";"):
            admin.execute(statement, {"org": org, "rows": ROWS} if "%" in statement else None)
    quiet(database, *SEEDED)
    return missing, rare, empty


def _timed(connection: psycopg.Connection[Any], sql: str, params: tuple[Any, ...]) -> tuple[list[float], list[Any]]:
    """The time in ms of each of `EXECUTIONS` executions of `sql`, each to its last row, and the rows of the last."""
    took, rows = [], []
    for _ in range(EXECUTIONS):
        started = time.perf_counter()
        rows = connection.execute(sql, params).fetchall()
        took.append((time.perf_counter() - started) * 1000)
    return took, rows


def _generic_plan(connection: psycopg.Connection[Any], sql: str, casts: dict[str, str] | None = None) -> str:
    """`EXPLAIN (GENERIC_PLAN)` of `sql` with its placeholders numbered: positional ones in their order, named ones by
    their first use, each named one with its cast of `casts` where the statement leaves its type open."""
    if "%(" in sql:
        names: dict[str, int] = {}

        def number(match: re.Match[str]) -> str:
            name = match.group(1)
            index = names.setdefault(name, len(names) + 1)
            cast = (casts or {}).get(name)
            return f"${index}" + (f"::{cast}" if cast else "")

        numbered = re.sub(r"%\((\w+)\)s", number, sql)
    else:
        first, *rest = sql.split("%s")
        numbered = first + "".join(f"${index}{part}" for index, part in enumerate(rest, start=1))
    explained = connection.execute(f"EXPLAIN (GENERIC_PLAN) {numbered}").fetchall()
    return "\n".join(row[0] for row in explained)


def _reads(database: HubDatabase, history: int) -> list[tuple[str, str, float]]:
    """Every read on the scene with `history` audit rows per large task, its answers and its generic plans checked;
    returns the executions at or over `BOUND_MS`, which only the measurement judges (ADR-3753)."""
    missing, rare, empty = _seed(database, history)
    start = "2000-01-01T00:00:00Z"
    over: list[tuple[str, str, float]] = []
    for mode in ("auto", "force_generic_plan"):
        with database.connect(database.writer_role, autocommit=True) as connection:
            connection.execute(f"SET plan_cache_mode = {mode}")
            for name, task in (("missing", missing), ("rare", rare), ("empty", empty)):
                took, rows = _timed(connection, task_read.MODEL_SWITCH_SQL, (task,))
                assert (len(rows) == 1) == (name == "rare"), (name, rows)
                over += [(f"model_switch {mode}", name, round(v, 1)) for v in took if v >= BOUND_MS]
                print(f"\nmodel_switch {mode} {name}:", [round(v, 1) for v in took])
                took, rows = _timed(connection, CLOSE_SQL, (task, start))
                assert rows == [(name == "rare",)], (name, rows)
                over += [(f"task.close {mode}", name, round(v, 1)) for v in took if v >= BOUND_MS]
                print(f"task.close {mode} {name}:", [round(v, 1) for v in took])
            if mode == "force_generic_plan":
                switch_plan = _generic_plan(connection, task_read.MODEL_SWITCH_SQL)
                restart_plan = _generic_plan(connection, hub_watch._RESTART_FACTS)
                # the same facts of every candidate of a pr-watch report at once (`watch._startable`, ADR-2431), with
                # a person's stop of each session through the partial index of `failover.HELD_SQL`
                start_plan = _generic_plan(connection, hub_watch.start_facts(), {"refused_for": "interval"})
    print(switch_plan, restart_plan, start_plan, sep="\n")
    assert "audit_task_rare" in switch_plan, switch_plan
    assert "audit_task_rare" in restart_plan, restart_plan
    assert "audit_task_rare" in start_plan, start_plan
    # the stop by each session, not one hashed read of every `session.control` row of the index
    assert "Index Cond: ((session_id = s.id) AND (action = 'session.control'::text))" in start_plan, start_plan
    # the owner's model credential by the owner, not one hashed read of every model credential
    assert "(owner_id = t.owner_id)" in start_plan, start_plan
    # the told key once per reported link, by the watch row's primary key, aggregated per session: no scan of the
    # watch rows and no read of the report's links per candidate session (ADR-2431, Review 1 at 3c4e9bf)
    assert "Index Scan using pr_link_watch_pkey on pr_link_watch w" in start_plan, start_plan
    assert "Seq Scan on pr_link_watch" not in start_plan, start_plan
    assert "Aggregate" in start_plan, start_plan
    # the probe of each candidate's task row by its primary key under a row lock (`SKIP LOCKED`, rolled back)
    assert "LockRows" in start_plan, start_plan
    assert "Index Scan using task_pkey on task f" in start_plan, start_plan
    # HOT-51's count of attempts of each candidate's task in the same statement (hint 3 of Review 1 at 8c3b007): the
    # task's main sessions by the task, newest first and stopped at the first that ends the walk
    assert "Index Cond: (task_id = t.id)" in start_plan, start_plan
    assert "Limit" in start_plan, start_plan
    return over


def test_the_rare_audit_reads_answer_rightly_and_use_their_index_in_their_generic_plans(
    migrated_db: HubDatabase,
) -> None:
    _reads(migrated_db, PLAN_HISTORY)


@pytest.mark.timing
def test_the_rare_audit_reads_stay_within_the_bound_in_their_generic_plans(migrated_db: HubDatabase) -> None:
    over = _reads(migrated_db, HISTORY)
    assert over == [], f"executions at or over {BOUND_MS} ms: {over}"


def test_the_model_switch_answers_the_newest_switch_of_its_task(migrated_db: HubDatabase) -> None:
    """The index returns the newest switch first, the one the task page shows, and none of another task."""
    task, other = str(uuid7()), str(uuid7())
    org = str(uuid7())
    with migrated_db.admin() as admin:
        admin.execute(_SEED, {"org": org, "task": task, "n": 5, "rare": True, "sessions": 2})
        admin.execute(_SEED, {"org": org, "task": other, "n": 5, "rare": True, "sessions": 2})
        admin.execute(_SEED, {"org": org, "task": task, "n": 5, "rare": True, "sessions": 2})
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as connection:
        newest = connection.execute(
            "SELECT at FROM hub.audit WHERE task_id = %s AND action = 'session.model_switched'"
            " AND seq = (SELECT max(seq) FROM hub.audit WHERE task_id = %s AND action = 'session.model_switched')",
            (task, task),
        ).fetchone()
        switch = task_read.model_switch(connection, task)  # type: ignore[arg-type]
        assert task_read.model_switch(connection, str(uuid7())) is None  # type: ignore[arg-type]
    assert switch is not None
    assert newest is not None
    assert switch["to_model"] == "m2"
    assert switch["at"] == session_rows.as_json(newest[0])
