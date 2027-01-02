"""U-HUB-attention (volume, E-02/E-19): 1 500 tasks over 20 workgroups, each with a subagent tree of depth 2 (4
children with 2 children each), backfilled and read page by page - every page complete without duplicates, the
counters equal the pages, the subagent counters right (ADR-076 section 4; KOR-39). Every fifth task is idle, and those
that rest for 15 minutes have their last turn judged (ADR-4681): what that reads is measured here at this volume. Each
task had many main sessions before its newest one, since the proof that a close loses nothing asks every one."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import timedelta
from time import perf_counter
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.attention import jobs, read, store
from agent_hub.crypto.ids import uuid7
from agent_hub.sessions import work
from agent_hub.tasks import completion, delivered
from tests.platform.hub import statement_budget
from tests.platform.hub.attention.support import Situation
from tests.platform.hub.orgs.support import Actor, new_id

TASKS = 1500
"""Every category of both readers takes more than one page of `read.LIST_MAX`."""
WORKGROUPS = 20
"""The readable half holds tasks of both owners in every state, so the list `mine` of each reader has tasks."""
CHILDREN, GRANDCHILDREN = 4, 2
EARLIER = 12
"""The main sessions of each task before its newest one: the proof of a close reads every one of them."""
STATES = ("working", "idle", "failed", "closed", "scheduling")
EXPECTED = {
    "working": ("working", "subagents"),
    "idle": ("done", "idle"),
    "failed": ("blocked", "session_failed"),
    "closed": ("done", "closed"),
    "scheduling": ("needs_decision", "device_missing"),
}

V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
"""A random UUID with the version digit of a UUIDv7 (the contracts accept only those IDs)."""
STEP = "interval '1 second'"
"""Between two tasks: the older two fifths rest for more than 15 minutes, after which the end of a turn is judged."""
RESTED: dict[str, tuple[str, str | None]] = {
    "idle": ("done", None),
    "end_unchecked": ("blocked", None),
    "result_unread": ("blocked", completion.UNREAD),
    "files_unsaved": ("blocked", "files_unsaved"),
    "files_unknown": ("blocked", "files_unknown"),
    "ended_early": ("blocked", completion.EARLY),
}
"""What the hub finds of the rested idle tasks in turn: the reason of the record, its category and the word that keeps
the task from a close by `completion.waits_sent`."""
_TASKS = """
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, state_reason, created_at, state_at, last_activity_at,
  closed_at)
SELECT {V7}, %(org)s, (%(wgs)s::uuid[])[1 + i %% %(groups)s],
  CASE WHEN i %% 2 = 0 THEN %(writer)s::uuid ELSE %(reader)s::uuid END, s.state,
  CASE s.state WHEN 'failed' THEN 'agent_exited' WHEN 'scheduling' THEN 'device_offline' END,
  %(now)s - i * {STEP}, %(now)s - i * {STEP}, %(now)s - i * {STEP},
  CASE WHEN s.state = 'closed' THEN %(now)s - i * {STEP} END
FROM generate_series(0, %(last)s) i
CROSS JOIN LATERAL (SELECT (%(states)s::text[])[1 + i %% 5] AS state) s
""".replace("{V7}", V7).replace("{STEP}", STEP)
_MAIN = """
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, state_reason, created_at)
SELECT {V7}, t.id, t.org_id, t.wg_id, t.owner_id, 0,
  CASE t.state WHEN 'failed' THEN 'failed' WHEN 'closed' THEN 'stopped' WHEN 'scheduling' THEN 'requested'
  ELSE 'idle' END,
  CASE t.state WHEN 'failed' THEN 'agent_exited' END, t.created_at
FROM hub.task t WHERE t.org_id = %(org)s AND t.wg_id = ANY(%(wgs)s::uuid[])
""".replace("{V7}", V7)
_CHILDREN = """
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, depth, state, meaning, created_at,
  ended_at)
