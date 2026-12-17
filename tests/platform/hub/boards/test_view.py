"""U-HUB-boards (ADR-906 section 3, invariants 2 and 7; work package WM-05): the board the hub computes - its columns
with their cards by rank, counts and WIP marks, its swimlanes, the full list of a column and of the lanes, and the hub
part of a query - always over the tasks the caller reads."""

from __future__ import annotations

import json

import pytest

from agent_hub.boards import view
from agent_hub.crypto.encoding import b64u_decode
from agent_hub.errors import HubError
from tests.platform.hub.boards.support import (
    Flow,
    assign,
    board_of,
    capture,
    column,
    fields,
    get,
    in_topic,
    move,
    ok,
    refusal,
    second_wg,
    status,
    task_of,
    topic,
)
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk


def _ids(cards: list[dict[str, object]]) -> list[object]:
    return [card["task_id"] for card in cards]


def test_the_default_board_shows_the_topic_s_tasks_by_status_and_rank(desk: Desk) -> None:
    topic_id = topic(desk)
    first, second, third = in_topic(desk, topic_id, 3)
    assert fields(desk, second, {"status": "inProgress"}).status_code == 200
    assert move(desk, third, before=first).status_code == 200
    found = ok(get(desk, f"/boards/default-{topic_id}/view"))
    assert found["board"]["computed"] is True
    columns = {entry["column_id"]: entry for entry in found["columns"]}
    assert _ids(columns["todo"]["cards"]) == [third, first]
    assert (columns["todo"]["count"], columns["inProgress"]["count"], columns["completed"]["count"]) == (2, 1, 0)
    # the estimate in the board's unit (WM-07): the computed default board counts in tasks and shows no sprint
    assert found["summary"] == {
        "total": 3,
        "estimate": 3,
        "by_category": {"todo": 2, "inProgress": 1, "completed": 0},
        "sprint": None,
    }
    assert found["sprint"] is None
    assert "lanes" not in found
    # the per-reader parts of every card stand beside the rows (`agent_hub.tasks.reader`)
    assert {reader["task_id"] for reader in found["readers"]} == {third, first, second}


def test_a_column_shows_its_first_cards_and_marks_its_limit(desk: Desk) -> None:
    topic_id = topic(desk)
    tasks = in_topic(desk, topic_id, view.CARDS + 2)
    first, second = new_id(), new_id()
    board, _found = board_of(desk, topic_id, column(first, "todo", wip_max=view.CARDS + 1), column(second, "completed"))
    found = ok(get(desk, f"/boards/{board}/view"))
    todo = found["columns"][0]
    assert (todo["count"], todo["wip_max"], todo["over_limit"]) == (view.CARDS + 2, view.CARDS + 1, True)
    assert _ids(todo["cards"]) == tasks[: view.CARDS]
    assert found["columns"][1]["over_limit"] is False
    # the full list of the column, page by page by rank, with the column's count
    page = ok(get(desk, f"/boards/{board}/columns/{first}/cards", limit="5"))
    assert (_ids(page["tasks"]), page["total"]) == (tasks[:5], view.CARDS + 2)
    rest = ok(get(desk, f"/boards/{board}/columns/{first}/cards", limit="50", cursor=page["next_cursor"]))
    assert (_ids(rest["tasks"]), rest["next_cursor"]) == (tasks[5:], None)
    assert get(desk, f"/boards/{board}/columns/{new_id()}/cards").status_code == 404
    assert get(desk, f"/boards/default-{topic_id}/columns/todo/cards").status_code == 404


def test_the_cards_of_the_computed_board_by_status_key(desk: Desk) -> None:
    topic_id = topic(desk)
    (task,) = in_topic(desk, topic_id, 1)
    found = ok(get(desk, f"/boards/default-{topic_id}/columns/todo/cards"))
    assert (_ids(found["tasks"]), found["total"], found["next_cursor"]) == ([task], 1, None)


