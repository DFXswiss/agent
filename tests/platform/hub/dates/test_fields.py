"""U-HUB-dates (ADR-906 section 5; work package WM-09): the start and the due date of a task through
`PUT /v1/tasks/{task}/fields` - their form, their bound, their order, the row, the audit, the history and the watchers -
and the one bound of a day that the route, the contract, the CHECKs, the query language and the agent tool share."""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_hub.dates import task_fields
from agent_hub.notifications import signals
from agent_hub.tasks import days
from agent_platform import querydays
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.dates.support import capture, dates, ok, refusal, row_of
from tests.platform.hub.tasks.support import Desk, audit_rows
from tests.platform.hub.watchers.support import told, watch

REPO = Path(__file__).resolve().parents[4]
OFF: dict[str, Any] = {"extensions": {"contract": False}}


def _stored(desk: Desk, task: str) -> tuple[date | None, date | None]:
    ((start, due),) = desk.rows("SELECT start_date, due_date FROM hub.task WHERE id = %s", task)
    return start, due


def test_the_dates_are_set_answered_audited_and_kept(desk: Desk) -> None:
    task = capture(desk)
    answer = ok(dates(desk, task, start_date="2026-12-01", due_date="2026-12-24"))
    assert (answer["task"]["start_date"], answer["task"]["due_date"]) == ("2026-12-01", "2026-12-24")
    assert _stored(desk, task) == (date(2026, 12, 1), date(2026, 12, 24))
    assert row_of(desk, task)["task"]["due_date"] == "2026-12-24"
    # a cleared date is a change kept in the history; the other date stays
    ok(dates(desk, task, start_date=None))
    assert _stored(desk, task) == (None, date(2026, 12, 24))
    details = [detail for _kind, _actor, _target, detail in audit_rows(desk, "task.fields")]
    assert details[-2:] == [{"start_date": "2026-12-01", "due_date": "2026-12-24"}, {"start_date": None}]
    kept = [
        row[0]
        for row in desk.rows(
            "SELECT old_values FROM hub.row_history WHERE table_name = 'task' AND row_key ->> 'id' = %s"
            " AND (old_values ? 'start_date' OR old_values ? 'due_date') ORDER BY changed_at",
            task,
        )
    ]
    # the overwritten values, the first write's NULLs and the cleared start
    assert [{key: value for key, value in old.items() if key in ("start_date", "due_date")} for old in kept] == [
        {"start_date": None, "due_date": None},
        {"start_date": "2026-12-01"},
    ]
    # the same values again change nothing and write no audit row
    count = len(audit_rows(desk, "task.fields"))
    ok(dates(desk, task, start_date=None, due_date="2026-12-24"))
    assert len(audit_rows(desk, "task.fields")) == count


@pytest.mark.parametrize(
    ("value", "why"),
    [
        ("2026-02-31", "a day the calendar does not have"),
        ("2026-12-24T00:00:00.000Z", "an instant"),
        ("1899-12-31", "before the bound"),
        ("3000-01-01", "after the bound"),
        ("24.12.2026", "another form"),
        ("", "empty"),
        (20261224, "a number"),
        (True, "a boolean"),
        (["2026-12-24"], "a list"),
    ],
)
def test_a_date_out_of_form_is_refused_at_its_pointer(desk: Desk, value: Any, why: str) -> None:
    task = capture(desk)
    for name in ("start_date", "due_date"):
        answer = dates(desk, task, options=OFF, **{name: value})
        assert refusal(answer) == (400, "request_invalid", {"pointers": [f"/{name}"]}), why
    assert _stored(desk, task) == (None, None)


def test_the_bound_days_themselves_are_taken(desk: Desk) -> None:
    task = capture(desk)
    ok(dates(desk, task, start_date="1900-01-01", due_date="2999-12-31"))
    assert _stored(desk, task) == (date(1900, 1, 1), date(2999, 12, 31))


