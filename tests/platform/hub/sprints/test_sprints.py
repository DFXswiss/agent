"""U-HUB-sprints (ADR-906 section 4, invariants 5 and 8; work package WM-07): a sprint's life - created on a Scrum
board, started with its days, completed, archived and restored -, its bounds and refusals, and the reads of sprints."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.workplan import store
from tests.platform.hub.sprints.support import (
    END,
    START,
    act,
    active,
    audited,
    board_of,
    get,
    new_id,
    ok,
    put_sprint,
    refusal,
    scrum,
    sprint_of,
    start,
    state,
    topic,
)
from tests.platform.hub.tasks.support import Desk


def test_a_sprint_is_created_numbered_and_read(desk: Desk) -> None:
    board, _topic = scrum(desk)
    first = new_id()
    created = ok(put_sprint(desk, first, board_id=board))["sprint"]
    assert (created["sprint_id"], created["board_id"], created["number"], created["state"]) == (
        first,
        board,
        1,
        "planned",
    )
    assert (created["start_date"], created["end_date"], created["started_at"], created["archived_at"]) == (
        None,
        None,
        None,
        None,
    )
    assert created["created_by"] == desk.scene.writer.id
    second = sprint_of(desk, board, start_date=START, end_date=END)
    read = ok(get(desk, f"/sprints/{second}"))["sprint"]
    assert (read["number"], read["start_date"], read["end_date"]) == (2, START, END)
    # a repetition changes nothing, and is no new number
    assert ok(put_sprint(desk, first, board_id=board))["sprint"] == created
    assert [row[3] for row in audited(desk, "sprint.put")] == [
        {"board_id": board, "number": 1, "start_date": None, "end_date": None, "created": True},
        {"board_id": board, "number": 2, "start_date": START, "end_date": END, "created": True},
    ]


def test_a_sprint_takes_only_a_live_scrum_board_of_the_organization(desk: Desk) -> None:
    topic_id = topic(desk)
    kanban, _found = board_of(desk, topic_id)
    assert refusal(put_sprint(desk, new_id(), board_id=kanban)) == (409, "conflict", {"reason": "board_not_scrum"})
    assert refusal(put_sprint(desk, new_id(), board_id=new_id())) == (
        400,
        "request_invalid",
        {"pointers": ["/board_id"]},
    )
    assert refusal(put_sprint(desk, new_id())) == (400, "request_invalid", {"pointers": ["/board_id"]})
    board, _topic = scrum(desk)
    assert ok(desk.scene.admin.browser.post(f"/v1/orgs/{desk.org}/boards/{board}/archive", json={}))
    assert refusal(put_sprint(desk, new_id(), board_id=board)) == (409, "conflict", {"reason": "archived"})
    # a sprint ID is a UUIDv7 the client chooses; another form is no sprint
    assert put_sprint(desk, "0193a000-0000-4000-8000-000000000001", board_id=board).status_code == 404


def test_a_new_sprint_never_takes_a_board_of_another_organization(desk: Desk) -> None:
    """A live Scrum board of another organization is no board of this one: `400` at `/board_id`, nothing stored."""
    foreign = new_id()
    desk.execute(
        "INSERT INTO hub.board (id, org_id, topic_id, mode, swimlane, position, created_by, created_at, updated_by,"
        " updated_at) VALUES (%s, %s, %s, 'scrum', 'none', 0, %s, now(), %s, now())",
        foreign,
        new_id(),
        topic(desk),
        new_id(),
        new_id(),
    )
    sprint = new_id()
    assert refusal(put_sprint(desk, sprint, board_id=foreign)) == (400, "request_invalid", {"pointers": ["/board_id"]})
    assert desk.rows("SELECT count(*) FROM hub.sprint WHERE id = %s", sprint) == [(0,)]


def test_the_id_of_another_organization_s_sprint_is_taken(desk: Desk) -> None:
    """An ID the client chose that a sprint of another organization holds is `409 id_conflict`, and that sprint stays
    as it was; a read of it is `404` like an unknown one."""
    board, _topic = scrum(desk)
    taken = new_id()
    desk.execute(
        "INSERT INTO hub.sprint (id, org_id, board_id, number, created_by, created_at)"
        " VALUES (%s, %s, %s, 7, %s, now())",
        taken,
        new_id(),
        board,
        new_id(),
    )
    assert refusal(put_sprint(desk, taken, board_id=board))[:2] == (409, "id_conflict")
    assert desk.rows("SELECT number FROM hub.sprint WHERE id = %s", taken) == [(7,)]
    assert get(desk, f"/sprints/{taken}").status_code == 404


def test_days_are_both_or_neither_in_order_and_bounded(desk: Desk) -> None:
    board, _topic = scrum(desk)
    sprint = sprint_of(desk, board)
    cases: list[tuple[dict[str, Any], str]] = [
        ({"start_date": START}, "/end_date"),
        ({"end_date": END}, "/start_date"),
        ({"start_date": END, "end_date": START}, "/end_date"),
        # the end one day before the start
        ({"start_date": "2026-11-17", "end_date": "2026-11-16"}, "/end_date"),
        ({"start_date": "2026-01-01", "end_date": "2027-01-02"}, "/end_date"),
        ({"start_date": "2026-02-30", "end_date": END}, "/start_date"),
        # the years 1900 to 2999 only
        ({"start_date": "1899-12-31", "end_date": "1900-01-05"}, "/start_date"),
        ({"start_date": "2999-12-30", "end_date": "3000-01-02"}, "/end_date"),
    ]
    for body, pointer in cases:
        response = put_sprint(desk, sprint, checked=False, **body)
        assert response.status_code == 400, (body, response.text)
        assert refusal(response) == (400, "request_invalid", {"pointers": [pointer]}), body
    # 366 days, the first and the last counted; one day; the first and the last day of the years
    longest = ok(put_sprint(desk, sprint, start_date="2026-01-01", end_date="2027-01-01"))["sprint"]
    assert (longest["start_date"], longest["end_date"]) == ("2026-01-01", "2027-01-01")
    for first, last in (("2026-11-16", "2026-11-16"), ("1900-01-01", "1900-01-14"), ("2999-12-18", "2999-12-31")):
        days = ok(put_sprint(desk, sprint, start_date=first, end_date=last))["sprint"]
        assert (days["start_date"], days["end_date"]) == (first, last)
    cleared = ok(put_sprint(desk, sprint, start_date=None, end_date=None))["sprint"]
    assert cleared["start_date"] is None
    assert refusal(put_sprint(desk, sprint, board_id=scrum(desk)[0])) == (
        400,
        "request_invalid",
        {"pointers": ["/board_id"]},
    )


def test_one_active_sprint_per_board(desk: Desk) -> None:
    board, _topic = scrum(desk)
    first = active(desk, board)
    second = sprint_of(desk, board)
    assert refusal(act(desk, second, "start", start_date=START, end_date=END)) == (
        409,
        "conflict",
        {"reason": "sprint_active"},
    )
    started = ok(get(desk, f"/sprints/{first}"))["sprint"]
    assert (started["state"], started["started_by"], started["start_date"]) == ("active", desk.scene.writer.id, START)
    # starting the active sprint again with its days changes nothing; other days or a closed sprint are refused
    assert start(desk, first)["sprint"] == started
    assert refusal(act(desk, first, "start", start_date=START, end_date="2026-11-30")) == (
        409,
        "conflict",
        {"reason": "state"},
    )
    # an active sprint keeps both days
    assert refusal(put_sprint(desk, first, start_date=None, end_date=None)) == (
        400,
        "request_invalid",
        {"pointers": ["/start_date"]},
    )
    moved = ok(put_sprint(desk, first, start_date=START, end_date="2026-12-06"))["sprint"]
    assert moved["end_date"] == "2026-12-06"
    assert [row[3] for row in audited(desk, "sprint.start")] == [
        {"board_id": board, "start_date": START, "end_date": END}
    ]


def test_a_sprint_starts_empty_and_completes_into_a_closed_sprint(desk: Desk) -> None:
    board, _topic = scrum(desk)
    sprint = active(desk, board)
    done = ok(act(desk, sprint, "complete"))
    assert (done["sprint"]["state"], done["moved"], done["to_backlog"]) == ("closed", 0, 0)
    assert done["sprint"]["completed_by"] == desk.scene.writer.id
    assert state(desk, sprint) == ("closed", False)
    # a closed sprint is not started, completed, archived or changed again
    assert refusal(act(desk, sprint, "complete")) == (409, "conflict", {"reason": "state"})
    assert refusal(act(desk, sprint, "start", start_date=START, end_date=END)) == (409, "conflict", {"reason": "state"})
    assert refusal(act(desk, sprint, "archive")) == (409, "conflict", {"reason": "state"})
    assert refusal(put_sprint(desk, sprint, start_date=START, end_date=END)) == (409, "conflict", {"reason": "closed"})
    assert [row[3] for row in audited(desk, "sprint.complete")] == [{"board_id": board, "to_sprint_id": None}]
    # the next sprint of the board can start now
    assert start(desk, sprint_of(desk, board))["sprint"]["state"] == "active"


def test_a_planned_sprint_is_archived_and_restored(desk: Desk) -> None:
    board, _topic = scrum(desk)
    sprint = sprint_of(desk, board)
    archived = ok(act(desk, sprint, "archive"))
    assert (archived["sprint"]["archived_by"], archived["to_backlog"]) == (desk.scene.writer.id, 0)
    assert ok(act(desk, sprint, "archive")) == archived  # a repetition changes nothing
    assert refusal(act(desk, sprint, "start", start_date=START, end_date=END)) == (
        409,
        "conflict",
        {"reason": "archived"},
    )
    assert refusal(put_sprint(desk, sprint, start_date=START, end_date=END)) == (
        409,
        "conflict",
        {"reason": "archived"},
    )
    restored = ok(act(desk, sprint, "unarchive"))
    assert (restored["sprint"]["archived_at"], restored["to_backlog"]) == (None, 0)
    assert ok(act(desk, sprint, "unarchive")) == restored
    running = active(desk, board)
    assert refusal(act(desk, running, "archive")) == (409, "conflict", {"reason": "state"})
    assert [row[2] for row in audited(desk, "sprint.archive")] == [sprint]
    assert [row[3] for row in audited(desk, "sprint.unarchive")] == [{"board_id": board}]


def test_the_sprints_of_a_board_are_listed_page_by_page(desk: Desk) -> None:
    board, _topic = scrum(desk)
    made = [sprint_of(desk, board) for _ in range(5)]
    start(desk, made[0])
    ok(act(desk, made[0], "complete"))
    ok(act(desk, made[4], "archive"))
    listed = ok(get(desk, f"/boards/{board}/sprints", limit="2"))
    assert ([s["number"] for s in listed["sprints"]], listed["next_before"], listed["total"]) == ([4, 3], 3, 4)
    rest = ok(get(desk, f"/boards/{board}/sprints", before="3"))
    assert ([s["number"] for s in rest["sprints"]], rest["next_before"]) == ([2, 1], None)
    everything = ok(get(desk, f"/boards/{board}/sprints", archived="true"))
    assert [s["sprint_id"] for s in everything["sprints"]] == made[::-1]
    closed = ok(get(desk, f"/boards/{board}/sprints", state="closed"))
    assert [s["sprint_id"] for s in closed["sprints"]] == [made[0]]
    path = f"/v1/orgs/{desk.org}/boards/{board}/sprints"
    for params in ({"state": "future"}, {"archived": "false"}, {"before": "0"}, {"before": "2001"}, {"limit": "201"}):
        response = desk.scene.reader.browser.get(path, params=params, extensions={"contract": False})
        assert response.status_code == 400, params
    assert get(desk, f"/boards/{new_id()}/sprints").status_code == 404


def test_a_count_of_thousands_of_digits_is_a_request_invalid(desk: Desk) -> None:
    """Every count of the sprints' routes answers its normal `400 request_invalid` for a number of 5000 digits, which
    the conversion to a number does not take (it raised and answered `503` through the shared helper before)."""
    board, _topic = scrum(desk)
    nines = "9" * 5000
    paths = (
        (f"/v1/orgs/{desk.org}/boards/{board}/sprints", "limit"),
        (f"/v1/orgs/{desk.org}/boards/{board}/sprints", "before"),
        (f"/v1/orgs/{desk.org}/boards/{board}/backlog/tasks", "limit"),
    )
    for path, name in paths:
        for text in (nines, "1" + "0" * 4299, "0" * 4400):
            response = desk.scene.reader.browser.get(path, params={name: text}, extensions={"contract": False})
            assert (response.status_code, response.json()["error"]) == (400, "request_invalid"), (path, name)
    # the largest numbers the routes take still pass the guard
    assert ok(get(desk, f"/boards/{board}/sprints", limit="200", before="2000"))["sprints"] == []
    assert ok(get(desk, f"/boards/{board}/backlog/tasks", limit="200"))["tasks"] == []


def test_the_bounds_of_a_board_s_sprints(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    board, _topic = scrum(desk)
    monkeypatch.setattr(store, "LIVE_SPRINTS", 2)
    first, _second = sprint_of(desk, board), sprint_of(desk, board)
    assert refusal(put_sprint(desk, new_id(), board_id=board)) == (
        413,
        "quota_exceeded",
        {"quota": {"scope": "board", "limit": 2, "used": 2}},
    )
    ok(act(desk, first, "archive"))
    third = sprint_of(desk, board)
    assert refusal(act(desk, first, "unarchive")) == (
        413,
        "quota_exceeded",
        {"quota": {"scope": "board", "limit": 2, "used": 2}},
    )
    monkeypatch.setattr(store, "STORED_SPRINTS", 3)
    ok(act(desk, third, "archive"))
    assert refusal(put_sprint(desk, new_id(), board_id=board)) == (
        413,
        "quota_exceeded",
        {"quota": {"scope": "board", "limit": 3, "used": 3}},
    )


def test_reading_is_a_member_s_and_planning_a_member_s_with_write(desk: Desk) -> None:
    board, _topic = scrum(desk)
    sprint = sprint_of(desk, board)
    # every member reads; an unknown or a malformed sprint is answered alike
    assert ok(get(desk, f"/sprints/{sprint}", desk.scene.reader))["sprint"]["sprint_id"] == sprint
    for missing in (new_id(), "x", "0" * 36):
        assert get(desk, f"/sprints/{missing}").status_code in (404, 400)
    outsider = desk.scene.world.user()
    assert get(desk, f"/sprints/{sprint}", outsider).status_code == 404
    # a write of a person who is no member is refused as every write of the organization is (`rights.require`)
    assert put_sprint(desk, new_id(), outsider, board_id=board).status_code == 403
    assert act(desk, sprint, "start", outsider, start_date=START, end_date=END).status_code == 403
    # a reader of the organization plans like every member (D-906-2): planning is the writers' of the tasks
    assert start(desk, sprint, desk.scene.reader)["sprint"]["state"] == "active"
