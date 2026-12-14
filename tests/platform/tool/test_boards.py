"""The agent tool's board and rank commands (ADR-906 section 3; work package WM-05; `agent_platform.boards`) against a
scripted hub: the paths the real-hub tests cannot reach - answers out of form, profiles that are locked or out of form,
arguments out of form, a change of a board's name or quick filters alone, a change of its mode alone, and lists over
several pages."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from agent_platform import boards
from agent_platform.errors import PlatformError

ORG = "0193a000-0000-7000-8000-000000000001"
TOPIC = "0193a000-0000-7000-8000-000000000018"
BOARD = "0193a000-0000-7000-8000-000000000051"
COLUMN = "0193a000-0000-7000-8000-000000000061"
OTHER = "0193a000-0000-7000-8000-000000000062"


class Hub:
    """A scripted hub: path prefix -> answer (a callable gets the body)."""

    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, str, Any]] = []

    def keys(self, org: str) -> object:
        return object()

    def call(self, method: str, path: str, body: Any = None) -> Any:
        self.calls.append((method, path, body))
        for prefix, answer in self.answers.items():
            if path.startswith(prefix):
                return answer(body) if isinstance(answer, Callable) else answer  # type: ignore[arg-type]
        raise AssertionError(path)


def _events(monkeypatch: pytest.MonkeyPatch, opened: list[Any]) -> list[Any]:
    """The organization's `board.profile` events as `open_item` answers them; the list of the profiles posted."""
    posted: list[Any] = []
    monkeypatch.setattr(boards, "scope_events", lambda _account, _org, _query: list(range(len(opened))))
    monkeypatch.setattr(boards, "open_item", lambda _account, _org, _scope, item, ring: opened[item])
    monkeypatch.setattr(boards, "seal", lambda _account, _org, _scope, kind, body, ref: (kind, body, ref))
    monkeypatch.setattr(boards, "post_event", lambda _account, event: posted.append(event))
    return posted


def _stored(**fields: Any) -> dict[str, Any]:
    board = {
        "board_id": BOARD,
        "topic_id": TOPIC,
        "mode": "kanban",
        "swimlane": "none",
        "version": 3,
        "computed": False,
        "columns": [
            {"column_id": COLUMN, "statuses": ["todo"], "wip_max": 4, "archived_at": None},
            {"column_id": OTHER, "statuses": [], "wip_max": None, "archived_at": "2026-12-14T08:00:00.000Z"},
        ],
    }
    return board | fields


def _refused(work: Callable[[], Any]) -> str:
    with pytest.raises(PlatformError) as refused:
        work()
    return str(refused.value.fields.get("reason"))


def test_an_answer_out_of_form_is_response_invalid() -> None:
    hub = Hub({"/v1/orgs/": ["no", "object"]})
    assert _refused(lambda: boards.board_list(hub, ORG, TOPIC)) == "response_invalid"  # type: ignore[arg-type]


def test_profiles_that_are_locked_unopened_or_out_of_form(monkeypatch: pytest.MonkeyPatch) -> None:
    _events(
        monkeypatch,
        [
            None,
            {"ref": BOARD, "locked": True, "body": None},
            {"ref": COLUMN, "body": {"name": "Team", "colour": "red"}},
            {"ref": OTHER, "body": {"name": "Team", "columns": {COLUMN: "To do"}, "quick_filters": [{"name": "Mine"}]}},
            {"ref": TOPIC, "body": "no object"},
        ],
    )
    found = boards.profiles(Hub({}), ORG)  # type: ignore[arg-type]
    assert found == {
        BOARD: None,
        COLUMN: None,
        OTHER: {"name": "Team", "columns": {COLUMN: "To do"}, "quick_filters": [{"name": "Mine"}]},
        TOPIC: None,
    }


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        '{"name": "x"}',
        '[{"name": "x", "colour": "red"}]',
        '[{"name": ""}]',
        "[3]",
        '[{"name": "x", "statuses": 3}]',
        '[{"name": "x", "statuses": [1]}]',
    ],
)
def test_columns_out_of_form_are_refused(text: str) -> None:
    assert _refused(lambda: boards._columns(text)) == "columns_invalid"


def test_the_statuses_of_a_column_as_a_list_or_one_text() -> None:
    found = boards._columns(
        '[{"name": "A", "statuses": "todo, inProgress,"}, {"name": "B", "statuses": ["completed"]}]'
    )
    assert [entry["statuses"] for entry in found] == [["todo", "inProgress"], ["completed"]]


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        '{"name": "x"}',
        "[" + ",".join(['{"name": "x", "query": "a"}'] * 11) + "]",
        "[3]",
        '[{"name": "x", "query": "a", "colour": "red"}]',
        '[{"name": "", "query": "a"}]',
        '[{"name": "x", "query": 3}]',
        '[{"name": "x", "query": ""}]',
        '[{"name": "x", "query": "' + "a" * 2001 + '"}]',
    ],
)
def test_quick_filters_out_of_form_are_refused(text: str) -> None:
    assert _refused(lambda: boards._filters(text)) == "quick_filters_invalid"


def test_quick_filters_keep_their_id_and_get_one() -> None:
    found = boards._filters(
        '[{"id": "f1", "name": "Mine", "query": "assignee = me", "pinned": true}, {"name": "All", "query": "a"}]'
    )
    assert found[0] == {"id": "f1", "name": "Mine", "query": "assignee = me", "pinned": True}
    assert found[1]["pinned"] is False
    assert found[1]["id"] != "f1"