def test_the_start_is_never_after_the_due_date(desk: Desk) -> None:
    task = capture(desk)
    # both at once: the request is judged by its result
    assert refusal(dates(desk, task, start_date="2026-12-25", due_date="2026-12-24")) == (
        400,
        "request_invalid",
        {"pointers": ["/start_date", "/due_date"]},
    )
    ok(dates(desk, task, start_date="2026-12-01", due_date="2026-12-24"))
    # one at a time, against the stored other: the pointer of the date the request names
    assert refusal(dates(desk, task, start_date="2026-12-25")) == (
        400,
        "request_invalid",
        {"pointers": ["/start_date"]},
    )
    assert refusal(dates(desk, task, due_date="2026-11-30")) == (400, "request_invalid", {"pointers": ["/due_date"]})
    # a request that moves both past the stored ones is taken; the same day for both too
    ok(dates(desk, task, start_date="2027-01-10", due_date="2027-01-20"))
    ok(dates(desk, task, start_date="2027-01-20"))
    assert _stored(desk, task) == (date(2027, 1, 20), date(2027, 1, 20))
    # a request of other fields leaves the dates alone, also where they are equal
    ok(desk.scene.writer.browser.put(f"/v1/tasks/{task}/fields", json={"urgency": "high"}))


def test_every_writer_is_held_by_the_checks(desk: Desk, owner: psycopg.Connection[Any]) -> None:
    """The CHECKs keep the bound and the order for a writer that does not go through the route."""
    task = capture(desk)
    for statement in (
        "UPDATE hub.task SET start_date = '2026-12-25', due_date = '2026-12-24' WHERE id = %s",
        "UPDATE hub.task SET due_date = '1899-12-31' WHERE id = %s",
        "UPDATE hub.task SET start_date = '3000-01-01' WHERE id = %s",
    ):
        with pytest.raises(psycopg.errors.CheckViolation):
            owner.execute(statement, (task,))
        owner.rollback()


def test_a_change_of_a_date_tells_the_watchers(desk: Desk) -> None:
    scene = desk.scene
    task = capture(desk)
    watch(scene.reader, task)
    ok(dates(desk, task, due_date="2026-12-24"))
    signals.wait()
    found = [kind for kind, _detail in told_rows(desk, scene.reader, task)]
    assert found == ["task.changed"]


def told_rows(desk: Desk, actor: Any, task: str) -> list[tuple[str, Any]]:
    """The watchers' rows of `told` (the suite of WM-16a) of one task."""
    from tests.platform.hub.whiteboards.support import Board  # noqa: PLC0415 - `told` reads the scene of a board

    return told(Board(desk.scene, desk.scene.writer, desk.wg), actor, task)


def test_settle_leaves_a_request_without_dates_as_it_is() -> None:
    current = {"start_date": date(2026, 12, 25), "due_date": date(2026, 12, 1)}
    changes = {"urgency": "high"}
    assert task_fields.settle(None, None, current, changes, True) is changes  # type: ignore[arg-type]


@switched_off
def test_switched_off_the_dates_are_refused_and_not_answered(desk: Desk) -> None:
    task = capture(desk)
    answer = dates(desk, task, options=OFF, due_date="2026-12-24")
    assert refusal(answer) == (400, "request_invalid", {"pointers": ["/due_date"]})
    row = desk.scene.reader.browser.get(f"/v1/tasks/{task}", **OFF).json()["task"]
    assert "start_date" not in row
    assert "due_date" not in row
    # a stored date stays stored, and the CHECKs stay on
    desk.execute("UPDATE hub.task SET due_date = '2026-12-24' WHERE id = %s", task)
    assert _stored(desk, task) == (None, date(2026, 12, 24))


def test_one_bound_of_a_day_for_every_writer_and_reader(owner: psycopg.Connection[Any]) -> None:
    """The hub's `DAY_MIN` and `DAY_MAX`, the agent tool's, the contract `work_day`, and the CHECKs of the two columns
    name the same days."""
    assert (
        (days.DAY_MIN, days.DAY_MAX) == (querydays.DAY_MIN, querydays.DAY_MAX) == (date(1900, 1, 1), date(2999, 12, 31))
    )
    common = json.loads((REPO / "contracts" / "common.json").read_text())
    pattern = re.compile(common["$defs"]["work_day"]["pattern"])
    assert pattern.fullmatch(days.DAY_MIN.isoformat())
    assert pattern.fullmatch(days.DAY_MAX.isoformat())
    assert not pattern.fullmatch("1899-12-31")
    assert not pattern.fullmatch("3000-01-01")
    checks = dict(
        owner.execute(
            "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint"
            " WHERE conrelid = 'hub.task'::regclass AND conname IN ('task_start_date', 'task_due_date')"
        ).fetchall()
    )
    for name in ("task_start_date", "task_due_date"):
        assert f"'{days.DAY_MIN.isoformat()}'::date" in checks[name]
        assert f"'{days.DAY_MAX.isoformat()}'::date" in checks[name]
