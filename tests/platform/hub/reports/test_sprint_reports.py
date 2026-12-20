"""U-HUB-reports (ADR-906 section 7; work package WM-12): the burndown and the burnup of a sprint and the velocity of
its board, computed from the audit rows by the job, each figure exact - in the board's unit, per day of the reader's
time zone, and before, during and after the sprint.

The scene: a Scrum board counting in points; three tasks of 3, 5 and 8 points planned into a sprint, which is started
on 2026-11-21 with the days 2026-11-21 to 2026-11-27 (committed 16). On the 21st the task of 3 is completed; on the
22nd a task of 2 is planned and the task of 5 completed; on the 23rd the task of 8 is estimated at 5. Every change is
made at 12:00 UTC of its day (the hub's clock of the tests).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.attention.read import readable_workgroups
from agent_hub.reports import view
from tests.platform.hub.reports.support import burndown, burnup, later, series, velocity
from tests.platform.hub.sprints.support import act, fields, get, in_topic, ok, planned, scrum, sprint_of
from tests.platform.hub.tasks.support import Desk

FIRST, LAST = "2026-11-21", "2026-11-27"


def _scene(desk: Desk, unit: str = "points") -> dict[str, Any]:
    board, topic = scrum(desk, unit=unit)
    sprint = sprint_of(desk, board)
    tasks = in_topic(desk, topic, 4)
    for task, points in zip(tasks[:3], (3, 5, 8), strict=True):
        planned(desk, task, sprint, points=points, estimate_seconds=points * 3600)
    ok(act(desk, sprint, "start", start_date=FIRST, end_date=LAST))
    assert fields(desk, tasks[0], {"status": "completed"}).status_code == 200
    later(desk)
    planned(desk, tasks[3], sprint, points=2, estimate_seconds=7200)
    assert fields(desk, tasks[1], {"status": "completed"}).status_code == 200
    later(desk)
    assert fields(desk, tasks[2], {"points": 5, "remaining_seconds": 5 * 3600}).status_code == 200
    return {"board": board, "topic": topic, "sprint": sprint, "tasks": tasks}


def test_the_burndown_of_an_active_sprint(desk: Desk) -> None:
    scene = _scene(desk)
    found = burndown(desk, scene["sprint"])
    assert found["unit"] == "points"
    assert found["state"] == "active"
    assert series(found, "remaining", "ideal") == [
        ("2026-11-21", 13, 13.714),
        ("2026-11-22", 10, 11.429),
        ("2026-11-23", 7, 9.143),
        ("2026-11-24", None, 6.857),
        ("2026-11-25", None, 4.571),
        ("2026-11-26", None, 2.286),
        ("2026-11-27", None, 0.0),
    ]
    assert found["figures"] == {"committed": 16, "completed": 8, "remaining": 7}
    assert (found["from"], found["to"], found["next_from"]) == (FIRST, LAST, None)
    assert found["projected_at"] == "2026-11-23T12:00:00.123Z"


def test_the_burnup_of_an_active_sprint(desk: Desk) -> None:
    scene = _scene(desk)
    found = burnup(desk, scene["sprint"])
    assert series(found, "scope", "completed")[:4] == [
        ("2026-11-21", 16, 3),
        ("2026-11-22", 18, 8),
        ("2026-11-23", 15, 8),
        ("2026-11-24", None, None),
    ]
    assert "logged" not in found["days"][0]
    assert found["figures"] == {"scope": 15, "completed": 8}


def test_the_days_are_the_readers(desk: Desk) -> None:
    """In UTC+14 the 21st ends at 10:00 UTC, before the first change; in UTC-8 the changes of 12:00 UTC fall on the
    same calendar day."""
    scene = _scene(desk)
    east = burndown(desk, scene["sprint"], tz="Pacific/Kiritimati")
    assert series(east, "remaining")[:4] == [
        ("2026-11-21", 0),
        ("2026-11-22", 13),
        ("2026-11-23", 10),
        ("2026-11-24", 7),
    ]
    west = burndown(desk, scene["sprint"], tz="America/Los_Angeles")
    assert series(west, "remaining")[:4] == [
        ("2026-11-21", 13),
        ("2026-11-22", 10),
        ("2026-11-23", 7),
        ("2026-11-24", None),
    ]


def test_the_units_of_a_board(desk: Desk) -> None:
    scene = _scene(desk, unit="time")
    found = burnup(desk, scene["sprint"])
    assert series(found, "scope", "completed", "logged")[:3] == [
        ("2026-11-21", 16 * 3600, 3 * 3600, 0),
        ("2026-11-22", 18 * 3600, 8 * 3600, 0),
        ("2026-11-23", 15 * 3600, 8 * 3600, 0),
    ]
    assert found["figures"] == {"scope": 15 * 3600, "completed": 8 * 3600, "logged": 0}


def test_the_tasks_unit(desk: Desk) -> None:
    scene = _scene(desk, unit="tasks")
    found = burndown(desk, scene["sprint"])
    assert series(found, "remaining")[:3] == [("2026-11-21", 2), ("2026-11-22", 2), ("2026-11-23", 2)]
    assert found["figures"] == {"committed": 3, "completed": 2, "remaining": 2}


def test_a_completed_sprint_and_the_velocity(desk: Desk) -> None:
    scene = _scene(desk)
    following = sprint_of(desk, scene["board"])
    ok(act(desk, scene["sprint"], "complete", to_sprint_id=following))
    found = burndown(desk, scene["sprint"])
    assert found["state"] == "closed"
    assert found["figures"] == {"committed": 16, "completed": 8, "remaining": 0}
    assert series(found, "remaining")[2] == ("2026-11-23", 0)
    speed = velocity(desk, scene["board"])
    assert speed["unit"] == "points"
    assert [(item["number"], item["committed"], item["completed"]) for item in speed["sprints"]] == [(1, 16, 8)]
    assert speed["average"] == 8.0
    assert speed["next_before"] is None
    assert speed["sprints"][0]["completed_at"] == "2026-11-23T12:00:00.123Z"


def test_the_velocity_of_a_reader_of_many_workgroups_holds_fewer_sprints(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The velocity probes a sprint's figures per workgroup the reader reads: a page holds at most `PROBES_MAX` of them
    (one sprint at least), and a reader of more workgroups than that is refused."""
    scene = _scene(desk)
    following = sprint_of(desk, scene["board"])
    ok(act(desk, scene["sprint"], "complete", to_sprint_id=following))
    ok(act(desk, following, "start", start_date="2026-11-24", end_date="2026-11-30"))
    last = sprint_of(desk, scene["board"])
    ok(act(desk, following, "complete", to_sprint_id=last))
    with desk.hub.pool.connection() as connection:
        readable = len(readable_workgroups(connection, UUID(desk.org), UUID(str(desk.scene.writer.id))))
    monkeypatch.setattr(view, "PROBES_MAX", readable)  # one sprint per page
    first = velocity(desk, scene["board"])
    assert ([item["number"] for item in first["sprints"]], first["next_before"]) == ([2], 2)
    rest = velocity(desk, scene["board"], before="2")
    assert ([item["number"] for item in rest["sprints"]], rest["next_before"]) == ([1], None)
    monkeypatch.setattr(view, "PROBES_MAX", readable - 1)
    refused = get(desk, f"/boards/{scene['board']}/reports/velocity")
    body = refused.json()
    assert (refused.status_code, body["error"], body["detail"]) == (
        413,
        "quota_exceeded",
        {"quota": {"scope": "board", "limit": readable - 1, "used": readable}},
    )


def test_a_planned_sprint_has_no_days(desk: Desk) -> None:
    board, _ = scrum(desk, unit="points")
    sprint = sprint_of(desk, board)
    found = burndown(desk, sprint)
    assert found["days"] == []
    assert (found["from"], found["to"], found["next_from"]) == (None, None, None)
    assert found["figures"] == {"committed": None, "completed": 0, "remaining": 0}