SELECT {V7}, p.task_id, p.org_id, p.wg_id, p.owner_id, p.id, p.depth + 1,
  CASE WHEN t.state = 'working' AND c = 1 THEN 'working' WHEN t.state = 'working' THEN 'idle' ELSE 'stopped' END,
  CASE WHEN t.state = 'working' AND c = 1 THEN %(works)s::jsonb END,
  p.created_at + c * interval '1 millisecond',
  CASE WHEN t.state <> 'working' THEN p.created_at + c * interval '1 millisecond' END
FROM hub.session p JOIN hub.task t ON t.id = p.task_id CROSS JOIN generate_series(1, %(count)s) c
WHERE p.org_id = %(org)s AND p.wg_id = ANY(%(wgs)s::uuid[]) AND p.depth = %(depth)s
""".replace("{V7}", V7)
"""A subagent in a turn has the meaning the hub stores with it (`%(works)s`, ADR-4759): the counter reads that one."""
_TURNS = """
INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)
SELECT s.id, n, CASE n WHEN 1 THEN 'working' ELSE 'idle' END, s.created_at + n * interval '10 milliseconds',
  s.created_at + n * interval '10 milliseconds'
FROM hub.session s JOIN hub.task t ON t.id = s.task_id CROSS JOIN generate_series(1, 2) n
WHERE s.org_id = %(org)s AND s.wg_id = ANY(%(wgs)s::uuid[]) AND s.depth = 0 AND t.state = 'idle'
"""
"""The one turn of the main session of every idle task."""
_PROOFS = """
UPDATE hub.session s SET checked_turn_seq = CASE WHEN k.found NOT IN ('end_unchecked', 'ended_early') THEN 2 END,
  rest_seq = CASE WHEN k.found <> 'files_unknown' THEN 2 END, rest_terminal = false, rest_at = s.created_at,
  rest_attaches = 0, rest_checks = 1, rest_workspace = 'git'
FROM unnest(%(tasks)s::uuid[], %(found)s::text[]) AS k(task_id, found) WHERE s.task_id = k.task_id AND s.depth = 0
"""
"""What the device reported of the rest of each rested task (ADR-4681 sections 7 and 8)."""
_LATE_CHILD = """
UPDATE hub.session s SET ended_at = %(now)s
FROM unnest(%(tasks)s::uuid[], %(found)s::text[]) AS k(task_id, found)
WHERE s.task_id = k.task_id AND s.depth = 1 AND k.found = 'result_unread'
"""
"""The subagents of these tasks ended after the turn of the main session."""
_EARLY_STOPS = """
INSERT INTO hub.early_stop_event (id, case_id, org_id, wg_id, task_id, session_id, event, rule, cause, turn_at,
  turn_seq, device_id, at)
SELECT k.id, k.id, s.org_id, s.wg_id, s.task_id, s.id, 'found', 1, 'question', s.created_at, 2, %(device)s, s.created_at
FROM unnest(%(ids)s::uuid[], %(tasks)s::uuid[], %(found)s::text[]) AS k(id, task_id, found)
JOIN hub.session s ON s.task_id = k.task_id AND s.depth = 0 WHERE k.found = 'ended_early'
"""
_VM = """
INSERT INTO hub.vm (id, device_id, state, golden_version, cpus, memory_mib, disk_gib, created_at, state_at)
VALUES (%(vm)s, %(device)s, 'stopped', 'golden-1', 4, 8192, 20, %(now)s, %(now)s)
"""
_EARLIER = """
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, vm_id, depth, state, created_at, ended_at,
  checked_turn_seq, rest_seq, rest_workspace, rest_terminal, rest_attaches, rest_checks, rest_at)
SELECT {V7}, m.task_id, m.org_id, m.wg_id, m.owner_id, %(vm)s, 0, 'stopped', m.created_at - e * interval '1 minute',
  m.created_at - e * interval '1 minute' + {STEP}, 2, 2, 'git', false, 0, 1, m.created_at
