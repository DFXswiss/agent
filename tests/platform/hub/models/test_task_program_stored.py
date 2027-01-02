"""U-HUB-models (KONZEPT E-101, migration `20261231053644_task_agent_program`): the agent program a task runs is kept
in its row.

`hub.task.agent_program` is what every task row of the API names (contracts/changes/TASK-AGENT-PROGRAM.md): the program
of the task's combination, else the first program, which a task without a combination runs. The column's default and
the trigger `task_combination_program` write it for every writer: when a task is created with or without a
combination, when a session captures one, when the hub chooses the program of a task again (an update of its
combination, or the first combination of a hosted orchestrator), and for every task stored before the migration. The
scenes and their helpers are those of the choice itself (`test_program_choice`)."""

from __future__ import annotations

import dataclasses
from importlib.resources import files
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.agents import pinning, programs
from agent_hub.scheduler import sessionvms
from agent_hub.sessions import compaction
from tests.platform.hub.kept import history
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_pinned import _desk
from tests.platform.hub.models.test_program_choice import (
    FIRST,
    OTHER,
    PROGRAM,
    SECOND,
    _captured,
    _combination,
    _combinations,
    _connected,
    _finds_nothing,
    _new,
    _orchestrator,
    _pin,
    _shared,
    _without_access,
    both,
    ready,
)
from tests.platform.hub.models.test_review_child import CODEX
from tests.platform.hub.models.test_review_child_org import _no_relay
from tests.platform.hub.operations.test_task_todos import _repo
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.scheduler import access_cases

STORED = "20261231053644_task_agent_program"
__all__ = ("_no_relay", "ready")  # the fixtures of the choice's suite: its settings, devices and no central relay


def _stored(keys: Keys, task: str) -> str:
    """The program the row of the task keeps."""
    [(found,)] = keys.rows("SELECT agent_program FROM hub.task WHERE id = %s", task)
    return str(found)


def _answered(keys: Keys, task: str) -> str:
    """The program the task's row names in its answer."""
    response = keys.bill.scene.writer.browser.get(f"/v1/tasks/{task}")
    assert response.status_code == 200, response.text
    return str(response.json()["task"]["agent_program"])


def _derived(keys: Keys, task: str) -> str:
    """The program the placement of a session of the task derives (`sessionvms.program_sql`)."""
    with keys.hub.pool.connection() as connection:
        return sessionvms.program_of(connection, task)


@both
def test_a_new_task_keeps_the_program_the_hub_chose(keys: Keys, kind: str) -> None:
    """In the transaction that creates the task and its combination: the free subscription's program."""
    _shared(keys, kind, 10)
    task, _session = _new(keys)
    assert _pin(keys, task)[0] == PROGRAM[kind]
    assert (_stored(keys, task), _answered(keys, task)) == (PROGRAM[kind], PROGRAM[kind])


@both
def test_a_new_task_keeps_the_program_a_person_named(keys: Keys, kind: str) -> None:
    task, _session = _new(keys, **_combination(kind))
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", False)
    assert (_stored(keys, task), _answered(keys, task)) == (PROGRAM[kind], PROGRAM[kind])


def test_a_task_without_a_combination_keeps_the_program_it_runs(keys: Keys) -> None:
    """Every writer that names no program, as the previous hub code: the column's default is what the placement derives
    for a task without a combination, and no combination is made up for it."""
    task, scene, now = new_id(), keys.bill.scene, keys.hub.clock()
    keys.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " VALUES (%s, %s, %s, %s, 'idle', %s, %s, %s)",
        task,
        keys.org,
        scene.wg,
        scene.writer.id,
        now,
        now,
        now,
    )
    assert _combinations(keys, task) == []
    assert _stored(keys, task) == _derived(keys, task) == PROGRAM[FIRST]


@both
def test_a_task_a_session_captures_keeps_its_program(keys: Keys, kind: str) -> None:
    _repo(keys.bill.meter.ops)
    _shared(keys, kind, 10)
    _shared(keys, OTHER[kind], 60)
    task = _captured(keys)
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", True)
    assert (_stored(keys, task), _answered(keys, task)) == (PROGRAM[kind], PROGRAM[kind])


