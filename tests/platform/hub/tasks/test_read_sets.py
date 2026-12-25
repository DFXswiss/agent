"""`GET /v1/tasks/{task}` reads the usage and the transitions of a task's sessions as sets (ADR-1191, V60): the answer
is the one the reads per session gave, and its number of statements does not grow with the sessions."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.http import timing
from agent_hub.sessions import rows
from agent_hub.tasks import read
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
            found = read.get_task(connection, UUID(task))
        counted[len(found["sessions"])] = owner.statements
    assert list(counted) == [1, 5, 25, read.SESSIONS_MAX]
    assert len(set(counted.values())) == 1, counted
