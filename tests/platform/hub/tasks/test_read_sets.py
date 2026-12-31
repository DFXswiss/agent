"""`GET /v1/tasks/{task}` reads the usage and the transitions of a task's sessions as sets (ADR-1191, V60): the answer
is the one the reads per session gave, its number of statements does not grow with the sessions, and the two
statements read no session they are not asked for."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import timedelta
from typing import Any, LiteralString
from uuid import UUID

import psycopg
import pytest
from psycopg import sql

from agent_hub.db.arrays import uuid_array
from agent_hub.http import timing
from agent_hub.sessions import rows
from agent_hub.tasks import read
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk

STATES = ("working", "stopped", "suspended", "failed", "idle", "requested")
ENDED = ("stopped", "failed")
TRANSITIONS = (0, 1, 7, read.TASK_TRANSITIONS - 1, read.TASK_TRANSITIONS, read.TASK_TRANSITIONS + 30)
"""Transitions of the added sessions in turn: none, a few, and around the number the answer is cut at."""


def bare_task(desk: Desk) -> str:
    """A task without a session."""
    task, now = new_id(), desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " VALUES (%s, %s, %s, %s, 'idle', %s, %s, %s)",
        *(task, desk.org, desk.wg, desk.scene.writer.id, now, now, now),
    )
    return task


def add_sessions(desk: Desk, task: str, main: str, count: int) -> list[str]:
    """`count` further sessions of the task that differ in state, depth, usage counter and number of transitions: every
    second one is a child of the one before it, the others are children of `main`."""
    now, added = desk.hub.clock(), [new_id() for _ in range(count)]
    for index, session in enumerate(added):
        state, below = STATES[index % len(STATES)], index % 2 == 1
        created = now + timedelta(seconds=index // 3)  # some share their creation time: the ID breaks the tie
        desk.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
            " created_at, ended_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            *(session, task, desk.org, desk.wg, desk.scene.writer.id, desk.scene.device.id),
            *(added[index - 1] if below else main, 2 if below else 1, state, created),
            created + timedelta(minutes=5) if state in ENDED else None,
        )
        if index % 3:
            desk.execute(
                "INSERT INTO hub.usage_counter (session_id, requests, input_tokens, output_tokens, cost_micro_usd,"
                " cost_basis, last_provider, updated_at) VALUES (%s, %s, %s, 5, 7, 'provider', %s, %s)",
                *(session, index, index * 10, "deepseek" if index % 2 else None, created),
            )
        desk.execute(
            "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)"
            " SELECT %s, n, CASE n %% 2 WHEN 0 THEN 'idle' ELSE 'working' END, CASE n %% 5 WHEN 0 THEN 'turn_end' END,"
            " %s::timestamptz + make_interval(secs => n), %s::timestamptz + make_interval(secs => n + 1)"
            " FROM generate_series(1, %s) n",
            *(session, created, created, TRANSITIONS[index % len(TRANSITIONS)]),
        )
    return added


def one_by_one(connection: Any, task: str) -> list[dict[str, Any]]:
    """The sessions of the answer with one read of the usage and one of the transitions per session, as before."""
    return [
        {
            "session": session,
            "usage": rows.usage_json(connection, session["session_id"]),
            "transitions": rows.session_transitions(connection, session["session_id"], read.TASK_TRANSITIONS),
        }
        for session in rows.task_sessions(connection, task, read.SESSIONS_MAX)
    ]


@pytest.mark.parametrize("count", [0, 1, 12, read.SESSIONS_MAX + 20])
def test_the_answer_is_the_one_of_the_reads_per_session(desk: Desk, count: int) -> None:
    task, main = desk.started()
    desk.walk(main, "vm_assigning", "vm_ready", "prompt_delivering", "working")
    add_sessions(desk, task, main, count)
    other, other_main = desk.started()  # another task's sessions are in no answer of this one
    add_sessions(desk, other, other_main, 3)
    answer = desk.scene.reader.browser.get(f"/v1/tasks/{task}").json()
    with desk.hub.pool.connection() as connection:
        expected = one_by_one(connection, task)
    assert len(expected) == min(count + 1, read.SESSIONS_MAX)
    assert answer["sessions"] == expected
    if count >= len(TRANSITIONS) * 2:  # the varied data are in the answer
        assert {len(item["transitions"]) for item in expected} >= {0, 1, 7, read.TASK_TRANSITIONS}
        assert {item["usage"] is None for item in expected} == {True, False}


def test_a_task_without_a_session_has_none(desk: Desk) -> None:
    answer = desk.scene.reader.browser.get(f"/v1/tasks/{bare_task(desk)}").json()
    assert answer["sessions"] == []


def test_the_number_of_statements_does_not_grow_with_the_sessions(desk: Desk) -> None:
    task, main = desk.started()
    counted = {}
    for more in (0, 4, 20, read.SESSIONS_MAX):
        add_sessions(desk, task, main, more)
        with desk.hub.pool.connection() as connection, timing.attributed("task read") as owner:
            found = read.get_task(connection, UUID(task), desk.hub.clock())
        counted[len(found["sessions"])] = owner.statements
    assert list(counted) == [1, 5, 25, read.SESSIONS_MAX]
    assert len(set(counted.values())) == 1, counted


# Production on 2026-12-25, about 09:41 UTC: the planner's estimates of its rows, and the counted sessions of its
# largest task, the p99 of the transitions per session and the most of one session (V60.md).
SESSIONS, USAGES, ALL_TRANSITIONS = 42_488, 39_967, 605_540
LARGEST, EACH, MOST = 1_315, 83, 933
OTHERS = SESSIONS - LARGEST - 1
FEW, MORE = divmod(ALL_TRANSITIONS - LARGEST * EACH - MOST, OTHERS)
"""Transitions of every other session, and how many of these have one more."""


def production(desk: Desk, admin: psycopg.Connection[Any]) -> tuple[str, str]:
    """Sessions, usage counters and transitions as many as production's: a task with `LARGEST` sessions of `EACH`
    transitions, a task with one session of `MOST`, and the other sessions; the IDs of the two tasks. The
    transitions of a session lie apart, as rows written over its lifetime do. The triggers are off: the other sessions
    have no task."""
    largest, longest = bare_task(desk), bare_task(desk)
    given = {
        "largest": largest, "longest": longest, "org": desk.org, "wg": desk.wg, "owner": desk.scene.writer.id,
        "device": desk.scene.device.id, "now": desk.hub.clock(), "sessions": SESSIONS, "usages": USAGES, "n": LARGEST,
        "each": EACH, "most": MOST, "few": FEW, "more": MORE,
    }  # fmt: skip
    admin.execute("SET session_replication_role = replica")
    admin.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at, ended_at)"
        " SELECT md5('s' || i)::uuid, CASE WHEN i <= %(n)s THEN %(largest)s::uuid WHEN i = %(n)s + 1"
        " THEN %(longest)s::uuid ELSE md5('t' || i %% 3005)::uuid END, %(org)s, %(wg)s, %(owner)s, %(device)s, 0,"
        " 'stopped', %(now)s::timestamptz + make_interval(secs => i), %(now)s::timestamptz + make_interval(days => 1)"
        " FROM generate_series(1, %(sessions)s) i",
        given,
    )
    admin.execute(
        "INSERT INTO hub.usage_counter (session_id, requests, cost_basis, updated_at)"
        " SELECT md5('s' || i)::uuid, i, 'provider', %(now)s FROM generate_series(1, %(usages)s) i"
        " ORDER BY md5(i::text)",
        given,
    )
    admin.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)"
        " SELECT md5('s' || i)::uuid, seq, CASE seq %% 2 WHEN 0 THEN 'idle' ELSE 'working' END, %(now)s, %(now)s"
        " FROM generate_series(1, %(sessions)s) i CROSS JOIN LATERAL generate_series(1, CASE WHEN i <= %(n)s"
        " THEN %(each)s WHEN i = %(n)s + 1 THEN %(most)s WHEN i <= %(n)s + 1 + %(more)s"
        " THEN %(few)s + 1 ELSE %(few)s END) seq ORDER BY seq, i",
        given,
    )
    admin.execute("SET session_replication_role = origin")
    return largest, longest


def nodes(plan: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """The node of a plan and every node below it."""
    yield plan
    for below in plan.get("Plans", []):
        yield from nodes(below)


def table_and_key(
    connection: psycopg.Connection[Any], statement: str, values: tuple[tuple[object, LiteralString], ...], mode: str
) -> tuple[dict[str, Any], dict[str, Any], str]:
    """The node that reads the table and the one that reads its index, in the plan of `statement` prepared and executed
    under `mode` (`auto`: planned for its values, as a first execution is), with the text of the plan."""
    for number in range(1, len(values) + 1):
        statement = statement.replace("%s", f"${number}", 1)
    literals = sql.SQL(", ").join(sql.SQL("{}::{}").format(sql.Literal(value), sql.SQL(kind)) for value, kind in values)
    with connection.transaction():
        connection.execute(sql.SQL("SET LOCAL plan_cache_mode = {}").format(sql.Literal(mode)))
        connection.execute(f"PREPARE read_set AS {statement}")
        explain = sql.SQL("EXPLAIN (ANALYZE, VERBOSE, FORMAT JSON) EXECUTE read_set ({})").format(literals)
        found = connection.execute(explain).fetchone()
        connection.execute("DEALLOCATE read_set")
    assert found is not None
    text = json.dumps(found[0][0]["Plan"], indent=1)
    assert ("$1" in text) == (mode == "force_generic_plan"), text
    [table] = [node for node in nodes(found[0][0]["Plan"]) if "Relation Name" in node]
    [key] = [node for node in nodes(found[0][0]["Plan"]) if "Index Name" in node]  # none in a scan of the table
    assert "Filter" not in table, text
    return table, key, text


def test_the_sets_are_read_by_the_key_at_the_volume_of_production(desk: Desk, migrated_db: HubDatabase) -> None:
    """The plans of `USAGE_OF` and `TRANSITIONS_OF` for their values and the generic ones: the primary key for the
    sessions of the answer and no scan of the table, so no other session's rows are read. The generic plan of the
    transitions walks the key backwards and stops at the limit; the one for the values may read a session's whole
    history and sort it (V60)."""
    limit = read.TASK_TRANSITIONS
    with migrated_db.admin() as connection:
        largest, longest = production(desk, connection)
        for name in ("session", "usage_counter", "session_transition"):
            connection.execute(f"ANALYZE hub.{name}")
        assert connection.execute("SELECT count(*) FROM hub.session_transition").fetchone() == (ALL_TRANSITIONS,)
        shown, one = (
            [UUID(session["session_id"]) for session in rows.task_sessions(connection, task, read.SESSIONS_MAX)]
            for task in (largest, longest)
        )
        assert (len(shown), len(one)) == (read.SESSIONS_MAX, 1)
        for mode in ("auto", "force_generic_plan"):
            for ids, each in ((shown, EACH), (one, MOST)):
                array = uuid_array(ids)
                _, key, text = table_and_key(connection, rows.USAGE_OF, ((array, "uuid[]"),), mode)
                assert (key["Index Name"], key["Actual Loops"], key["Actual Rows"]) == (
                    "usage_counter_pkey", 1, len(ids),
                ), text  # fmt: skip
                values: tuple[tuple[object, LiteralString], ...] = ((array, "uuid[]"), (limit, "int"))
                table, key, text = table_and_key(connection, rows.TRANSITIONS_OF, values, mode)
                assert (key["Index Name"], key["Actual Loops"]) == ("session_transition_pkey", len(ids)), text
                assert "session_id = " in key["Index Cond"], text
                if mode == "force_generic_plan":
                    walk = (key["Node Type"], key["Scan Direction"], key["Actual Rows"])
                    assert walk == ("Index Scan", "Backward", min(each, limit)), text
                else:
                    assert table["Node Type"] in ("Index Scan", "Bitmap Heap Scan"), text
                    assert min(each, limit) <= key["Actual Rows"] <= each, text
        # the answer keeps the newest transitions of the long history
        kept = rows.session_transitions_of(connection, one, limit)[one[0]]
        assert [item["seq"] for item in kept] == list(range(MOST - limit + 1, MOST + 1))
