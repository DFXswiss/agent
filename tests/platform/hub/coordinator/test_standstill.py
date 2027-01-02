"""U-HUB-coordinator-standstill (ADR-1417): the led pull requests that stand still by a defect of the hub, counted from
the kept states and written into the hub's textfile (`agent_hub.coordinator.standstill`), on a real PostgreSQL."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub.coordinator import failing, machine, standstill, store
from agent_hub.db.pool import transaction
from agent_hub.storage import textfile
from tests.platform.hub.coordinator.support import lead
from tests.platform.hub.coordinator.test_coordinator import (
    NUMBER,
    REPO,
    _checks,
    _driver,
    _now,
    _on,
    _pull,
    _review,
    _session,
    _state,
    _sweep,
)
from tests.platform.hub.operations.support import Ops

NONE = {"silent": 0, "review_late": 0, "light_late": 0, "step_failed": 0}


def _counts(ops: Ops) -> dict[str, int]:
    with transaction(ops.hub.pool) as connection:
        return standstill.measured(connection)


def _keep(ops: Ops, task: str, state: dict[str, Any]) -> None:
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(state), task)


def _written(ops: Ops, folder: Path, now: datetime) -> list[str]:
    """The lines of the gauge in the textfile the hub writes now."""
    with transaction(ops.hub.pool) as connection:
        text = textfile.write(connection, folder, now.timestamp()).read_text(encoding="utf-8")
    return [line for line in text.splitlines() if line.startswith(standstill.NAME)]


def test_the_causes_are_the_words_of_the_audit() -> None:
    assert set(standstill.CAUSES) == set(NONE)
    assert standstill.lines({"review_late": 2})[1:] == [
        "# TYPE agent_hub_coordinator_standstill gauge",
        'agent_hub_coordinator_standstill{cause="silent"} 0',
        'agent_hub_coordinator_standstill{cause="review_late"} 2',
        'agent_hub_coordinator_standstill{cause="light_late"} 0',
        'agent_hub_coordinator_standstill{cause="step_failed"} 0',
    ]


def test_every_kept_pull_request_counts_by_its_cause_while_its_task_is_led(ops: Ops) -> None:
    """The newest pull request of a task and those kept beside it; a named wait counts nothing, and neither does a task
    without a state, one that is closed or one whose mode is off."""
    lead(ops.desk)
    first, _ = _on(ops)
    second, _ = _on(ops)
    assert _counts(ops) == NONE  # no state yet
    silent = {"step": "observe", "wait_reason": machine.SILENT}
    named = {"step": "observe", "wait_reason": machine.MERGE_UNKNOWN}
    others = {
        "invented-org/invented-core#1": {**named, "late": machine.MERGE_UNKNOWN},
        "invented-org/invented-core#2": {"step": "review_2", "late": machine.LIGHT_MISSING},
        "invented-org/invented-core#3": named,
    }
    _keep(ops, first, {**silent, store.OTHERS: others})
    _keep(ops, second, {**silent, "late": machine.SILENT})  # silent and late: it counts for both
    assert _counts(ops) == {**NONE, "silent": 2, "review_late": 2, "light_late": 1}
    ops.desk.execute("UPDATE hub.task_mode SET state = 'off' WHERE task_id = %s", second)
    assert _counts(ops) == {**NONE, "silent": 1, "review_late": 1, "light_late": 1}
    ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", first)
    assert _counts(ops) == NONE


def test_a_failure_counts_once_it_is_shown_and_beside_every_other_cause(ops: Ops) -> None:
    """Every key of a failure counts once from `failing.LIMIT` on - a pull request, the newest one without a name and
    the whole task -, a silent pull request that also fails counts for both causes, and what is not in its form counts
    nothing and stops no count."""
    lead(ops.desk)
    task, _ = _on(ops)
    shown = {"count": failing.LIMIT, "error": "KeyError", "since": "2026-12-31T08:00:00.000Z"}
    silent = {"step": "observe", "wait_reason": machine.SILENT}
    key = store.key_of(REPO, NUMBER)
    _keep(ops, task, {**silent, failing.FAILED: {key: {**shown, "count": failing.LIMIT - 1}}})
    assert _counts(ops) == {**NONE, "silent": 1}
    _keep(ops, task, {**silent, failing.FAILED: {key: shown}})
    assert _counts(ops) == {**NONE, "silent": 1, "step_failed": 1}
    _keep(ops, task, {failing.FAILED: {key: shown, failing.NEWEST: shown, failing.SHARED: shown}})
    assert _counts(ops) == {**NONE, "step_failed": 3}
    # no whole number, as in `failing._count`: 3.0 is none either, though it reaches the limit
    unread = {"a": "no entry", "b": {"count": "3"}, "c": {}, "d": {"count": 3.5}, "e": {"count": 3.0}}
    _keep(ops, task, {store.OTHERS: "no object", failing.FAILED: {**unread, failing.SHARED: shown}})
    assert _counts(ops) == {**NONE, "step_failed": 1}
    _keep(ops, task, {failing.FAILED: "no object"})
    assert _counts(ops) == NONE


def test_the_end_of_the_leading_ends_the_counts_without_a_later_sweep(ops: Ops, tmp_path: Path) -> None:
    """The mode stays on when the hub stops leading the workgroup, and no sweep has changed the kept states yet: they
    count nothing any more, neither the newest pull request nor one kept beside it. A failed decision still counts, as
    for every task in the mode. Red before: the old states kept the alert on."""
    task, _ = _on(ops)
    now = _now(ops)
    shown = {"count": failing.LIMIT, "error": "KeyError", "since": "2026-12-31T08:00:00.000Z"}
    state = {
        "step": "observe",
        "wait_reason": machine.SILENT,
        "late": machine.SILENT,
        store.OTHERS: {"invented-org/invented-core#2": {"step": "review_2", "late": machine.LIGHT_MISSING}},
        failing.FAILED: {failing.SHARED: shown},
    }
    _keep(ops, task, state)
    assert _counts(ops) == {**NONE, "step_failed": 1}  # a workgroup without the setting is not led either
    lead(ops.desk)
    every = {"silent": 1, "review_late": 1, "light_late": 1, "step_failed": 1}
    assert _written(ops, tmp_path, now) == standstill.lines(every)[2:]
    lead(ops.desk, enabled=False)
    assert _driver(ops, task) == state
    assert _written(ops, tmp_path, now) == standstill.lines({"step_failed": 1})[2:]
    lead(ops.desk)
    assert _counts(ops) == every


def test_a_late_start_reaches_the_textfile_and_leaves_it_with_its_end(ops: Ops, tmp_path: Path) -> None:
    """The whole way: the machine calls the start late, the next file says so, and the one after its end does not."""
    lead(ops.desk)
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    _review(ops, repo, 1, "no_defect", comment=None, at=now, record=(task, session))
    _checks(ops, repo, "none", built=now, light_missing=True)
    _sweep(ops, now)
    assert _written(ops, tmp_path, now) == standstill.lines({})[2:]
    after = now + machine.LATE_AFTER + timedelta(minutes=1)
    _checks(ops, repo, "none", built=after, light_missing=True)
    _sweep(ops, after)
    assert _state(ops, task).late == machine.LIGHT_MISSING
    assert _written(ops, tmp_path, now) == standstill.lines({"light_late": 1})[2:]
    ops.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE repo_id = %s", repo)
    _sweep(ops, after + timedelta(minutes=1))
    assert _written(ops, tmp_path, now) == standstill.lines({})[2:]


@pytest.mark.parametrize(
    ("read", "key"),
    [
        ("_facts_of", store.key_of(REPO, NUMBER)),
        ("start_reason_of", failing.NEWEST),
        ("newest_main", failing.SHARED),
    ],
    ids=["a pull request", "the newest one without a name", "the whole task"],
)
def test_a_decision_that_keeps_failing_reaches_the_textfile_and_leaves_it_with_its_recovery(
    ops: Ops, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read: str, key: str
) -> None:
    """The whole way: a healthy decision counts nothing, one that failed `failing.LIMIT` times in a row is in the next
    file, and the first that works takes it out again. Red before: the old state stayed as it was and no cause
    counted."""
    task, session = _on(ops)
    if key != failing.NEWEST:  # the newest one without a name has no pull request yet
        _pull(ops, task)
    _session(ops, session, "idle")
    now, minute = _now(ops), timedelta(minutes=1)
    _sweep(ops, now)
    assert _written(ops, tmp_path, now) == standstill.lines({})[2:]

    def broken(*_args: Any, **_values: Any) -> Any:
        raise RuntimeError("an invented failure")

    with monkeypatch.context() as patched:
        patched.setattr(store, read, broken)
        for times in range(1, failing.LIMIT + 1):
            _sweep(ops, now + times * minute)
            counted = {"step_failed": 1} if times == failing.LIMIT else {}
            assert _written(ops, tmp_path, now) == standstill.lines(counted)[2:]
    assert list(_driver(ops, task)[failing.FAILED]) == [key]
    _sweep(ops, now + (failing.LIMIT + 1) * minute)
    assert _written(ops, tmp_path, now) == standstill.lines({})[2:]