FROM hub.session m CROSS JOIN generate_series(1, %(earlier)s) e
WHERE m.org_id = %(org)s AND m.wg_id = ANY(%(wgs)s::uuid[]) AND m.depth = 0
""".replace("{V7}", V7).replace("{STEP}", STEP)
"""The main sessions each task had before its newest one, on a VM that still has their files (ADR-4681 section 8)."""
_EARLIER_TURNS = """
INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)
SELECT s.id, n, CASE n WHEN 1 THEN 'working' ELSE 'idle' END, s.created_at + n * interval '10 milliseconds',
  s.created_at + n * interval '10 milliseconds'
FROM hub.session s CROSS JOIN generate_series(1, 2) n
WHERE s.org_id = %(org)s AND s.wg_id = ANY(%(wgs)s::uuid[]) AND s.vm_id = %(vm)s
"""
_EARLIER_UNSAVED = """
UPDATE hub.session s SET rest_workspace = 'git_unsaved'
FROM unnest(%(tasks)s::uuid[], %(found)s::text[]) AS k(task_id, found)
WHERE s.task_id = k.task_id AND k.found = 'files_unsaved' AND s.depth = 0
  AND s.created_at = (SELECT min(o.created_at) FROM hub.session o WHERE o.task_id = s.task_id AND o.depth = 0)
"""
"""Of a task that holds unsaved files the oldest main session does, so every session of it is read before the word is
found. After the turns: the trigger of `tests/platform/hub/resting_sessions.py` reports every rest they add as clean."""

Estate = tuple[list[str], set[str], dict[str, str]]
"""The workgroups, their tasks and what the hub finds of each rested idle task (`RESTED`)."""


def _rested(connection: Any, values: dict[str, Any], device: str) -> dict[str, str]:
    """The idle tasks get their turn, and those that rest long enough what `RESTED` names, in turn."""
    connection.execute(_TURNS, values)
    rows = connection.execute(
        "SELECT id::text FROM hub.task WHERE wg_id = ANY(%s::uuid[]) AND state = 'idle' AND state_at <= %s"
        " ORDER BY state_at",
        (values["wgs"], values["now"] - delivered.QUIET),
    ).fetchall()
    reasons = list(RESTED)
    found = {row[0]: reasons[index % len(reasons)] for index, row in enumerate(rows)}
    judged = {"tasks": list(found), "found": list(found.values()), "now": values["now"], "device": device}
    connection.execute(_PROOFS, judged)
    connection.execute(_LATE_CHILD, judged)
    connection.execute(_EARLY_STOPS, {**judged, "ids": [str(uuid7()) for _ in found]})
    # last: every statement above is about the newest main session alone
    before = {**values, **judged, "vm": "vm-0000000a", "earlier": EARLIER}
    for statement in (_VM, _EARLIER, _EARLIER_TURNS, _EARLIER_UNSAVED):
        connection.execute(statement, before)
    return found


def _estate(situation: Situation) -> Estate:
    """The workgroups (all written by `writer`, the first half read by `reader`), their tasks and the rested ones."""
    scene, desk = situation.scene, situation.desk
    wgs = [new_id() for _ in range(WORKGROUPS)]
    with situation.hub.pool.connection() as connection, connection.transaction():
        for index, wg in enumerate(wgs):
            connection.execute(
                "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, false, 0)", (wg, desk.org)
            )
            connection.execute(
                "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, 'write', 0)",
                (wg, scene.writer.id),
            )
            if index < WORKGROUPS // 2:
                connection.execute(
                    "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, 'read', 0)",
                    (wg, scene.reader.id),
                )
        values: dict[str, Any] = {
            "org": desk.org,
            "wgs": wgs,
            "groups": WORKGROUPS,
            "writer": scene.writer.id,
            "reader": scene.reader.id,
            "now": situation.hub.clock() - timedelta(seconds=1),
            "last": TASKS - 1,
            "states": list(STATES),
            "works": Jsonb(work.meaning(work.WORK)),
        }
        connection.execute(_TASKS, values)
        connection.execute(_MAIN, values)
        connection.execute(_CHILDREN, {**values, "count": CHILDREN, "depth": 0})
        connection.execute(_CHILDREN, {**values, "count": GRANDCHILDREN, "depth": 1})
        rested = _rested(connection, values, scene.device.id)
    tasks = {str(row[0]) for row in desk.rows("SELECT id FROM hub.task WHERE wg_id = ANY(%s::uuid[])", wgs)}
    return wgs, tasks, rested


def _pages(situation: Situation, actor: Actor, category: str, **params: str) -> list[dict[str, Any]]:
    """Every page of one category (or, with `category` empty and `overview`, of one overview of the open tasks)."""
    items: list[dict[str, Any]] = []
    which = {"category": category} if category else {}
    query = {**which, "limit": str(read.LIST_MAX), **params}
    while True:
        response = actor.browser.get(f"/v1/orgs/{situation.desk.org}/attention", params=query)
        assert response.status_code == 200, response.text
        body = response.json()
        assert len(body["items"]) <= read.LIST_MAX
        items.extend(body["items"])
        if body["next_before"] is None:
            return items
        assert len(body["items"]) == read.LIST_MAX
        query["before"] = body["next_before"]


@pytest.fixture
def estate(situation: Situation) -> Estate:
    """`_estate` before the test's call as marked fixture setup (`tests/platform/hub/statement_budget.py`): its bulk
    inserts are the test's own SQL, reported with the test, not hub work. The backfill of the records is the hub's job
    and runs in the test's call, measured as every hub statement."""
    with statement_budget.fixture_setup("estate"):
        return _estate(situation)


