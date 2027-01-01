"""U-HUB-attention (timing, ADR-1191 sections 2 and 6): the statements the count of the standstills added (ADR-4783)
answer within `BOUND` in every single run and read no table that grows with the platform's history by a sequential scan:
a page of the search and the confirmation of `agent_hub.attention.standstill`, a page of its look for records without a
next step, the two looks for a `task.idle` still to be told (`agent_hub.notifications.rules`), the searches of
`attention.recheck` and `attention.waits`, the searches of the records that follow a device or an organization
(`agent_hub.attention.signals`) with every live session of the scene on that device, and the attention inputs of idle
tasks, which now ask whether a prompt waits and whether the hub is about to book the task.

The scene (`seed`) has `TASKS` tasks with their sessions, prompts, turns and pull requests. One in ten is open and
stands still for an hour; `COUNTED` of these have an open to-do. The others have no open work, so the search looks at
every kind of open work of each of them in every pass: its worst case. One task holds `LINKS` links more, the
distribution that made the planner scan every link (`test_inputs_timing.py`).

The rows are written by the database's superuser with `session_replication_role = replica`, so no trigger runs for them
(history, not writes of the hub), as `test_inputs_timing.py` writes its own."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.attention import jobs, pulls, standstill, store
from agent_hub.attention import signals as attention_signals
from agent_hub.attention.derive import BEFORE_4759
from agent_hub.notifications import rules
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.quiet import quiet

Pool = ConnectionPool[psycopg.Connection[Any]]
BOUND = 0.1
TRIES = 20
TASKS = 20_000
OPEN_EVERY = 10
"""Every tenth task is open and stands still."""
COUNTED = 10
"""How many of the standing tasks have open work; the search looks at all of the standing ones."""
LINKS = 300_000
"""Links of one task, half of them ended."""
SEEDED = (
    "hub.task",
    "hub.session",
    "hub.event",
    "hub.session_transition",
    "hub.pr_link",
    "hub.pr_link_watch",
    "hub.task_todo_item",
    "hub.task_attention",
    "hub.audit",
)
SCANNED = tuple(f"Seq Scan on {table.removeprefix('hub.')} " for table in SEEDED if table != "hub.task")


def _id(text: str) -> str:
    """The SQL of a UUID of version 7 made from an SQL text (the audit takes no other version)."""
    return f"overlay(overlay(md5({text}) placing '7' from 13) placing '8' from 17)::uuid"


_TASK, _SESSION = _id("'task-' || n"), _id("'session-' || n")
_ORG, _WG, _OWNER, _DEVICE = _id("'org'"), _id("'wg'"), _id("'owner'"), _id("'device'")
_COMMON = f"{_ORG}, {_WG}"
_MANY, _MANY_SESSION = _id("'task-' || (%(tasks)s - 1)"), _id("'session-' || (%(tasks)s - 1)")
_OPEN = f"n % {OPEN_EVERY} = 0"
_THEN = "%(now)s - interval '1 day'"
_SEED = (
    "INSERT INTO hub.device (id, kind, owner_org, kem_pub, sig_pub, state, enrolled_at, agent_version, os, arch,"
    f" updated_at) VALUES ({_DEVICE}, 'org', {_ORG}, decode(repeat('00', 32), 'hex'),"
    f" decode(repeat('00', 32), 'hex'), 'active', {_THEN}, '1', 'linux', 'arm64', {_THEN})",
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, status, created_at, state_at, last_activity_at,"
    " number, status_at, rank, closed_at, open_todos)"
    f" SELECT {_TASK}, {_COMMON}, {_OWNER}, CASE WHEN {_OPEN} THEN 'idle' ELSE 'closed' END,"
    f" CASE WHEN {_OPEN} THEN 'inProgress' ELSE 'completed' END, {_THEN}, {_THEN}, {_THEN}, n, {_THEN}, 'a',"
    f" CASE WHEN {_OPEN} THEN NULL ELSE {_THEN} END, CASE WHEN {_OPEN} AND n <= %(counted)s * {OPEN_EVERY} THEN 1"
    " ELSE 0 END FROM generate_series(1, %(tasks)s) AS n",
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at, active_at, device_id)"
    f" SELECT {_SESSION}, {_TASK}, {_COMMON}, {_OWNER}, 0, CASE WHEN {_OPEN} THEN 'idle' ELSE 'stopped' END, {_THEN},"
    f" {_THEN}, {_DEVICE} FROM generate_series(1, %(tasks)s) AS n",
    # five prompts of each task, each taken by a turn
    "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, task_id, author_id, author_kind, kind, ref, epoch,"
    " ts, lh, header_text, ct, sig, size, received_at)"
    f" SELECT {_WG}, n * 10 + k, {_id("'event-' || n || '-' || k")}, 'wg', {_ORG}, {_TASK},"
    f" {_OWNER}, 'user', 'prompt', '', 1, {_THEN} + make_interval(mins => k), 0, '', '',"
    f" decode(repeat('00', 64), 'hex'), 0, {_THEN} + make_interval(mins => k)"
    " FROM generate_series(1, %(tasks)s) AS n CROSS JOIN generate_series(1, 5) AS k",
    "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)"
    f" SELECT {_SESSION}, k, CASE WHEN k % 2 = 1 THEN 'working' ELSE 'idle' END,"
    f" {_THEN} + make_interval(secs => 30 + k * 30), {_THEN} + make_interval(secs => 30 + k * 30)"
    " FROM generate_series(1, %(tasks)s) AS n CROSS JOIN generate_series(1, 10) AS k",
    # two pull requests of each task: ended ones of a closed task, open ones of an open one the hub read as closed
    "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at, outcome, outcome_at, outcome_seen_at)"
    f" SELECT {_WG}, 1, rpad(md5('tag-' || n || '-' || k), 42, 'x') || 'A', {_TASK}, {_SESSION}, {_THEN},"
    f" CASE WHEN {_OPEN} THEN NULL ELSE 'merged' END, CASE WHEN {_OPEN} THEN NULL ELSE {_THEN} END,"
    f" CASE WHEN {_OPEN} THEN NULL ELSE {_THEN} END"
    " FROM generate_series(1, %(tasks)s) AS n CROSS JOIN generate_series(1, 2) AS k",
    "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at)"
    f" SELECT wg_id, epoch, tag, COALESCE(outcome, 'closed'), {_THEN}, {_THEN} FROM hub.pr_link",
    # the task that holds most links, the last one: closed, so no statement has to read them
    "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at, outcome, outcome_at, outcome_seen_at)"
    f" SELECT {_WG}, 1, rpad(md5('many-' || i), 42, 'x') || 'A', {_MANY},"
    f" {_MANY_SESSION}, {_THEN}, CASE WHEN i % 2 = 0 THEN 'merged' END,"
    f" CASE WHEN i % 2 = 0 THEN {_THEN} END, CASE WHEN i % 2 = 0 THEN {_THEN} END"
    " FROM generate_series(1, %(links)s) AS i",
    "INSERT INTO hub.task_todo_item (id, org_id, wg_id, task_id, position, origin, session_id, created_at, state,"
    f" state_at) SELECT {_id("'todo-' || n")}, {_COMMON}, {_TASK}, 1, 'session', {_SESSION}, {_THEN}, 'open', {_THEN}"
    f" FROM generate_series(1, %(counted)s * {OPEN_EVERY}) AS n WHERE {_OPEN}",
    # two dropped to-dos of every task
    "INSERT INTO hub.task_todo_item (id, org_id, wg_id, task_id, position, origin, session_id, created_at, state,"
    f" state_at, dropped_by) SELECT {_id("'dropped-' || n || '-' || k")}, {_COMMON}, {_TASK}, k, 'session',"
    f" {_SESSION}, {_THEN}, 'dropped', {_THEN}, {_OWNER}"
    " FROM generate_series(1, %(tasks)s) AS n CROSS JOIN generate_series(2, 3) AS k",
    "INSERT INTO hub.task_attention (task_id, org_id, wg_id, owner_id, category, reason, since, seq, subagents_total,"
    " subagents_active, updated_at, hub_next, stands_since, cause_since)"
    f" SELECT {_TASK}, {_COMMON}, {_OWNER}, 'done', CASE WHEN {_OPEN} THEN 'idle' ELSE 'closed' END, {_THEN}, 1, 0, 0,"
    f" {_THEN}, CASE WHEN {_OPEN} THEN 'nothing' END, CASE WHEN {_OPEN} THEN %(now)s - interval '1 hour' END,"
    f" CASE WHEN {_OPEN} THEN %(now)s - interval '1 hour' END FROM generate_series(1, %(tasks)s) AS n",
    "INSERT INTO hub.audit (seq, at, actor_kind, action, result, task_id, session_id, prev_hash, hash)"
    f" SELECT (n - 1) * 5 + k, date_trunc('milliseconds', {_THEN}), 'hub', 'session.transition', 'ok', {_TASK},"
    f" {_SESSION}, CASE WHEN (n - 1) * 5 + k > 1 THEN repeat('0', 64) END, repeat('0', 64)"
    " FROM generate_series(1, %(tasks)s) AS n CROSS JOIN generate_series(1, 5) AS k",
)


def seed(admin: psycopg.Connection[Any], now: datetime) -> None:
    """Write the scene of the module docstring in one transaction of the superuser."""
    values = {"now": now, "tasks": TASKS, "links": LINKS, "counted": COUNTED}
    with admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        for statement in _SEED:
            # `%` is the modulo of these statements, never a parameter of its own
            admin.execute(statement.replace(" % ", " %% "), values)


def statements(connection: psycopg.Connection[Any], now: datetime) -> dict[str, tuple[str, Any]]:
    """The measured statements with their parameters."""
    before = now - standstill.STANDSTILL_AFTER
    counting = {**standstill.FIRST, "before": before, "page": standstill.PAGE}
    # every page of the search, as the job reads them
    found = [task for page in standstill._Pages(connection, standstill._FOUND, before=before) for task in page]
    assert len(found) == COUNTED
    idle = [
        row[0]
        for row in connection.execute(
            "SELECT task_id FROM hub.task_attention WHERE cause_since IS NOT NULL ORDER BY task_id LIMIT %s",
            (jobs.BATCH,),
        ).fetchall()
    ]
    timed = {"timed": attention_signals.TIMED_REASONS, "now": now}
    older = sorted(BEFORE_4759)
    recheck = {
        "categories": [category for category, _reason in older],
        "reasons": [reason for _category, reason in older],
        "told": list(jobs.TOLD),
    }
    [(device, org)] = connection.execute("SELECT id, owner_org FROM hub.device").fetchall()
    person, turn = store.person_input("%(task)s"), {"task": idle[0], "after": rules.IDLE_AFTER}
    return {
        "standstill search": (standstill._FOUND, counting),
        "standstill confirmation": (standstill._CONFIRMED, {**counting, "task": found[0]}),
        "records without a next step": (standstill._UNDERIVED, counting),
        "task.idle of the newest turn": (rules._IDLE_AT.format(person=person), turn),
        "task.idle a wait held back": (rules._UNTOLD_AT.format(person=person), turn),
        "stored reasons of a batch": (
            "SELECT task_id, reason FROM hub.task_attention WHERE task_id = ANY(%b::uuid[])",
            (idle,),
        ),
        "recheck search": (jobs._RECHECK, recheck),
        "waits whose time passed": (attention_signals.TIMES_PASSED, timed),
        "next time of a wait": (attention_signals.NEXT_TIME, timed),
        "waiting tasks of an organization": (attention_signals.WAITING_OF_ORG, {"id": org}),
        "waiting tasks of a device": (attention_signals.WAITING_OF_DEVICE, {"id": device}),
        # every live session of the scene is on this one device, beside those that ended there
        "records of a device": (attention_signals.DEVICE_RECORDS, {"device": device, "now": now}),
        "inputs of one idle task": store._inputs_query(idle[:1], now),
        "inputs of a batch of idle tasks": store._inputs_query(idle, now),
    }


def slowest(call: Callable[[], object]) -> float:
    """The slowest of `TRIES` calls, each measured on its own (ADR-1191 section 2)."""
    figures = []
    for _ in range(TRIES):
        started = time.perf_counter()
        call()
        figures.append(time.perf_counter() - started)
    return max(figures)


def _run(connection: psycopg.Connection[Any], query: str, params: Any) -> list[Any]:
    return connection.execute(query, params).fetchall()


def _run_inputs(connection: psycopg.Connection[Any], query: str, params: Any) -> list[Any]:
    """`_run` of the attention inputs as `store.read_inputs_all` runs them: in one transaction, after the setting that
    turns the JIT compilation off for that transaction alone (`pulls.NO_JIT`)."""
    with connection.transaction():
        connection.execute(pulls.NO_JIT)
        return _run(connection, query, params)


@pytest.fixture
def standing(migrated_db: HubDatabase) -> datetime:
    """`seed` before the test's call as marked fixture setup, then its vacuum, analyze and checkpoint (`quiet`)."""
    now = datetime.now(UTC)
    with statement_budget.fixture_setup("standing"), migrated_db.admin(autocommit=False) as admin:
        seed(admin, now)
    quiet(migrated_db, *SEEDED)
    return now


@pytest.mark.timing
def test_the_statements_of_the_standstill_stay_within_their_bound(hub_pool: Pool, standing: datetime) -> None:
    figures: dict[str, float] = {}
    with hub_pool.connection() as connection:
        connection.autocommit = True
        measured = statements(connection, standing + timedelta(seconds=1))
        # one statement looks at a page of the standing records, however many there are
        assert len(_run(connection, *measured["standstill search"])) == standstill.PAGE
        assert len(_run(connection, *measured["standstill confirmation"])) == 1
        for name, (query, params) in measured.items():
            run = _run_inputs if name.startswith("inputs of ") else _run
            plan = "\n".join(str(row[0]) for row in run(connection, f"EXPLAIN {query}", params))
            assert not [scan for scan in SCANNED if scan in f"{plan} "], f"{name}\n{plan}"
            figures[name] = slowest(partial(run, connection, query, params))
    print("\n".join(f"ADR-1191 {name}: {seconds * 1000:.2f} ms" for name, seconds in figures.items()))
    assert all(seconds < BOUND for seconds in figures.values()), figures