@both
def test_a_program_chosen_again_is_kept_with_the_task(keys: Keys, kind: str) -> None:
    """The hub's later choice (`rechoice.choose_again`) updates the combination; the row of the task follows it in the
    same transaction."""
    task, _first = _without_access(keys)
    assert (_pin(keys, task)[0], _stored(keys, task)) == (PROGRAM[FIRST], PROGRAM[FIRST])
    _connected(keys, kind)
    assert _pin(keys, task) == (PROGRAM[kind], "subscription", True)
    assert (_stored(keys, task), _answered(keys, task)) == (PROGRAM[kind], PROGRAM[kind])


def test_a_program_chosen_again_says_what_applies_of_the_earlier_compaction(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The task keeps that as well (ADR-5798, `compaction_kept`): here the models of the second program have a window
    below the threshold."""
    models = {item.model_id for item in programs.FAMILY_MODELS["openai"]}
    monkeypatch.setattr(compaction, "window_of", lambda _catalog, model: 200_000 if model in models else 1_000_000)
    task, _first = _without_access(keys)
    reason = "SELECT compaction->>'reason' FROM hub.task WHERE id = %s"
    assert keys.rows(reason, task) == [(None,)]
    _connected(keys, SECOND)
    assert (_stored(keys, task), keys.rows(reason, task)) == (PROGRAM[SECOND], [("window",)])


@both
def test_the_first_combination_of_a_task_chosen_again_is_kept_with_it(keys: Keys, kind: str) -> None:
    """A hosted orchestrator of the first program has no combination; the later choice gives it one only for the second
    program (`pinning.store`), and the row of the task names the program either way."""
    task, first = _orchestrator(keys)
    assert (_combinations(keys, task), _stored(keys, task)) == ([], PROGRAM[FIRST])
    _finds_nothing(keys, first)
    _connected(keys, kind)
    assert _combinations(keys, task) == ([(CODEX, "subscription", True)] if kind == SECOND else [])
    assert _stored(keys, task) == PROGRAM[kind] == _derived(keys, task)


def test_the_migration_enters_the_program_of_every_task_stored_before(
    keys: Keys, owner: psycopg.Connection[Any]
) -> None:
    """The migration itself over tasks the hub before it stored: one with the second program, one with the first, one
    without a combination, a closed and a failed one. Each gets its program, nothing else of a row moves, no history
    version is kept, and the trigger holds for the writes after it."""
    named, _ = _new(keys, **_combination(SECOND))
    chosen, _ = _new(keys)
    plain, _ = _new(keys)
    access_cases.unpinned(_desk(keys), plain)
    closed, _ = _new(keys, **_combination(SECOND))
    keys.execute("UPDATE hub.task SET state = 'closed', state_reason = NULL, closed_at = now() WHERE id = %s", closed)
    failed, _ = _without_access(keys, **_combination(SECOND))
    owner.execute("DROP TRIGGER task_combination_program ON hub.task_combination")
    owner.execute("DROP FUNCTION hub.task_combination_program()")
    owner.execute("ALTER TABLE hub.task DROP COLUMN agent_program")

    def rows() -> tuple[Any, int]:
        found = owner.execute("SELECT to_jsonb(t) - 'agent_program' FROM hub.task t ORDER BY id").fetchall()
        return found, len(history(keys.hub.pool, "task")) + len(history(keys.hub.pool, "task_combination"))

    before = rows()
    owner.execute(files("agent_hub.db").joinpath("migrations", f"{STORED}.sql").read_text(encoding="utf-8"))
    assert rows() == before
    expected = {named: CODEX, chosen: PROGRAM[FIRST], plain: PROGRAM[FIRST], closed: CODEX, failed: CODEX}
    assert {task: _stored(keys, task) for task in expected} == expected
    assert all(_derived(keys, task) == program for task, program in expected.items())
    with keys.hub.pool.connection() as connection:
        pinning.store(connection, UUID(plain), dataclasses.replace(pinning.SECOND, by_hub=True), keys.hub.clock())
    assert _stored(keys, plain) == CODEX
