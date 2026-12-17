"""The agent tool's commands of sprints, story points and the backlog against the real hub (ADR-906 section 4, work
package WM-07; `agent_platform.sprints`): a sprint saved with its sealed name and goal on a Scrum board, a task planned
by key with its points, the backlog, the start with its days, the board of the sprint, the health, the completion into
the next sprint, the archive, the refusals in their form - and the same commands on a hub with work management off."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from agent_hub import features
from agent_hub.workplan import store
from agent_platform import sprints
from tests.platform import feature_switches
from tests.platform.hub.conftest import HubDatabase

from .support import RealHub, pair, person, real_hub, run_ok


@pytest.fixture
def real_off(migrated_db: HubDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[RealHub]:
    monkeypatch.setattr(features, "switches", feature_switches.all_off)
    with real_hub(migrated_db, tmp_path) as served:
        yield served


def test_the_tool_s_bound_of_points_is_the_hub_s() -> None:
    assert sprints.POINTS_MAX == store.POINTS_MAX


def test_sprints_and_the_backlog_through_the_tool(real: RealHub) -> None:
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
    assert run_ok(tool, "topic", "key", "--org", org, "--topic", topic, "--set", "SEC")["key"] == "SEC"
    run_ok(tool, "topic", "keys-start", "--org", org, "--topic", topic)
    columns = '[{"name":"To do","statuses":"todo,inProgress"},{"name":"Done","statuses":"completed"}]'
    board = run_ok(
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
        "--mode",
        "scrum",
        "--unit",
        "points",
    )["board"]
    assert (board["mode"], board["estimate_unit"]) == ("scrum", "points")
    board_id = board["board_id"]
    first = run_ok(tool, "sprint", "save", "--org", org, "--board", board_id, "--name", "Sprint 1", "--goal", "Ship")
    sprint = first["sprint"]
    assert (sprint["name"], sprint["goal"], sprint["number"], sprint["state"]) == ("Sprint 1", "Ship", 1, "planned")
    second = run_ok(tool, "sprint", "save", "--org", org, "--board", board_id, "--name", "Sprint 2")["sprint"]
    # planned by key, with points; a task plan answers the task's handle and key
    planned = run_ok(tool, "task", "plan", "--task", "SEC-1", "--sprint", sprint["sprint_id"], "--points", "5")
    assert (planned["key"], planned["sprint_id"], planned["points"]) == ("SEC-1", sprint["sprint_id"], 5)
    run_ok(tool, "task", "plan", "--task", tasks[1], "--sprint", sprint["sprint_id"], "--points", "3")
    backlog = run_ok(tool, "board", "backlog", "--org", org, "--board", board_id)
    (section, later) = backlog["sprints"]
    assert (section["sprint"]["name"], section["count"], section["estimate"]) == ("Sprint 1", 2, 8)
    assert [card["key"] for card in backlog["backlog"]["tasks"]] == ["SEC-3"]
    assert later["sprint"]["name"] == "Sprint 2"
    part = run_ok(tool, "board", "backlog", "--org", org, "--board", board_id, "--sprint", sprint["sprint_id"])
    assert ([card["key"] for card in part["tasks"]], part["total"], part["estimate"]) == (["SEC-1", "SEC-2"], 2, 8)
    started = run_ok(
        tool,
        "sprint",
        "start",
        "--org",
        org,
        "--sprint",
        sprint["sprint_id"],
        "--start",
        "2026-11-16",
        "--end",
        "2026-11-29",
    )
    assert started["sprint"]["state"] == "active"
    view = run_ok(tool, "board", "view", "--org", org, "--board", board_id)
    assert (view["sprint"]["name"], view["summary"]["estimate"]) == ("Sprint 1", 8)
    shown = run_ok(tool, "sprint", "show", "--org", org, "--sprint", sprint["sprint_id"])
    assert (shown["health"]["estimate"]["total"], shown["health"]["tasks"]["total"]) == (8, 2)
    # a second start is refused in its form, with the hub's reason lifted
    code, refused = tool.run(
        "sprint", "start", "--org", org, "--sprint", second["sprint_id"], "--start", "2026-11-16", "--end", "2026-11-29"
    )
    assert (code != 0, refused["error"], refused.get("reason")) == (True, "hub_refused", "sprint_active")
    done = run_ok(
        tool, "sprint", "complete", "--org", org, "--sprint", sprint["sprint_id"], "--to", second["sprint_id"]
    )
    assert (done["sprint"]["state"], done["moved"], done["to_backlog"]) == ("closed", 2, 0)
    listed = run_ok(tool, "sprint", "list", "--org", org, "--board", board_id)
    assert [item["name"] for item in listed["sprints"]] == ["Sprint 2", "Sprint 1"]
    renamed = run_ok(tool, "sprint", "save", "--org", org, "--sprint", second["sprint_id"], "--goal", "Finish")
    assert (renamed["sprint"]["name"], renamed["sprint"]["goal"]) == ("Sprint 2", "Finish")
    archived = run_ok(tool, "sprint", "archive", "--org", org, "--sprint", second["sprint_id"])
    assert archived["to_backlog"] == 2
    run_ok(tool, "sprint", "unarchive", "--org", org, "--sprint", second["sprint_id"])
    out = run_ok(tool, "task", "plan", "--task", "SEC-1", "--points", "none")
    assert out["points"] is None


def test_the_tool_refuses_its_arguments(real: RealHub) -> None:
    ada = person(real, "Ada")
    pair(real, ada)
    tool = ada.tool
    for args, reason in (
        (("task", "plan", "--task", "0193a000-0000-7000-8000-000000000001", "--points", "1000"), "points_out_of_range"),
        (("task", "plan", "--task", "0193a000-0000-7000-8000-000000000001"), "plan_nothing"),
        (
            (
                "task",
                "plan",
                "--task",
                "0193a000-0000-7000-8000-000000000001",
                "--sprint",
                "0193a000-0000-7000-8000-000000000002",
                "--backlog",
            ),
            "plan_sprint_or_backlog",
        ),
        (("sprint", "save", "--org", "0193a000-0000-7000-8000-000000000001"), "sprint_needs_board_and_name"),
    ):
        code, refused = tool.run(*args)
        assert (code != 0, refused.get("reason")) == (True, reason), args


def test_switched_off_the_commands_end_with_one_refusal(real_off: RealHub) -> None:
    ada = person(real_off, "Ada")
    pair(real_off, ada)
    code, refused = ada.tool.run(
        "sprint",
        "list",
        "--org",
        "0193a000-0000-7000-8000-000000000001",
        "--board",
        "0193a000-0000-7000-8000-000000000002",
    )
    assert (code != 0, refused["error"], refused.get("reason")) == (True, "hub_refused", "work_management_off")