def test_a_new_board_needs_its_topic_name_and_columns_and_a_name_in_form(monkeypatch: pytest.MonkeyPatch) -> None:
    _events(monkeypatch, [])
    hub = Hub({})

    def save(**fields: Any) -> Any:
        options = {"board": None, "topic": TOPIC, "name": "Team", "columns": "[]", "mode": None, "swimlane": None}
        return lambda: boards.board_save(hub, ORG, **(options | {"quick_filters": None} | fields))  # type: ignore[arg-type]

    assert _refused(save(topic=None)) == "board_needs_topic_name_columns"
    assert _refused(save(name=None)) == "board_needs_topic_name_columns"
    assert _refused(save(columns=None)) == "board_needs_topic_name_columns"
    assert _refused(save(name="two\nlines")) == "name_invalid"
    assert hub.calls == []


def test_names_in_a_locked_profile_are_never_overwritten(monkeypatch: pytest.MonkeyPatch) -> None:
    posted = _events(monkeypatch, [{"ref": BOARD, "locked": True, "body": None}])
    hub = Hub({f"/v1/orgs/{ORG}/boards/{BOARD}": {"board": _stored()}})
    refused = _refused(
        lambda: boards.board_save(
            hub,  # type: ignore[arg-type]
            ORG,
            board=BOARD,
            topic=None,
            name=None,
            columns=None,
            mode="scrum",
            swimlane=None,
            quick_filters=None,
        )
    )
    assert refused == "names_locked"
    assert posted == []
    assert [method for method, _path, _body in hub.calls] == ["GET"]


def test_a_mode_alone_keeps_the_columns_and_writes_no_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    posted = _events(monkeypatch, [{"ref": BOARD, "body": {"name": "Team", "columns": {COLUMN: "To do"}}}])
    stored = _stored()
    hub = Hub({f"/v1/orgs/{ORG}/boards/{BOARD}": lambda body: {"board": stored | ({"mode": "scrum"} if body else {})}})
    found = boards.board_save(
        hub,  # type: ignore[arg-type]
        ORG,
        board=BOARD,
        topic=None,
        name=None,
        columns=None,
        mode="scrum",
        swimlane=None,
        quick_filters=None,
    )
    put = [body for method, _path, body in hub.calls if method == "PUT"]
    assert put == [
        {
            "expected_version": 3,
            "mode": "scrum",
            "swimlane": "none",
            "columns": [
                {"column_id": COLUMN, "statuses": ["todo"], "wip_max": 4},
                {"column_id": OTHER, "statuses": [], "wip_max": None, "archived": True},
            ],
        }
    ]
    assert posted == []
    assert found["board"]["mode"] == "scrum"
    assert found["board"]["name"] == "Team"


def test_quick_filters_alone_write_only_the_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    posted = _events(monkeypatch, [{"ref": BOARD, "body": {"name": "Team", "columns": {COLUMN: "To do"}}}])
    hub = Hub({f"/v1/orgs/{ORG}/boards/{BOARD}": {"board": _stored()}})
    found = boards.board_save(
        hub,  # type: ignore[arg-type]
        ORG,
        board=BOARD,
        topic=None,
        name=None,
        columns=None,
        mode=None,
        swimlane=None,
        quick_filters='[{"id": "f1", "name": "Mine", "query": "assignee = me"}]',
    )
    assert [method for method, _path, _body in hub.calls] == ["GET"]
    filters = [{"id": "f1", "name": "Mine", "query": "assignee = me", "pinned": False}]
    assert posted == [
        ("board.profile", {"name": "Team", "columns": {COLUMN: "To do"}, "quick_filters": filters}, BOARD)
    ]
    assert found["board"]["quick_filters"] == filters


def test_quick_filters_of_a_board_without_a_name_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    posted = _events(monkeypatch, [])
    hub = Hub({f"/v1/orgs/{ORG}/boards/{BOARD}": {"board": _stored()}})
    refused = _refused(
        lambda: boards.board_save(
            hub,  # type: ignore[arg-type]
            ORG,
            board=BOARD,
            topic=None,
            name=None,
            columns=None,
            mode=None,
            swimlane=None,
            quick_filters="[]",
        )
    )
    assert refused == "name_invalid"
    assert posted == []


def test_a_list_over_several_pages_and_one_that_never_ends() -> None:
    pages = iter(
        [
            {"tasks": [{"task_id": "a"}], "next_cursor": "c1", "total": 2},
            {"tasks": [{"task_id": "b"}], "next_cursor": None, "total": 2},
        ]
    )
    hub = Hub({"/v1/orgs/": lambda _body: next(pages)})
    found, total = boards._pages(hub, "/v1/orgs/x/cards", "tasks", {})  # type: ignore[arg-type]
    assert (found, total) == ([{"task_id": "a"}, {"task_id": "b"}], 2)
    assert "cursor=c1" in hub.calls[1][1]

    endless = Hub({"/v1/orgs/": {"lanes": [{"lane": "none"}], "next_cursor": "again", "total": "many"}})
    found, total = boards._pages(endless, "/v1/orgs/x/lanes", "lanes", {})  # type: ignore[arg-type]
    assert len(found) == len(endless.calls) == boards.PAGES_MAX
    assert total is None
