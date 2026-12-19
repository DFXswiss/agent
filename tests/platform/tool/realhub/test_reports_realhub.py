"""The agent tool's report commands against the real hub (ADR-906 section 7, work package WM-12;
`agent_platform.reports`): the burndown, the burnup and the velocity of a sprint of a Scrum board counting in points,
the cumulative flow and created against resolved of its topic, each the hub's figures after a pass of the job - and the
same commands on a hub with work management off."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from agent_hub import features
from agent_hub.reports import projection
from tests.platform import feature_switches
from tests.platform.hub.conftest import HubDatabase

from .support import RealHub, pair, person, real_hub, run_ok


@pytest.fixture
def real_off(migrated_db: HubDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[RealHub]:
    monkeypatch.setattr(features, "switches", feature_switches.all_off)
    with real_hub(migrated_db, tmp_path) as served:
        yield served


def _project(real: RealHub) -> None:
    while projection.run(real.harness.app.state.hub):
        pass


def test_the_reports_through_the_tool(real: RealHub) -> None:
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
        for title in ("One", "Two")
    ]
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
    )["board"]["board_id"]
    sprint = run_ok(tool, "sprint", "save", "--org", org, "--board", board, "--name", "Sprint 1")["sprint"]["sprint_id"]
    run_ok(tool, "task", "plan", "--task", tasks[0], "--sprint", sprint, "--points", "5")
    run_ok(tool, "task", "plan", "--task", tasks[1], "--sprint", sprint, "--points", "3")
    run_ok(tool, "sprint", "start", "--org", org, "--sprint", sprint, "--start", "2026-01-01", "--end", "2026-12-31")
    run_ok(tool, "sprint", "complete", "--org", org, "--sprint", sprint)
    _project(real)
    down = run_ok(tool, "report", "burndown", "--org", org, "--sprint", sprint)
    assert (down["report"]["unit"], down["report"]["figures"]["committed"]) == ("points", 8)
    assert len(down["report"]["days"]) == 365
    assert down["report"]["next_from"] is None
    later = run_ok(tool, "report", "burnup", "--org", org, "--sprint", sprint, "--from", "2026-12-01")
    assert [day["day"] for day in later["report"]["days"]][:1] == ["2026-12-01"]
    speed = run_ok(tool, "report", "velocity", "--org", org, "--board", board, "--limit", "3")
    assert [(item["committed"], item["completed"]) for item in speed["report"]["sprints"]] == [(8, 0)]
    shown = run_ok(tool, "report", "created", "--org", org, "--topic", topic)
    assert shown["report"]["figures"]["created"] == 2
    flow = run_ok(tool, "report", "flow", "--org", org, "--topic", topic)
    today = flow["report"]["days"][-1]["bands"]
    assert [(band["category"], band["count"]) for band in today] == [("todo", 2)]
    code, refused = tool.run("report", "flow", "--org", org, "--topic", topic, "--from", "2026-01-01")
    assert (code != 0, refused["error"]) == (True, "hub_refused")


def test_the_reports_on_a_hub_with_work_management_off(real_off: RealHub) -> None:
    ada = person(real_off, "Ada")
    pair(real_off, ada)
    code, refused = ada.tool.run(
        "report",
        "velocity",
        "--org",
        "0193a000-0000-7000-8000-000000000001",
        "--board",
        "0193a000-0000-7000-8000-000000000002",
    )
    assert code != 0
    assert refused["error"] == "hub_refused"
    assert "work_management_off" in str(refused), refused
