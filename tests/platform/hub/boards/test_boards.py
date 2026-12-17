"""U-HUB-boards (ADR-906 section 3, invariants 5 and 8; work package WM-05): the boards of a topic and their
configuration - the computed default board, a stored board written whole with its columns, status map and limits,
its archive, the bounds, and a board that shows a status that goes."""

from __future__ import annotations

from uuid import UUID

import pytest

from agent_hub.boards import store
from agent_hub.errors import HubError
from agent_hub.events import routes
from tests.platform.hub.boards.support import (
    Flow,
    assign,
    audited,
    board_of,
    column,
    get,
    ok,
    put_board,
    refusal,
    status,
    topic,
)
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk


def test_a_topic_without_a_board_has_the_computed_default_board(desk: Desk) -> None:
    topic_id = topic(desk)
    found = ok(get(desk, f"/topics/{topic_id}/boards"))
    assert (found["live"], found["archived"]) == (0, 0)
    (board,) = found["boards"]
    assert board["board_id"] == f"default-{topic_id}"
    assert board["computed"] is True
    assert [entry["column_id"] for entry in board["columns"]] == ["todo", "inProgress", "completed"]
    assert ok(get(desk, f"/boards/default-{topic_id}"))["board"] == board


def test_the_default_board_follows_the_topic_s_own_workflow(desk: Desk) -> None:
    flow = Flow(desk)
    review = new_id()
    flow.statuses.append(status(review, "inProgress"))
    flow.saved()
    topic_id = topic(desk)
    assert assign(desk, topic_id, flow.id).status_code == 200
    (board,) = ok(get(desk, f"/topics/{topic_id}/boards"))["boards"]
    assert [entry["column_id"] for entry in board["columns"]] == ["todo", "inProgress", review, "completed"]


def test_a_stored_board_is_written_whole_and_read(desk: Desk) -> None:
    topic_id = topic(desk)
    first, second = new_id(), new_id()
    board = new_id()
    response = put_board(
        desk,
        board,
        [column(first, "todo", "inProgress", wip_max=3), column(second, "completed")],
        topic_id=topic_id,
        swimlane="assignee",
    )
    found = ok(response)["board"]
    assert (found["board_id"], found["topic_id"], found["version"], found["swimlane"]) == (
        board,
        topic_id,
        1,
        "assignee",
    )
    assert [(entry["column_id"], entry["statuses"], entry["wip_max"]) for entry in found["columns"]] == [
        (first, ["todo", "inProgress"], 3),
        (second, ["completed"], None),
    ]
    assert found["unmapped"] == []
    assert ok(get(desk, f"/boards/{board}"))["board"] == found
    listed = ok(get(desk, f"/topics/{topic_id}/boards"))
    assert (listed["live"], [entry["board_id"] for entry in listed["boards"]]) == (1, [board])
    # the computed board has no address once a stored one is live
    assert get(desk, f"/boards/default-{topic_id}").status_code == 404
    (row,) = audited(desk, "board.put")
    assert row[2:] == (
        board,
        {
            "topic_id": topic_id,
            "version": 1,
            "mode": "kanban",
            "swimlane": "assignee",
            "estimate_unit": "tasks",
            "columns": 2,
            "created": True,
        },
    )
    # a change moves a status, archives a column and adds one; the old map row is ended, never deleted
    third = new_id()
    response = put_board(
        desk,
        board,
        [column(first, "todo"), column(second, archived=True), column(third, "inProgress", "completed")],
        version=1,
    )
    found = ok(response)["board"]
    assert [(entry["column_id"], entry["statuses"], entry["archived_at"] is None) for entry in found["columns"]] == [
        (first, ["todo"], True),
        (second, [], False),
        (third, ["inProgress", "completed"], True),
    ]
    ended = desk.rows(
        "SELECT count(*) FROM hub.board_column_status WHERE board_id = %s AND ended_at IS NOT NULL", board
    )
    assert ended == [(2,)]
    # the same body again changes nothing and audits nothing
    again = put_board(
        desk,
        board,
        [column(first, "todo"), column(second, archived=True), column(third, "completed", "inProgress")],
        version=2,
    )
    assert ok(again)["board"]["version"] == 2
    assert len(audited(desk, "board.put")) == 2