def test_a_card_stands_where_its_status_goes(desk: Desk) -> None:
    flow = Flow(desk)
    review = new_id()
    flow.statuses.append(status(review, "inProgress"))
    flow.saved()
    topic_id = topic(desk)
    assert assign(desk, topic_id, flow.id).status_code == 200
    (task,) = in_topic(desk, topic_id, 1)
    first, second, third = new_id(), new_id(), new_id()
    board, _found = board_of(desk, topic_id, column(first, "todo"), column(second, review), column(third, "inProgress"))
    desk.execute("UPDATE hub.task SET status = 'inProgress', status_id = %s WHERE id = %s", review, task)
    assert _ids(ok(get(desk, f"/boards/{board}/view"))["columns"][1]["cards"]) == [task]
    # the status goes while the task waits for its move: the card stands in the column of the default status
    desk.execute("UPDATE hub.workflow_status SET archived_at = now(), move_to = NULL WHERE id = %s", review)
    columns = ok(get(desk, f"/boards/{board}/view"))["columns"]
    assert [entry["count"] for entry in columns] == [0, 0, 1]


def test_the_wip_count_is_the_hub_s_and_no_card_of_an_unreadable_task_appears(desk: Desk) -> None:
    """ADR-906 section 3 and section 12, invariant 2: the WIP count and mark of a column are the hub's over all tasks of
    the column, the same for every reader and under every filter - a number, the exception invariant 2 names; every
    other figure, every card and every lane is the reader's, and nothing of an unreadable task appears."""
    topic_id = topic(desk)
    (mine,) = in_topic(desk, topic_id, 1)
    hidden_wg = second_wg(desk)
    hidden = capture(desk, actor=desk.scene.admin, wg=hidden_wg)
    assert fields(desk, hidden, {"topic_id": topic_id, "urgency": "high"}, actor=desk.scene.admin).status_code == 200
    first = new_id()
    board, _found = board_of(
        desk, topic_id, column(first, "todo", "inProgress", "completed", wip_max=1), swimlane="urgency"
    )
    seen = ok(get(desk, f"/boards/{board}/view"))
    admin = ok(get(desk, f"/boards/{board}/view", actor=desk.scene.admin))
    for answer in (seen, admin):
        assert (answer["columns"][0]["wip_count"], answer["columns"][0]["over_limit"]) == (2, True)
    # the reader's figures, cards and lanes name only what the reader reads
    assert (seen["columns"][0]["count"], seen["summary"]["total"]) == (1, 1)
    assert _ids(seen["columns"][0]["cards"]) == [mine]
    assert seen["lanes"] == [{"key": "normal", "count": 1}]
    assert hidden not in json.dumps(seen)
    assert (admin["columns"][0]["count"], admin["summary"]["total"]) == (2, 2)
    cards = ok(get(desk, f"/boards/{board}/columns/{first}/cards"))
    assert (cards["total"], _ids(cards["tasks"])) == (1, [mine])
    assert ok(get(desk, f"/boards/{board}/lanes"))["lanes"] == [{"key": "normal", "count": 1}]
    # the WIP count takes no filter: a lane or a query changes the reader's figures, not the mark
    one = ok(get(desk, f"/boards/{board}/view", lane="high"))
    assert (one["columns"][0]["count"], one["columns"][0]["wip_count"], one["columns"][0]["over_limit"]) == (0, 2, True)


def test_a_column_at_its_limit_is_not_over_it(desk: Desk) -> None:
    """ADR-906 section 3: the mark warns of a column above its WIP limit; a count equal to the limit is no mark."""
    topic_id = topic(desk)
    in_topic(desk, topic_id, 2)
    board, _found = board_of(desk, topic_id, column(new_id(), "todo", "inProgress", "completed", wip_max=2))
    answer = ok(get(desk, f"/boards/{board}/view"))
    assert (answer["columns"][0]["wip_count"], answer["columns"][0]["over_limit"]) == (2, False)
    in_topic(desk, topic_id, 1)
    answer = ok(get(desk, f"/boards/{board}/view"))
    assert (answer["columns"][0]["wip_count"], answer["columns"][0]["over_limit"]) == (3, True)