def _backfilled(situation: Situation) -> float:
    """Every record is derived, with the statistics autovacuum keeps after a bulk load; the milliseconds per task."""
    began = perf_counter()
    assert jobs.backfill(situation.hub.app.state.hub) == TASKS
    took = (perf_counter() - began) * 1000
    with situation.hub.pool.connection() as connection:
        connection.execute(
            "ANALYZE hub.task, hub.session, hub.task_attention, hub.session_transition, hub.early_stop_event"
        )
    return took / TASKS


def test_the_judgement_of_rested_tasks_stays_within_the_bound(
    situation: Situation, estate: Estate, record_property: Callable[[str, object], None]
) -> None:
    """ADR-4681 and ADR-1191: the inputs of the record and `waits_sent` for 50 rested tasks at once, and the candidates
    of a pass that closes delivered tasks. Red before: all tasks here were younger than 15 minutes, so none of these
    reads was ever measured. A statement over the bound fails the test by itself (`statement_budget`)."""
    _wgs, _tasks, rested = estate
    assert set(rested.values()) == set(RESTED)
    figures: dict[str, float] = {"backfill_ms_per_task": round(_backfilled(situation), 2)}
    now = situation.hub.clock()
    many = [UUID(task) for task in sorted(rested)[:50]]

    def timed(name: str, run: Callable[[], Any]) -> Any:
        began = perf_counter()
        found = run()
        figures[name] = round((perf_counter() - began) * 1000, 1)
        assert figures[name] < 500, figures
        return found

    with situation.hub.pool.connection() as connection:

        def waits() -> dict[UUID, str]:
            return completion.waits_sent(connection, many, early=now, proof=completion.ALL)()

        def earlier() -> dict[UUID, str]:
            return completion.waits_sent(connection, many, proof=completion.EARLIER)()

        inputs = timed("inputs_50_ms", lambda: store.read_inputs_all(connection, many, now))
        kept = timed("waits_50_ms", waits)
        # the booking of the agent's own report at the end of its turn asks the earlier main sessions alone
        before = timed("earlier_50_ms", earlier)
        found = timed("candidates_ms", lambda: delivered.candidates(connection, now))
    assert sum(entry.inputs.end_unchecked for entry in inputs.values()) > 0
    words = {task: RESTED[rested[str(task)]][1] for task in many}
    assert kept == {task: word for task, word in words.items() if word is not None}
    assert before == {task: word for task, word in words.items() if word == "files_unsaved"}
    assert {str(task) for task in found} == set(rested)
    record_property("load_rested", json.dumps({**figures, "candidates": len(found)}))