def test_the_statuses_a_board_shows_are_judged(desk: Desk) -> None:
    flow = Flow(desk)
    review, gone = new_id(), new_id()
    flow.statuses += [status(review, "inProgress"), status(gone, "inProgress")]
    flow.saved()
    flow.statuses[4] = status(gone, "inProgress", archived=True)
    flow.saved()
    topic_id = topic(desk)
    assert assign(desk, topic_id, flow.id).status_code == 200
    board = new_id()
    first, second = new_id(), new_id()

    def put(*columns: dict[str, object]) -> object:
        return refusal(put_board(desk, board, list(columns), topic_id=topic_id, checked=False))

    def pointer(path: str) -> tuple[int, str, dict[str, list[str]]]:
        return (400, "request_invalid", {"pointers": [path]})

    assert put(column(first, "todo"), column(second, "todo")) == pointer("/columns/1/statuses/0")
    assert put(column(first, gone)) == pointer("/columns/0/statuses/0")
    assert put(column(first, new_id())) == pointer("/columns/0/statuses/0")
    assert put(column(first, "nope")) == pointer("/columns/0/statuses/0")
    assert put(column(first, "x" * 36)) == pointer("/columns/0/statuses/0")
    assert put(column(first, "todo"), column(first, "completed")) == pointer("/columns/1/column_id")
    assert put(column(first, archived=True)) == pointer("/columns/0/archived")
    assert put(column(first, "todo", archived=True)) == pointer("/columns/0/archived")
    # a default status named by its ID is stored and answered as its category
    found = ok(put_board(desk, board, [column(first, flow.todo, review), column(second)], topic_id=topic_id))["board"]
    assert found["columns"][0]["statuses"] == ["todo", review]
    assert found["unmapped"] == ["inProgress", "completed"]
    stored_columns = [column(first, "todo"), column(second, "completed")]
    assert refusal(put_board(desk, board, stored_columns[:1], version=1)) == (
        400,
        "request_invalid",
        {"pointers": ["/columns"]},
    )
    assert refusal(put_board(desk, board, [column(first, archived=True), column(second, archived=True)], version=1))[
        :2
    ] == (
        400,
        "request_invalid",
    )
    archived = put_board(desk, board, [column(first, "todo"), column(second, archived=True)], version=1)
    assert ok(archived)["board"]["version"] == 2
    # an archived column stays archived
    assert refusal(put_board(desk, board, stored_columns, version=2)) == pointer("/columns/1/archived")