@pytest.mark.parametrize("swimlane", ["assignee", "urgency", "epic"])
def test_swimlanes(desk: Desk, swimlane: str) -> None:
    topic_id = topic(desk)
    epic = task_of(desk, "epic")
    first, second, third = in_topic(desk, topic_id, 3)
    for task in (first, second):
        assert fields(desk, task, {"issue_type": "story", "parent_id": epic}).status_code == 200
    assert fields(desk, first, {"assignee_id": desk.scene.writer.id, "urgency": "high"}).status_code == 200
    assert fields(desk, second, {"assignee_id": desk.scene.writer.id, "urgency": "high"}).status_code == 200
    board, _found = board_of(desk, topic_id, column(new_id(), "todo", "inProgress", "completed"), swimlane=swimlane)
    found = ok(get(desk, f"/boards/{board}/view"))
    value = {"assignee": desk.scene.writer.id, "urgency": "high", "epic": epic}[swimlane]
    third_key = "normal" if swimlane == "urgency" else "none"
    assert found["lanes"] == [{"key": value, "count": 2}, {"key": third_key, "count": 1}]
    assert found["lanes_total"] == 2
    one = ok(get(desk, f"/boards/{board}/view", lane=value))
    assert _ids(one["columns"][0]["cards"]) == [first, second]
    other = ok(get(desk, f"/boards/{board}/view", lane=third_key))
    assert _ids(other["columns"][0]["cards"]) == [third]
    lanes = ok(get(desk, f"/boards/{board}/lanes", limit="1"))
    assert (lanes["lanes"], lanes["total"]) == ([{"key": value, "count": 2}], 2)
    rest = ok(get(desk, f"/boards/{board}/lanes", limit="1", cursor=lanes["next_cursor"]))
    assert (rest["lanes"], rest["next_cursor"]) == ([{"key": third_key, "count": 1}], None)


def test_a_board_without_lanes_answers_none(desk: Desk) -> None:
    topic_id = topic(desk)
    in_topic(desk, topic_id, 1)
    assert ok(get(desk, f"/boards/default-{topic_id}/lanes")) == {"lanes": [], "next_cursor": None, "total": 0}
    assert refusal(get(desk, f"/boards/default-{topic_id}/view", lane="none")) == (
        400,
        "request_invalid",
        {"pointers": ["/lane"]},
    )


@pytest.mark.parametrize(
    ("swimlane", "lane"),
    [
        ("urgency", "soon"),
        ("assignee", "nope"),
        ("epic", "x" * 36),
        # an ID in another form than the canonical one of 36 characters
        ("assignee", "0193002d00007000800000000000004a"),
        ("epic", "0193002d00007000800000000000004b"),
        # an ID in upper case is not the canonical form either
        ("assignee", "0193002D-0000-7000-8000-00000000004A"),
    ],
)
def test_a_lane_out_of_form_is_refused(desk: Desk, swimlane: str, lane: str) -> None:
    topic_id = topic(desk)
    board, _found = board_of(desk, topic_id, column(new_id(), "todo"), swimlane=swimlane)
    answer = get(desk, f"/boards/{board}/view", lane=lane)
    assert refusal(answer) == (400, "request_invalid", {"pointers": ["/lane"]})


@pytest.mark.parametrize("cursor", ["nope", "x" * 300, "W10", "eyJyYW5rIjoiMCJ9"])
def test_a_cursor_out_of_form_is_refused(desk: Desk, cursor: str) -> None:
    topic_id = topic(desk)
    board, found = board_of(desk, topic_id, column(new_id(), "todo"), swimlane="urgency")
    first = found["columns"][0]["column_id"]
    for path in (f"/boards/{board}/columns/{first}/cards", f"/boards/{board}/lanes"):
        answer = desk.scene.reader.browser.get(
            f"/v1/orgs/{desk.org}{path}", params={"cursor": cursor}, extensions={"contract": False}
        )
        assert refusal(answer) == (400, "request_invalid", {"pointers": ["/cursor"]})


