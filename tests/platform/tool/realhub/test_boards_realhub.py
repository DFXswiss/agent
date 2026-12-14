"""The agent tool's commands of boards and the rank against the real hub (ADR-906 section 3, work package WM-05;
`agent_platform.boards`): the computed default board, a board saved with its sealed names, columns, limits and quick
filters, the board the hub computes, the move of one and of several tasks by ID and by key, the handle and key beside
every task - and the same commands on a hub with work management off."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from agent_hub import features
from agent_platform.errors import NEXT_FOR_REASON
from tests.platform.hub.conftest import HubDatabase

from .support import RealHub, pair, person, real_hub, run_ok


@pytest.fixture
def real_off(migrated_db: HubDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[RealHub]:
    """The real hub in an environment where the versioned file has work management off (`stg`)."""

    def staging(_hub_url: str, path: Path = features.PATH) -> features.Switches:
        return features.load(path).of("stg")

    monkeypatch.setattr(features, "switches", staging)
    with real_hub(migrated_db, tmp_path) as served:
        yield served


def _shown(cards: list[dict[str, object]]) -> list[tuple[object, object]]:
    """`(key, position)` of each card in its order - the order and the positions, never a rank: the hub answers
    none."""
    assert all("rank" not in card for card in cards)
    return [(card["key"], card["position"]) for card in cards]


def test_boards_and_the_rank_through_the_tool(real: RealHub) -> None:
    ada = person(real, "Ada")
    pair(real, ada)
    tool = ada.tool
    org = str(
        run_ok(tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Ada")["org_id"]
    )
    wg = str(run_ok(tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Research")["wg_id"])
    topic = str(run_ok(tool, "topic", "create", "--org", org, "--name", "Security")["topic_id"])
    tasks = [
        str(run_ok(tool, "task", "capture", "--wg", wg, "--title", title, "--topic", topic)["task_id"])
        for title in ("One", "Two", "Three")
    ]
    # the computed default board
    listed = run_ok(tool, "board", "list", "--org", org, "--topic", topic)
    (default,) = listed["boards"]
    assert (default["computed"], default["name"], listed["live"]) == (True, None, 0)
    view = run_ok(tool, "board", "view", "--org", org, "--board", f"default-{topic}")
    todo = view["columns"][0]
    assert ([card["task_id"] for card in todo["cards"]], todo["count"]) == (tasks, 3)
    assert {card["handle"] for card in todo["cards"]} == {"#1", "#2", "#3"}
    # one task moved before another, several after one, by key once the topic has keys
    assert run_ok(tool, "topic", "key", "--org", org, "--topic", topic, "--set", "SEC")["key"] == "SEC"
    run_ok(tool, "topic", "keys-start", "--org", org, "--topic", topic)
    moved = run_ok(tool, "task", "rank", "--task", "SEC-3", "--before", "SEC-1")
    assert (moved["place"], moved["anchor"], _shown(moved["tasks"])) == ("before", tasks[0], [("SEC-3", 1)])
    many = run_ok(tool, "task", "rank", "--task", tasks[0], "--task", tasks[1], "--after", tasks[2])
    assert _shown(many["tasks"]) == [("SEC-1", 1), ("SEC-2", 2)]
    view = run_ok(tool, "board", "view", "--org", org, "--board", f"default-{topic}")
    assert _shown(view["columns"][0]["cards"]) == [("SEC-3", 1), ("SEC-1", 2), ("SEC-2", 3)]
    bad = tool.run("task", "rank", "--task", tasks[0])[1]
    assert (bad["error"], bad["reason"]) == ("invalid_argument", "rank_needs_before_or_after")
    # a stored board with its sealed names, limits and quick filters
    columns = json.dumps(
        [
            {"name": "Open", "statuses": ["todo", "inProgress"], "wip_max": 2},
            {"name": "Done", "statuses": ["completed"]},
        ]
    )
    filters = json.dumps([{"name": "Mine", "query": "assignee = currentUser()", "pinned": True}])
    saved = run_ok(
        tool,
        "board",
        "save",
        "--org",
        org,
        "--topic",
        topic,
        "--name",
        "Team",
        "--columns",
        columns,
        "--swimlane",
        "assignee",
        "--quick-filters",
        filters,
    )
    board = saved["board"]
    assert (board["name"], [column["name"] for column in board["columns"]]) == ("Team", ["Open", "Done"])
    assert board["quick_filters"][0]["name"] == "Mine"
    board_id = str(board["board_id"])
    shown = run_ok(tool, "board", "show", "--org", org, "--board", board_id)["board"]
    assert (shown["name"], shown["swimlane"], shown["columns"][0]["wip_max"]) == ("Team", "assignee", 2)
    view = run_ok(tool, "board", "view", "--org", org, "--board", board_id)
    assert (view["columns"][0]["name"], view["columns"][0]["over_limit"], view["lanes_total"]) == ("Open", True, 1)
    open_column = str(view["columns"][0]["column_id"])
    full = run_ok(tool, "board", "view", "--org", org, "--board", board_id, "--column", open_column)
    assert (full["total"], [card["key"] for card in full["cards"]]) == (3, ["SEC-3", "SEC-1", "SEC-2"])
    lanes = run_ok(tool, "board", "view", "--org", org, "--board", board_id, "--lanes")
    assert lanes["lanes"] == [{"key": "none", "count": 3}]
    # a rename keeps the columns, a new column list archives the one it leaves out
    keep = json.dumps(
        [{"column_id": open_column, "name": "Everything", "statuses": ["todo", "inProgress", "completed"]}]
    )
    renamed = run_ok(tool, "board", "save", "--org", org, "--board", board_id, "--name", "Team 2", "--columns", keep)
    assert renamed["board"]["name"] == "Team 2"
    assert [column["archived_at"] is None for column in renamed["board"]["columns"]] == [True, False]
    run_ok(tool, "board", "archive", "--org", org, "--board", board_id)
    assert run_ok(tool, "board", "list", "--org", org, "--topic", topic)["boards"][0]["computed"] is True
    run_ok(tool, "board", "unarchive", "--org", org, "--board", board_id)
    assert run_ok(tool, "board", "list", "--org", org, "--topic", topic)["live"] == 1


def test_switched_off_every_command_ends_with_the_sentence(real_off: RealHub) -> None:
    ada = person(real_off, "Ada")
    pair(real_off, ada)
    org = str(
        run_ok(ada.tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Ada")["org_id"]
    )
    some = "01930000-0000-7000-8000-000000000001"
    sentence = {
        "ok": False,
        "error": "hub_refused",
        "reason": "work_management_off",
        "next": NEXT_FOR_REASON[("hub_refused", "work_management_off")],
    }
    for argv in (
        ("board", "list", "--org", org, "--topic", some),
        ("board", "show", "--org", org, "--board", some),
        ("board", "save", "--org", org, "--board", some, "--name", "Team"),
        ("board", "archive", "--org", org, "--board", some),
        ("board", "unarchive", "--org", org, "--board", some),
        ("board", "view", "--org", org, "--board", some),
        ("task", "rank", "--task", some, "--before", some),
    ):
        assert ada.tool.run(*argv)[1] == sentence, argv