def test_the_head_of_a_board_is_judged(desk: Desk) -> None:
    topic_id, other = topic(desk), topic(desk)
    board, _found = board_of(desk, topic_id)
    shown = [column(new_id(), "todo")]
    assert refusal(put_board(desk, new_id(), shown)) == (400, "request_invalid", {"pointers": ["/topic_id"]})
    assert refusal(put_board(desk, new_id(), shown, topic_id=new_id())) == (
        400,
        "request_invalid",
        {"pointers": ["/topic_id"]},
    )
    assert refusal(put_board(desk, board, shown, topic_id=other, version=1)) == (
        400,
        "request_invalid",
        {"pointers": ["/topic_id"]},
    )
    assert refusal(put_board(desk, board, shown, version=0)) == (409, "version_conflict", {"expected": 1})
    assert put_board(desk, "not-an-id", shown, topic_id=topic_id).status_code == 404
    assert put_board(desk, "0193002d-0000-4000-8000-000000000042", shown, topic_id=topic_id).status_code == 404
    assert put_board(desk, new_id(), shown, topic_id=topic_id, actor=desk.scene.writer).status_code == 403
    taken = desk.rows("SELECT id FROM hub.board_column WHERE board_id = %s LIMIT 1", board)[0][0]
    assert refusal(put_board(desk, new_id(), [column(str(taken), "todo")], topic_id=topic_id))[:2] == (
        409,
        "id_conflict",
    )
    for body in ({"mode": "sprint"}, {"swimlane": "label"}):
        response = desk.scene.admin.browser.put(
            f"/v1/orgs/{desk.org}/boards/{new_id()}",
            json={
                "expected_version": 0,
                "topic_id": topic_id,
                "mode": "kanban",
                "swimlane": "none",
                "columns": shown,
                **body,
            },
            extensions={"contract": False},
        )
        assert refusal(response) == (400, "request_invalid", {"pointers": [f"/{next(iter(body))}"]})
    response = desk.scene.admin.browser.put(
        f"/v1/orgs/{desk.org}/boards/{new_id()}",
        json={
            "expected_version": 0,
            "topic_id": topic_id,
            "mode": "kanban",
            "swimlane": "none",
            "columns": [{"column_id": "x"}],
        },
        extensions={"contract": False},
    )
    assert refusal(response) == (400, "request_invalid", {"pointers": ["/columns/0/column_id"]})
    response = desk.scene.admin.browser.put(
        f"/v1/orgs/{desk.org}/boards/{new_id()}",
        json={"expected_version": 0, "topic_id": "x", "mode": "kanban", "swimlane": "none", "columns": shown},
        extensions={"contract": False},
    )
    assert refusal(response) == (400, "request_invalid", {"pointers": ["/topic_id"]})


def test_a_board_of_another_organization_is_unknown(desk: Desk) -> None:
    topic_id = topic(desk)
    board, _found = board_of(desk, topic_id)
    desk.execute("UPDATE hub.board SET org_id = gen_random_uuid() WHERE id = %s", board)
    assert get(desk, f"/boards/{board}").status_code == 404
    assert refusal(put_board(desk, board, [column(new_id(), "todo")], version=1))[:2] == (409, "id_conflict")
    assert desk.scene.admin.browser.post(f"/v1/orgs/{desk.org}/boards/{board}/archive", json={}).status_code == 404


@pytest.mark.parametrize(
    "path",
    ["/boards/nope", "/boards/default-", "/boards/default-nope", f"/boards/default-{'0' * 40}", "/boards/" + "x" * 300],
)
def test_a_board_address_out_of_form_is_unknown(desk: Desk, path: str) -> None:
    assert get(desk, path).status_code == 404