def test_a_long_cursor_is_never_decoded(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def decode(text: str) -> bytes:
        seen.append(text)
        return b64u_decode(text)

    monkeypatch.setattr(view, "b64u_decode", decode)
    long = view.encode_cursor({"rank": "1" * 300})
    with pytest.raises(HubError) as refused:
        view.decode_cursor(long)
    assert (refused.value.code, seen) == ("request_invalid", [])
    short = view.encode_cursor({"rank": "1"})
    assert view.decode_cursor(short) == {"rank": "1"}
    assert seen == [short]


def test_a_card_cursor_names_a_readable_card_and_never_a_rank(desk: Desk) -> None:
    """The cursor of a column's cards names the page's last card; one that names anything else - another key beside
    it, an ID out of its canonical form, no task, a task of a workgroup the reader cannot read - is refused like any
    cursor out of form."""
    topic_id = topic(desk)
    board, found = board_of(desk, topic_id, column(new_id(), "todo"))
    first = found["columns"][0]["column_id"]
    tasks = in_topic(desk, topic_id, 2)
    page = ok(get(desk, f"/boards/{board}/columns/{first}/cards", limit="1"))
    assert view.decode_cursor(page["next_cursor"]) == {"id": tasks[0]}
    hidden = capture(desk, actor=desk.scene.admin, wg=second_wg(desk))
    for data in ({"id": tasks[0], "rank": "1"}, {"id": tasks[0].upper()}, {"id": new_id()}, {"id": hidden}):
        answer = get(desk, f"/boards/{board}/columns/{first}/cards", cursor=view.encode_cursor(data))
        assert refusal(answer) == (400, "request_invalid", {"pointers": ["/cursor"]})


@pytest.mark.parametrize("data", [{"e": 2, "n": 1, "k": "a"}, {"e": 0, "n": 0, "k": "a"}, {"e": 0, "n": 1, "k": 1}])
def test_a_lane_cursor_out_of_range_is_refused(desk: Desk, data: dict[str, object]) -> None:
    topic_id = topic(desk)
    board, _found = board_of(desk, topic_id, column(new_id(), "todo"), swimlane="urgency")
    answer = get(desk, f"/boards/{board}/lanes", cursor=view.encode_cursor(data))
    assert refusal(answer) == (400, "request_invalid", {"pointers": ["/cursor"]})


def test_the_query_filters_every_figure(desk: Desk) -> None:
    topic_id = topic(desk)
    first, second = in_topic(desk, topic_id, 2)
    assert fields(desk, second, {"urgency": "urgent"}).status_code == 200
    tree = json.dumps({"where": {"field": "priority", "op": "=", "value": "urgent"}})
    found = ok(get(desk, f"/boards/default-{topic_id}/view", query=tree))
    assert (found["summary"]["total"], _ids(found["columns"][0]["cards"])) == (1, [second])
    cards = ok(get(desk, f"/boards/default-{topic_id}/columns/todo/cards", query=tree, tz="Europe/Zurich"))
    assert _ids(cards["tasks"]) == [second]
    ordered = json.dumps({"order": [{"field": "status_changed", "dir": "asc"}]})
    assert refusal(get(desk, f"/boards/default-{topic_id}/view", query=ordered)) == (
        400,
        "request_invalid",
        {"pointers": ["/query/order"]},
    )
    assert first


def test_an_archived_column_and_an_empty_board(desk: Desk) -> None:
    topic_id = topic(desk)
    first, second = new_id(), new_id()
    board, _found = board_of(desk, topic_id, column(first, "todo"), column(second, "completed"))
    response = desk.scene.admin.browser.put(
        f"/v1/orgs/{desk.org}/boards/{board}",
        json={
            "expected_version": 1,
            "mode": "kanban",
            "swimlane": "none",
            "columns": [column(first, "todo"), column(second, archived=True)],
        },
    )
    assert response.status_code == 200, response.text
    found = ok(get(desk, f"/boards/{board}/view"))
    assert [entry["column_id"] for entry in found["columns"]] == [first]
    assert (found["columns"][0]["cards"], found["readers"], found["summary"]["total"]) == ([], [], 0)
    assert get(desk, f"/boards/{board}/columns/{second}/cards").status_code == 404


def test_reading_needs_a_member(desk: Desk) -> None:
    topic_id = topic(desk)
    outsider = desk.scene.world.user()
    for path in ("view", "lanes", "columns/todo/cards"):
        assert outsider.browser.get(f"/v1/orgs/{desk.org}/boards/default-{topic_id}/{path}").status_code == 404