def test_many_tasks_with_deep_subagent_trees(situation: Situation, estate: Estate) -> None:
    wgs, tasks, rested = estate
    _backfilled(situation)
    sessions = situation.desk.rows("SELECT count(*) FROM hub.session WHERE wg_id = ANY(%s::uuid[])", wgs)[0][0]
    assert sessions == TASKS * (1 + EARLIER + CHILDREN + CHILDREN * GRANDCHILDREN)
    scene = situation.scene
    readable = {"writer": set(wgs), "reader": set(wgs[: WORKGROUPS // 2])}
    for name, actor in (("writer", scene.writer), ("reader", scene.reader)):
        seen: set[str] = set()
        counts: dict[str, int] = {}
        closed = 0
        for category in ("needs_decision", "blocked", "working", "done"):
            items = _pages(situation, actor, category)
            ids = [item["task"]["task_id"] for item in items]
            assert len(ids) > read.LIST_MAX, (name, category)  # more than one page
            assert len(ids) == len(set(ids)), (name, category)
            keys = [(item["attention"]["since"], item["attention"]["task_id"]) for item in items]
            assert keys == sorted(keys, reverse=category != "needs_decision"), (name, category)
            for item in items:
                assert item["task"]["wg_id"] in readable[name]
                reason = rested.get(item["task"]["task_id"])
                expected = EXPECTED[item["task"]["state"]] if reason is None else (RESTED[reason][0], reason)
                assert expected == (category, item["attention"]["reason"])
                total = CHILDREN * (1 + GRANDCHILDREN)
                assert item["attention"]["subagents_total"] == total
                # the ones in a turn: the first subagent of the main session and the first below each subagent
                active = 1 + CHILDREN if item["task"]["state"] == "working" else 0
                assert item["attention"]["subagents_active"] == active
            seen |= set(ids)
            counts[category] = len(ids)
            if category == "done":
                closed = sum(1 for item in items if item["attention"]["reason"] == "closed")
        assert seen <= tasks
        assert len(seen) == (TASKS if name == "writer" else TASKS // 2)
        mine = _pages(situation, actor, "needs_decision", mine="1")
        assert {item["task"]["owner_id"] for item in mine} == {actor.id}
        # the overview of the open tasks: the list "No agent" holds the stuck and the idle tasks, never a closed one
        no_agent = _pages(situation, actor, "", overview="no_agent")
        reasons = [(item["attention"]["category"], item["attention"]["reason"]) for item in no_agent]
        judged = {(kind, reason) for reason, (kind, _word) in RESTED.items()}
        assert set(reasons) == {("blocked", "session_failed"), ("done", "idle")} | judged
        keys = [(item["attention"]["since"], item["attention"]["task_id"]) for item in no_agent]
        assert keys == sorted(keys, reverse=True)
        summary = actor.browser.get(f"/v1/orgs/{situation.desk.org}/attention/summary").json()
        # the situations split the open tasks once more (HOT-53): stuck is `blocked`, the result `done/idle`
        situations = ("answer", "person", "merge", "decision", "stuck", "paused", "pull", "result", "todo", "working")
        assert sum(summary.pop(f"open_{name}") for name in situations[:-1]) + summary["open_working"] + closed == len(
            seen
        )
        assert summary.pop("closed_since") <= summary["done_since"]
        # the hub's sum of the situations is every open task (HOME-TOTALS)
        assert summary.pop("open_total") == len(seen) - closed
        assert summary == {
            "needs_decision": counts["needs_decision"],
            "needs_decision_mine": len(mine),
            "needs_decision_mine_tasks": len(mine),
            "blocked": counts["blocked"],
            "working": counts["working"],
            "done_since": counts["done"],
            "open_working": counts["working"],
            "open_pending": 0,
            "open_unknown": 0,
            "open_waiting": counts["needs_decision"],
            "open_no_agent": len(no_agent),
        }
        # every task in exactly one number, or closed
        assert summary["open_working"] + summary["open_waiting"] + summary["open_no_agent"] + closed == len(seen)
