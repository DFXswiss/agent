"""U-HUB-dates (ADR-906 section 5 and section 12, invariant 15; work package WM-09): `overdue` of the per-reader object
for the reader's day - the day of the time zone the request names in `tz`, UTC without it - on every route that answers
`reader` or `readers`, found from the contracts of the routes, not from a list kept here.

The hub's clock stands at fixed moments: a task due yesterday, today and tomorrow, in a zone east and one west of UTC
and without `tz`; never for a completed task or one without a due date.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest

from agent_hub.boards import view as board_view
from agent_hub.tasks import reader
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.dates.support import capture, dates, fields, ok, refusal, set_clock, topic, typed_task
from tests.platform.hub.tasks.support import Desk

REPO = Path(__file__).resolve().parents[4]
OFF: dict[str, Any] = {"extensions": {"contract": False}}


def _answering_routes() -> list[tuple[str, str]]:
    """`(name, path)` of every `GET` route whose answer holds the per-reader object of a task, `task_reader`, as
    `reader` or in `readers` (its response contract); `pulls-summary` names the reader of a repository `reader`."""
    index = json.loads((REPO / "contracts" / "api" / "INDEX.json").read_text())
    found = []
    for entry in index["endpoints"]:
        if entry["method"] != "GET" or entry.get("response") is None:
            continue
        schema = json.loads((REPO / "contracts" / entry["response"]).read_text())
        properties = schema.get("properties", {})
        held = json.dumps([properties.get("reader"), properties.get("readers")])
        if "objects.json#/$defs/task_reader" in held:
            found.append((entry["name"], entry["path"]))
    return found


def _overdue_of(body: dict[str, Any], task: str) -> bool:
    found = [body["reader"]] if "reader" in body else body["readers"]
    return bool({item["task_id"]: item["overdue"] for item in found}[task])


def test_the_routes_that_answer_readers_take_the_time_zone_in_their_contract() -> None:
    routes = _answering_routes()
    assert {name for name, _path in routes} >= {
        "task-get",
        "workgroup-tasks",
        "org-board-view",
        "org-board-column-cards",
        "topic-timeline",
    }
    index = {entry["name"]: entry for entry in json.loads((REPO / "contracts/api/INDEX.json").read_text())["endpoints"]}
    for name, _path in routes:
        request = json.loads((REPO / "contracts" / index[name]["request"]).read_text())
        assert "tz" in request["properties"], name


def _scene(desk: Desk) -> tuple[str, dict[str, str], dict[str, str]]:
    """A topic with an epic and a task, each due 2026-11-21, and the values of every path parameter."""
    topic_id = topic(desk)
    epic = typed_task(desk, "epic", topic_id=topic_id, due_date="2026-11-21")
    task = typed_task(desk, topic_id=topic_id, due_date="2026-11-21")
    view = ok(desk.scene.reader.browser.get(f"/v1/orgs/{desk.org}/boards/default-{topic_id}/view"))
    values = {
        "org": desk.org,
        "wg": desk.wg,
        "task": task,
        "topic": topic_id,
        "board": f"default-{topic_id}",
        "column": view["columns"][0]["column_id"],
    }
    # the task each route answers: the epic on the timeline, the task elsewhere
    return task, values, {"topic-timeline": epic}


def test_overdue_on_every_route_for_the_reader_s_day(desk: Desk) -> None:
    task, values, special = _scene(desk)
    # due 2026-11-21: at 12:00 UTC that is today in UTC and Los Angeles (04:00) and yesterday on Kiritimati (11-22,
    # 02:00); due 2026-11-20: at 04:00 UTC yesterday in UTC and on Kiritimati (18:00), today in Los Angeles (11-20,
    # 20:00) - a zone east and one west of UTC, each once on another day than UTC
    moments = [
        (
            "2026-11-21T12:00:00.123Z",
            "2026-11-21",
            {None: False, "UTC": False, "America/Los_Angeles": False, "Pacific/Kiritimati": True},
        ),
        (
            "2026-11-21T04:00:00.000Z",
            "2026-11-20",
            {None: True, "UTC": True, "America/Los_Angeles": False, "Pacific/Kiritimati": True},
        ),
    ]
    for moment, due, expected in moments:
        set_clock(desk, moment)
        for name, path in _answering_routes():
            target = special.get(name, task)
            ok(dates(desk, target, due_date=due))
            for tz, overdue in expected.items():
                params = {} if tz is None else {"tz": tz}
                body = ok(desk.scene.reader.browser.get(path.format(**values), params=params or None))
                assert _overdue_of(body, target) is overdue, (moment, name, tz)
    for name, path in _answering_routes():
        answer = desk.scene.reader.browser.get(path.format(**values), params={"tz": "Mars/Base"}, **OFF)
        assert refusal(answer) == (400, "request_invalid", {"pointers": ["/tz"]}), name
        for unlisted in ("localtime", "CET", "Europe/zurich", "US/Pacific", "../etc/passwd"):
            answer = desk.scene.reader.browser.get(path.format(**values), params={"tz": unlisted}, **OFF)
            assert answer.status_code == 400, (name, unlisted)


def test_yesterday_today_tomorrow_and_the_states_that_are_never_overdue(desk: Desk) -> None:
    set_clock(desk, "2026-11-21T12:00:00.123Z")
    tasks = {due: capture(desk) for due in ("2026-11-20", "2026-11-21", "2026-11-22")}
    for due, task in tasks.items():
        ok(dates(desk, task, due_date=due))
    plain = capture(desk)
    done = capture(desk)
    ok(dates(desk, done, due_date="2020-01-01"))
    ok(fields(desk, done, {"status": "completed"}))
    listed = ok(desk.scene.reader.browser.get(f"/v1/workgroups/{desk.wg}/tasks", params={"limit": "50"}))
    overdue = {item["task_id"]: item["overdue"] for item in listed["readers"]}
    assert [overdue[tasks[due]] for due in ("2026-11-20", "2026-11-21", "2026-11-22")] == [True, False, False]
    assert overdue[plain] is False
    assert overdue[done] is False


def test_a_page_of_cards_read_without_options_is_read_for_the_utc_day(desk: Desk) -> None:
    # `boards.view._rows` with three arguments (the sprint views of WM-07 read a page of cards so): the reader's day
    # is the UTC day of the system clock, as for a request without `tz`
    late = capture(desk)
    ok(dates(desk, late, due_date="2000-01-01"))
    due = capture(desk)
    ok(dates(desk, due, due_date="2999-12-31"))
    ids = [UUID(late), UUID(due)]
    with desk.hub.pool.connection() as connection:
        tasks, readers = board_view._rows(connection, UUID(desk.scene.reader.id), ids)
        assert board_view._rows(connection, UUID(desk.scene.reader.id), []) == ([], [])
    assert [row["task_id"] for row in tasks] == [late, due]
    assert [(item["task_id"], item["overdue"]) for item in readers] == [(late, True), (due, False)]


def test_a_reopened_task_is_overdue_again(desk: Desk) -> None:
    set_clock(desk, "2026-11-21T12:00:00.123Z")
    task = capture(desk)
    ok(dates(desk, task, due_date="2026-11-01"))
    ok(fields(desk, task, {"status": "completed"}))
    assert ok(desk.scene.reader.browser.get(f"/v1/tasks/{task}"))["reader"]["overdue"] is False
    ok(fields(desk, task, {"status": "todo"}))
    assert ok(desk.scene.reader.browser.get(f"/v1/tasks/{task}"))["reader"]["overdue"] is True


@pytest.mark.parametrize(
    ("moment", "zone", "day"),
    [
        # the days around the clock changes of Zurich (2026-03-29 and 2026-10-25) and of New York (2026-03-08)
        ("2026-03-28T22:59:59+00:00", "Europe/Zurich", date(2026, 3, 28)),
        ("2026-03-28T23:00:00+00:00", "Europe/Zurich", date(2026, 3, 29)),
        ("2026-03-29T21:59:59+00:00", "Europe/Zurich", date(2026, 3, 29)),
        ("2026-03-29T22:00:00+00:00", "Europe/Zurich", date(2026, 3, 30)),
        ("2026-10-24T21:59:59+00:00", "Europe/Zurich", date(2026, 10, 24)),
        ("2026-10-25T22:59:59+00:00", "Europe/Zurich", date(2026, 10, 25)),
        ("2026-10-25T23:00:00+00:00", "Europe/Zurich", date(2026, 10, 26)),
        ("2026-03-08T04:59:59+00:00", "America/New_York", date(2026, 3, 7)),
        ("2026-03-08T05:00:00+00:00", "America/New_York", date(2026, 3, 8)),
        ("2026-03-09T03:59:59+00:00", "America/New_York", date(2026, 3, 8)),
        ("2026-12-31T10:00:00+00:00", "Pacific/Kiritimati", date(2027, 1, 1)),
        ("2026-12-31T23:59:59+00:00", "UTC", date(2026, 12, 31)),
    ],
)
def test_the_reader_s_day_on_the_days_of_a_clock_change(moment: str, zone: str, day: date) -> None:
    found = reader.Reading(UTC if zone == "UTC" else ZoneInfo(zone), datetime.fromisoformat(moment))
    assert found.day == day
    assert reader.reading(zone, datetime.fromisoformat(moment)).day == day


def test_a_field_asked_outside_an_answer_has_no_day() -> None:
    with pytest.raises(RuntimeError):
        reader.current()
    seen: list[date] = []

    def field(_connection: Any, _user: UUID, tasks: Any) -> dict[UUID, Any]:
        seen.append(reader.current().day)
        return dict.fromkeys(tasks, True)

    task = UUID(int=1)
    reader.configure({"probe": field})
    options = reader.Reading(UTC, datetime(2026, 11, 21, 12, tzinfo=UTC))
    assert reader.readers(None, UUID(int=2), [task], options) == [{"task_id": str(task), "probe": True}]  # type: ignore[arg-type]
    assert seen == [date(2026, 11, 21)]
    with pytest.raises(RuntimeError):
        reader.current()


@switched_off
def test_switched_off_the_time_zone_is_a_parameter_no_route_has(desk: Desk) -> None:
    task = capture(desk)
    found = desk.scene.reader.browser.get(f"/v1/tasks/{task}", params={"tz": "UTC"}, **OFF)
    unknown = desk.scene.reader.browser.get(f"/v1/tasks/{task}", params={"nope": "UTC"}, **OFF)
    assert found.status_code == 400
    assert found.json()["error"] == unknown.json()["error"] == "request_invalid"
    plain = desk.scene.reader.browser.get(f"/v1/tasks/{task}", **OFF).json()
    assert "reader" not in plain
    listed = desk.scene.reader.browser.get(f"/v1/workgroups/{desk.wg}/tasks", params={"tz": "UTC"}, **OFF)
    assert listed.status_code == 400
