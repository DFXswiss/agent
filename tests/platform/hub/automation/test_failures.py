"""U-HUB-automation-failures (ADR-906 section 8; work package WM-14): an error outside the actions' savepoint - in the
loop protection, the rights, the condition, the task's read or the record, an error of the database or of Python, a
stored action naming a field no longer registered - never stops the job: the run is recorded `failed` (in a fresh
transaction where its own was aborted), a transient error is tried again a bounded number of times, the cursor moves
past the event, and the next event runs as before."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

import pytest

from agent_hub.automation import engine
from tests.platform.hub.automation.support import capture, cursor, rule, run, runs, spec, task_row
from tests.platform.hub.automation.test_runs import held_passes
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk

HIGH = {"kind": "field", "field": "urgency", "value": "high"}


def _newest(desk: Desk) -> int:
    return int(desk.rows("SELECT max(seq) FROM hub.audit")[0][0])


def _raising(error: Callable[[Any], None]) -> Callable[..., Any]:
    """A stand-in that fails with `error`, given the connection when the stand-in was called with one."""

    def fail(*args: Any, **_kwargs: Any) -> Any:
        error(args[0] if args else None)

    return fail


def _python(_connection: Any) -> None:
    raise RuntimeError("a defect")


def _database(connection: Any) -> None:
    connection.execute("SELECT 1 / 0")


@pytest.mark.parametrize("error", [_python, _database], ids=["python", "database"])
@pytest.mark.parametrize("name", ["_stopped", "_access", "_matches", "_task", "_record"])
def test_an_error_outside_the_actions_is_recorded_and_the_job_moves_on(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, name: str, error: Callable[[Any], None]
) -> None:
    saved = rule(desk, spec("task_created", HIGH))
    task = capture(desk)
    with monkeypatch.context() as patch:
        patch.setattr(engine, name, _raising(error))
        run(desk)
    assert (runs(desk, task), task_row(desk, task)["urgency"], cursor(desk)) == (
        [(saved, "failed", 0)],
        "normal",
        _newest(desk),
    )
    after = capture(desk)
    run(desk)
    assert runs(desk, after) == [(saved, "done", 0)]


def test_a_stored_action_naming_a_field_no_longer_registered_fails_its_run_alone(desk: Desk) -> None:
    saved = rule(desk, spec("task_created", HIGH))
    other = rule(desk, spec("task_created", {"kind": "field", "field": "points", "value": 2}))
    desk.execute(
        """UPDATE hub.automation_rule SET actions = '[{"kind": "field", "field": "gone", "value": 1}]' WHERE id = %s""",
        saved,
    )
    task = capture(desk)
    run(desk)
    assert sorted(runs(desk, task)) == sorted([(saved, "failed", 0), (other, "done", 0)])
    assert task_row(desk, task)["points"] == 2


def _deadlock(connection: Any) -> None:
    connection.execute("DO $$ BEGIN RAISE EXCEPTION 'deadlock' USING ERRCODE = '40P01'; END $$")


def test_a_transient_error_outside_the_actions_is_tried_again(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    saved = rule(desk, spec("task_created", HIGH))
    task = capture(desk)
    original, calls = engine._stopped, []

    def stopped(connection: Any, *args: Any) -> str | None:
        calls.append(1)
        if len(calls) == 1:
            _deadlock(connection)
        return original(connection, *args)

    monkeypatch.setattr(engine, "_stopped", stopped)
    run(desk)
    assert (len(calls), runs(desk, task), task_row(desk, task)["urgency"]) == (2, [(saved, "done", 0)], "high")


def test_a_transient_error_every_time_fails_the_run_after_its_tries(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved = rule(desk, spec("task_created", HIGH))
    task = capture(desk)
    calls: list[int] = []

    def stopped(connection: Any, *_args: Any) -> str | None:
        calls.append(1)
        _deadlock(connection)
        return None

    monkeypatch.setattr(engine, "_stopped", stopped)
    held_passes(desk, task)
    assert (len(calls), runs(desk, task)) == (engine.RETRIES * engine.PASS_TRIES, [(saved, "failed", 0)])


def test_the_failed_record_keeps_the_terms_of_a_run(desk: Desk) -> None:
    """`_fail` records nothing where a run would record nothing: the cursor passed the event, the rule is no longer
    enabled, the task is gone, or the run is recorded already."""
    saved = rule(desk, spec("task_created", HIGH))
    task = capture(desk)
    (seq,) = [
        row[0] for row in desk.rows("SELECT seq FROM hub.audit WHERE task_id = %s AND action = 'task.create'", task)
    ]
    found = engine.Event(seq=seq, trigger="task_created", task=UUID(task), key=f"seq:{seq}", org=UUID(desk.org),
                         person=None, cause=None)  # fmt: skip
    with desk.hub.pool.connection() as connection:
        held = engine.Rule(*(connection.execute(f"SELECT {engine._RULE} FROM hub.automation_rule WHERE id = %s",
                                                (saved,)).fetchone() or ()))  # fmt: skip

    def fail(event: engine.Event = found) -> str | None:
        return engine._fail(desk.hub.pool, desk.hub.clock, event, held)

    assert fail(engine.Event(**{**found.__dict__, "task": UUID(new_id())})) is None
    desk.execute("UPDATE hub.automation_rule SET state = 'disabled' WHERE id = %s", saved)
    assert fail() is None
    desk.execute("UPDATE hub.automation_rule SET state = 'enabled' WHERE id = %s", saved)
    before = cursor(desk)
    desk.execute("UPDATE hub.automation_cursor SET seq = %s WHERE id = 1", seq)
    assert fail() is None
    desk.execute("UPDATE hub.automation_cursor SET seq = %s WHERE id = 1", before)
    assert runs(desk, task) == []
    assert fail() == "failed"
    assert fail() is None
    assert runs(desk, task) == [(saved, "failed", 0)]


def test_a_cause_that_is_no_id_is_no_cause(desk: Desk) -> None:
    row = {"seq": 1, "at": desk.hub.clock(), "action": "task.create", "result": "ok", "actor_kind": "hub"}
    row |= {"actor_id": None, "agent_id": None, "org_id": UUID(desk.org), "task_id": UUID(new_id())}
    with desk.hub.pool.connection() as connection:
        (found,) = engine.events_of(connection, {**row, "detail": {"run_id": "no id"}})
    assert found.cause is None
