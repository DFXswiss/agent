"""U-HUB-tasks (ADR-906 section 6; work package WM-10): the hub part of a query against the shared vectors of the
query language - the same files the agent tool's parser, splitter and evaluator are tested against
(`tests/platform/tool/test_queryplan.py`), so that the hub over its tables and a client over the rows the hub answers
select the same tasks.

- `contracts/vectors/query/evaluate.json`: its rows are created in the real hub (`query_scene.build`) and compared
  with the rows the hub answers; every case marked `hub` selects the same rows through the task list and counts the
  same number through the counters, in the time zone of the case; every order marked `hub` is the order of the list,
  page by page.
- `contracts/vectors/query/split.json`: every hub tree a client sends is one the hub takes.
- `contracts/vectors/query/days.json`: the one rule of days (`agent_hub.tasks.days`).
- `contracts/query/fields.json`: its hub part is the hub's registry (`agent_hub.tasks.query.described`).
"""

from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.tasks import days, query
from tests.platform.contracts import harness as contracts
from tests.platform.hub.tasks import query_scene
from tests.platform.hub.tasks.support import Desk

EVALUATE = query_scene.load("evaluate.json")
SPLIT = query_scene.load("split.json")
DAYS = query_scene.load("days.json")
TASKS = [item["row"]["task_id"] for item in EVALUATE["rows"]]
TREE = contracts.StrictValidator(
    {"$ref": contracts.ID_BASE + "api/objects.json#/$defs/query_tree"}, registry=contracts.Contracts.load().registry
)
"""The schema of the hub's tree (`query_tree` of `contracts/api/objects.json`)."""


@pytest.fixture
def scene(desk: Desk) -> Desk:
    """The rows of the vector file in the test hub, at the time of the file."""
    found = query_scene.build(desk, EVALUATE["scene"])
    hub_rows = query_scene.placeholders(desk, [query_scene.carried(row) for row in found])
    assert hub_rows == [item["row"] for item in EVALUATE["rows"]]
    query_scene.at(desk, EVALUATE["reader"]["now"])
    return desk


def _listed(desk: Desk, tree: dict[str, Any], zone: str, **more: str) -> dict[str, Any]:
    params = {"query": json.dumps(query_scene.real(desk, tree)), "tz": zone, **more}
    response = desk.scene.writer.browser.get(f"/v1/workgroups/{desk.wg}/tasks", params=params)
    assert response.status_code == 200, (tree, response.text)
    return dict(response.json())


def test_the_vector_cases_name_what_they_are() -> None:
    assert len(EVALUATE["cases"]) > 150
    assert any(case["hub"] and not case["client"] for case in EVALUATE["cases"])
    assert any(not case["hub"] for case in EVALUATE["cases"])
    assert {case["tz"] for case in EVALUATE["cases"]} >= {"UTC", "Europe/Zurich", "America/New_York"}
    assert EVALUATE["reader"]["user"] == query_scene.U1


def test_the_hub_selects_the_rows_of_every_hub_case(scene: Desk) -> None:
    """The list and the counters of the hub select exactly the rows the clients select from the file's rows."""
    checked = 0
    for case in EVALUATE["cases"]:
        if not case["hub"]:
            continue
        tree = {"where": case["where"]}
        listed = _listed(scene, tree, case["tz"], limit="200")
        assert sorted(TASKS.index(row["task_id"]) for row in listed["tasks"]) == case["matches"], case["text"]
        params = {"query": json.dumps(query_scene.real(scene, tree)), "tz": case["tz"]}
        counted = scene.scene.writer.browser.get(f"/v1/orgs/{scene.org}/tasks/counts", params=params)
        assert counted.status_code == 200, counted.text
        assert counted.json()["total"] == len(case["matches"]), case["text"]
        checked += 1
    assert checked >= 90


def test_the_hub_lists_in_every_hub_order(scene: Desk) -> None:
    """`ORDER BY` over hub fields is the order of the list, also across pages (two rows a page)."""
    checked = 0
    for order in EVALUATE["orders"]:
        if not order["hub"]:
            continue
        tree = {"order": order["order"]}
        found: list[str] = []
        more: dict[str, str] = {}
        while True:
            page = _listed(scene, tree, "UTC", limit="2", **more)
            found += [row["task_id"] for row in page["tasks"]]
            if page["next_before"] is None:
                break
            more = {"before": page["next_before"]}
        assert [TASKS.index(task) for task in found] == order["tasks"], order["text"]
        checked += 1
    assert checked >= 8


def test_the_hub_takes_every_hub_tree_of_the_split_vectors(scene: Desk) -> None:
    """What a client sends after resolving and splitting is a tree of the hub's form."""
    checked = 0
    for case in SPLIT["cases"]:
        if "error" in case or not case["hub"]:
            continue
        assert not list(TREE.iter_errors(case["hub"])), case["text"]
        _listed(scene, case["hub"], "Europe/Zurich", limit="1")
        checked += 1
    assert checked >= 15


def _instant(case: dict[str, Any]) -> datetime:
    zone = ZoneInfo(case["tz"])
    if case["rule"] == "day_start":
        return days.day_start(date.fromisoformat(case["day"]), zone)
    now = datetime.fromisoformat(case["now"])
    if case["rule"] == "shifted":
        duration = days.parse_duration(case["duration"])
        assert duration is not None
        return days.shifted(now, zone, duration)
    return (days.start_of if case["rule"] == "start_of" else days.end_of)(case["unit"], now, zone)


def test_the_rule_of_days_follows_the_shared_vectors() -> None:
    assert {case["rule"] for case in DAYS["cases"]} == {"day_start", "shifted", "start_of", "end_of"}
    for case in DAYS["cases"]:
        assert format_time(_instant(case)) == case["instant"], case


def test_the_registry_is_the_hub_part_of_the_field_lists() -> None:
    """The contract file every parser reads says of the hub's fields and functions what the hub's registry says."""
    stated = json.loads((contracts.CONTRACTS / "query" / "fields.json").read_text(encoding="utf-8"))
    query.configure()
    assert query.described() == stated["hub"]
    # a field a list is ordered by or a count grouped by is in the rows, so a client can do the same with its scan
    for entry in stated["hub"]["fields"]:
        assert entry["row"] is not None or not (entry["order"] or entry["group"]), entry["name"]