def test_a_long_board_address_never_reaches_the_parser_of_an_id(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    real = routes.parse_uuid

    def parse(text: str) -> object:
        seen.append(text)
        return real(text)

    monkeypatch.setattr(routes, "parse_uuid", parse)
    for text in ("x" * 300, store.DEFAULT + "0" * 37):
        with pytest.raises(HubError) as refused:
            store.parse_board(text)
        assert refused.value.code == "not_found"
    assert seen == []
    board = new_id()
    assert store.parse_board(board) == store.BoardRef(board=UUID(board))
    assert seen == [board]


def test_the_default_board_of_an_unknown_topic_is_unknown(desk: Desk) -> None:
    assert get(desk, f"/boards/default-{new_id()}").status_code == 404
    assert get(desk, f"/topics/{new_id()}/boards").status_code == 404


def test_archive_and_unarchive(desk: Desk) -> None:
    topic_id = topic(desk)
    board, _found = board_of(desk, topic_id)
    admin = desk.scene.admin.browser
    archived = ok(admin.post(f"/v1/orgs/{desk.org}/boards/{board}/archive", json={}))["board"]
    assert archived["archived_at"] is not None
    assert archived["version"] == 2
    # the topic has the computed default board again
    listed = ok(get(desk, f"/topics/{topic_id}/boards"))
    assert (listed["live"], listed["archived"], listed["boards"][0]["computed"]) == (0, 1, True)
    assert len(ok(get(desk, f"/topics/{topic_id}/boards", archived="true"))["boards"]) == 2
    answer = desk.scene.reader.browser.get(
        f"/v1/orgs/{desk.org}/topics/{topic_id}/boards", params={"archived": "yes"}, extensions={"contract": False}
    )
    assert refusal(answer) == (400, "request_invalid", {"pointers": ["/archived"]})
    # an archived board is written no more until its archive is taken back
    assert refusal(put_board(desk, board, [column(new_id(), "todo")], version=2)) == (
        409,
        "conflict",
        {"reason": "archived"},
    )
    assert ok(admin.post(f"/v1/orgs/{desk.org}/boards/{board}/archive", json={}))["board"]["version"] == 2
    restored = ok(admin.post(f"/v1/orgs/{desk.org}/boards/{board}/unarchive", json={}))["board"]
    assert restored["archived_at"] is None
    assert [entry[0:3] for entry in audited(desk, "board.archive")] == [("user", desk.scene.admin.id, board)]
    assert [entry[2] for entry in audited(desk, "board.unarchive")] == [board]
    assert admin.post(f"/v1/orgs/{desk.org}/boards/{new_id()}/archive", json={}).status_code == 404
    assert desk.scene.writer.browser.post(f"/v1/orgs/{desk.org}/boards/{board}/archive", json={}).status_code == 403


def test_the_bounds_of_boards_and_columns(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    topic_id = topic(desk)
    many = [column(new_id(), "todo")] + [column(new_id()) for _ in range(store.LIVE_COLUMNS)]
    assert refusal(put_board(desk, new_id(), many, topic_id=topic_id)) == (
        413,
        "quota_exceeded",
        {"quota": {"scope": "board", "limit": store.LIVE_COLUMNS, "used": store.LIVE_COLUMNS + 1}},
    )
    monkeypatch.setattr(store, "LIVE_BOARDS", 1)
    board, _found = board_of(desk, topic_id)
    assert refusal(put_board(desk, new_id(), [column(new_id(), "todo")], topic_id=topic_id))[:2] == (
        413,
        "quota_exceeded",
    )
    admin = desk.scene.admin.browser
    assert admin.post(f"/v1/orgs/{desk.org}/boards/{board}/archive", json={}).status_code == 200
    other, _found = board_of(desk, topic_id)
    assert refusal(admin.post(f"/v1/orgs/{desk.org}/boards/{board}/unarchive", json={}))[:2] == (413, "quota_exceeded")
    assert admin.post(f"/v1/orgs/{desk.org}/boards/{other}/archive", json={}).status_code == 200
    monkeypatch.setattr(store, "STORED_BOARDS", 2)
    assert refusal(put_board(desk, new_id(), [column(new_id(), "todo")], topic_id=topic_id))[:2] == (
        413,
        "quota_exceeded",
    )


def test_a_status_that_goes_leaves_no_board_naming_it(desk: Desk) -> None:
    flow = Flow(desk)
    review, check = new_id(), new_id()
    flow.statuses += [status(review, "inProgress"), status(check, "inProgress")]
    flow.saved()
    topic_id = topic(desk)
    assert assign(desk, topic_id, flow.id).status_code == 200
    first, second, third = new_id(), new_id(), new_id()
    board, _found = board_of(
        desk, topic_id, column(first, "todo"), column(second, review), column(third, "inProgress", check, "completed")
    )
    # `review` goes to `check`, which the board shows in another column: the row of `review` ends, nothing is added
    flow.statuses[3] = status(review, "inProgress", archived=True, move_to=check)
    flow.saved()
    found = ok(get(desk, f"/boards/{board}"))["board"]
    assert [entry["statuses"] for entry in found["columns"]] == [["todo"], [], ["inProgress", check, "completed"]]
    (row,) = audited(desk, "board.remap")
    assert row[1:] == (desk.scene.admin.id, board, {"cause": "status_archived", "ended": 1, "added": 0})
    # `check` goes to the default status, which the board shows already
    flow.statuses[3] = status(review, "inProgress", archived=True)
    flow.statuses[4] = status(check, "inProgress", archived=True)
    flow.saved()
    found = ok(get(desk, f"/boards/{board}"))["board"]
    assert [entry["statuses"] for entry in found["columns"]] == [["todo"], [], ["inProgress", "completed"]]


def test_a_status_that_goes_hands_its_column_to_the_status_that_takes_over(desk: Desk) -> None:
    flow = Flow(desk)
    review, check = new_id(), new_id()
    flow.statuses += [status(review, "inProgress"), status(check, "inProgress")]
    flow.saved()
    topic_id = topic(desk)
    assert assign(desk, topic_id, flow.id).status_code == 200
    first, second = new_id(), new_id()
    board, _found = board_of(desk, topic_id, column(first, "todo", "completed"), column(second, review))
    flow.statuses[3] = status(review, "inProgress", archived=True, move_to=check)
    flow.saved()
    found = ok(get(desk, f"/boards/{board}"))["board"]
    assert [entry["statuses"] for entry in found["columns"]] == [["todo", "completed"], [check]]
    assert found["unmapped"] == ["inProgress"]
    assert audited(desk, "board.remap")[0][3] == {"cause": "status_archived", "ended": 1, "added": 1}
    # the remap is a change of the stored board: its version moved on, and a PUT with the version before is refused
    assert found["version"] == 2
    stale = put_board(desk, board, [column(first, "todo", "completed"), column(second, review)], version=1)
    assert refusal(stale) == (409, "version_conflict", {"expected": 2})
    assert ok(get(desk, f"/boards/{board}"))["board"]["columns"][1]["statuses"] == [check]


def test_a_column_id_must_be_a_uuid7(desk: Desk) -> None:
    topic_id = topic(desk)
    for value in ("0193002d-0000-4000-8000-000000000042", "0193002D-0000-7000-8000-000000000042", "nope"):
        answer = put_board(desk, new_id(), [column(value, "todo")], topic_id=topic_id, checked=False)
        assert refusal(answer) == (400, "request_invalid", {"pointers": ["/columns/0/column_id"]})
    assert desk.rows("SELECT count(*) FROM hub.board") == [(0,)]


def test_a_topic_given_another_workflow_maps_its_boards(desk: Desk) -> None:
    old, new = Flow(desk), Flow(desk)
    review, step = new_id(), new_id()
    old.statuses.append(status(review, "inProgress"))
    new.statuses.append(status(step, "inProgress"))
    old.saved()
    new.saved()
    topic_id, other_topic = topic(desk), topic(desk)
    assert assign(desk, topic_id, old.id).status_code == 200
    assert assign(desk, other_topic, old.id).status_code == 200
    first, second = new_id(), new_id()
    board, _found = board_of(desk, topic_id, column(first, "todo", "inProgress", "completed"), column(second, review))
    other, _found = board_of(desk, other_topic, column(new_id(), "todo", review))
    assert assign(desk, topic_id, new.id, {review: step}).status_code == 200
    found = ok(get(desk, f"/boards/{board}"))["board"]
    assert [entry["statuses"] for entry in found["columns"]] == [["todo", "inProgress", "completed"], [step]]
    assert audited(desk, "board.remap")[0][3] == {"cause": "workflow_change", "ended": 1, "added": 1}
    # the board of the other topic keeps its map
    assert ok(get(desk, f"/boards/{other}"))["board"]["columns"][0]["statuses"] == ["todo", review]
    # back to the built-in workflow: the status goes to its category, which the board shows already
    assert assign(desk, topic_id, None).status_code == 200
    found = ok(get(desk, f"/boards/{board}"))["board"]
    assert [entry["statuses"] for entry in found["columns"]] == [["todo", "inProgress", "completed"], []]


def test_reading_needs_a_member_and_writing_an_admin(desk: Desk) -> None:
    topic_id = topic(desk)
    outsider = desk.scene.world.user()
    assert outsider.browser.get(f"/v1/orgs/{desk.org}/topics/{topic_id}/boards").status_code == 404
    assert outsider.browser.get(f"/v1/orgs/{desk.org}/boards/default-{topic_id}").status_code == 404
