"""The agent tool's commands of workflows, resolutions and statuses against the real hub (ADR-906 section 1, work
package WM-02; `agent_platform.workflows`): a workflow written from a file with its sealed names, the resolutions, the
workflow of a topic, the moves of a task and the hub's refusals as the tool reports them - and the same commands on a
hub that has work management switched off."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agent_hub import features
from agent_platform.errors import NEXT_FOR_REASON
from tests.platform import feature_switches
from tests.platform.hub.conftest import HubDatabase

from .support import Person, RealHub, pair, person, real_hub, run_ok

SPEC: dict[str, Any] = {
    "name": "Support",
    "statuses": [
        {"name": "Open", "category": "todo", "default": True},
        {"name": "Doing", "category": "inProgress", "default": True},
        {"name": "Done", "category": "completed", "default": True},
        {"name": "In review", "category": "inProgress"},
    ],
    "transitions": [
        {"from": None, "to": "In review", "name": "Review", "conditions": ["assignee_required"]},
        {"from": "in review", "to": "Done", "conditions": ["resolution_required"]},
        {"from": "Open", "to": "Doing"},
    ],
}


@pytest.fixture
def real_off(migrated_db: HubDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[RealHub]:
    """The real hub with every feature off, work management included (`feature_switches.all_off`, whatever the shipped
    file says)."""
    monkeypatch.setattr(features, "switches", feature_switches.all_off)
    with real_hub(migrated_db, tmp_path) as served:
        yield served


def setup(real: RealHub) -> tuple[Person, str, str]:
    ada = person(real, "Ada")
    pair(real, ada)
    org = str(
        run_ok(ada.tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Ada")["org_id"]
    )
    wg = str(run_ok(ada.tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Research")["wg_id"])
    return ada, org, wg


def _file(tmp_path: Path, spec: dict[str, Any], name: str = "workflow.json") -> str:
    path = tmp_path / name
    path.write_text(json.dumps(spec), encoding="utf-8")
    return str(path)


def _refused(ada: Person, *argv: str) -> dict[str, Any]:
    code, document = ada.tool.run(*argv)
    assert (code, document["ok"]) != (0, True), document
    return dict(document)


def test_a_workflow_from_a_file_to_a_moved_task(real: RealHub, tmp_path: Path) -> None:  # noqa: PLR0915
    ada, org, wg = setup(real)
    tool = ada.tool
    assert run_ok(tool, "workflow", "list", "--org", org)["workflows"] == []
    saved = run_ok(tool, "workflow", "save", "--org", org, "--file", _file(tmp_path, SPEC))["workflow"]
    flow = str(saved["workflow_id"])
    assert (saved["name"], saved["version"], saved["live_statuses"], saved["live_transitions"]) == ("Support", 1, 4, 3)
    assert [(row["name"], row["category"], row["category_default"]) for row in saved["statuses"]] == [
        ("Open", "todo", True),
        ("Doing", "inProgress", True),
        ("Done", "completed", True),
        ("In review", "inProgress", False),
    ]
    ids = {row["name"]: row["status_id"] for row in saved["statuses"]}
    assert [
        (row["name"], row["from_status_id"], row["to_status_id"], row["conditions"]) for row in saved["transitions"]
    ] == [
        ("Review", None, ids["In review"], ["assignee_required"]),
        (None, ids["In review"], ids["Done"], ["resolution_required"]),
        (None, ids["Open"], ids["Doing"], []),
    ]
    # the names are sealed for the organization and read back from the hub's events
    shown = run_ok(tool, "workflow", "show", "--org", org, "--workflow", flow)["workflow"]
    assert shown == saved
    listed = run_ok(tool, "workflow", "list", "--org", org)["workflows"]
    assert [(row["workflow_id"], row["name"], row["topics"]) for row in listed] == [(flow, "Support", 0)]
    # the next version: stored statuses and transitions are found by name and by their ends, a new status is added
    edited = {
        "name": "Support desk",
        "statuses": [*SPEC["statuses"], {"name": "Waiting", "category": "todo"}],
        "transitions": [*SPEC["transitions"], {"from": None, "to": "Waiting", "name": "Park"}],
    }
    again = run_ok(tool, "workflow", "save", "--org", org, "--workflow", flow, "--file", _file(tmp_path, edited))
    assert (again["workflow"]["version"], again["workflow"]["name"]) == (2, "Support desk")
    assert [row["status_id"] for row in again["workflow"]["statuses"]][:4] == [
        row["status_id"] for row in saved["statuses"]
    ]
    assert [row["transition_id"] for row in again["workflow"]["transitions"]][:3] == [
        row["transition_id"] for row in saved["transitions"]
    ]
    waiting = again["workflow"]["statuses"][4]["status_id"]

    # resolutions
    wont = run_ok(tool, "resolution", "save", "--org", org, "--name", "Won't do")["resolution"]
    fixed = run_ok(tool, "resolution", "save", "--org", org, "--name", "Fixed")["resolution"]
    assert (wont["name"], wont["position"], fixed["position"]) == ("Won't do", 0, 1)
    renamed = run_ok(
        tool, "resolution", "save", "--org", org, "--resolution", fixed["resolution_id"], "--name", "Solved"
    )
    assert renamed["resolution"] == {"resolution_id": fixed["resolution_id"], "name": "Solved", "names_locked": False}
    moved = run_ok(tool, "resolution", "save", "--org", org, "--resolution", wont["resolution_id"], "--position", "5")
    assert (moved["resolution"]["position"], moved["resolution"]["name"]) == (5, "Won't do")
    assert [row["name"] for row in run_ok(tool, "resolution", "list", "--org", org)["resolutions"]] == [
        "Solved",
        "Won't do",
    ]
    gone = run_ok(tool, "resolution", "archive", "--org", org, "--resolution", wont["resolution_id"])["resolution"]
    assert gone["archived_at"] is not None
    assert gone["name"] == "Won't do"
    assert len(run_ok(tool, "resolution", "list", "--org", org)["resolutions"]) == 1
    assert len(run_ok(tool, "resolution", "list", "--org", org, "--archived")["resolutions"]) == 2
    back = run_ok(tool, "resolution", "unarchive", "--org", org, "--resolution", wont["resolution_id"])
    assert back["resolution"]["archived_at"] is None

    # the workflow of a topic
    topic = str(run_ok(tool, "topic", "create", "--org", org, "--name", "Security")["topic_id"])
    assert run_ok(tool, "topic", "work", "--org", org, "--topic", topic)["topic"] == {
        "keys": None,  # the start of the topic's keys (ADR-906 section 2, WM-03)
        "move_state": None,  # no change of its workflow left a task to move
        "topic_id": topic,
        "workflow_id": None,
    }
    assert run_ok(tool, "topic", "work", "--org", org) == {"ok": True, "org_id": org, "topics": [], "total": 0}
    given = run_ok(tool, "topic", "workflow", "--org", org, "--topic", topic, "--workflow", flow)
    assert given["topic"] == {"topic_id": topic, "workflow_id": flow}
    assert run_ok(tool, "topic", "work", "--org", org, "--workflow", flow)["topics"] == [given["topic"]]
    in_use = _refused(ada, "workflow", "archive", "--org", org, "--workflow", flow)
    assert (in_use["error"], in_use["reason"], in_use["hub_error"]) == ("hub_refused", "workflow_in_use", "conflict")
    assert in_use["next"] == NEXT_FOR_REASON[("hub_refused", "workflow_in_use")]

    # the moves of a task, judged by the hub
    task = str(run_ok(tool, "task", "capture", "--wg", wg, "--title", "Rotate the keys", "--topic", topic)["task_id"])
    moves = run_ok(tool, "task", "transitions", "--task", task)
    assert (moves["workflow_id"], moves["category"], moves["status_id"], moves["status_name"]) == (
        flow,
        "todo",
        ids["Open"],
        "Open",
    )
    assert [(row["name"], row["category"], row["blocked_by"]) for row in moves["transitions"]] == [
        ("Doing", "inProgress", []),
        ("In review", "inProgress", [{"condition": "assignee_required", "field": "assignee_id"}]),
        ("Waiting", "todo", []),
    ]
    blocked = _refused(ada, "task", "move", "--task", task, "--to", "In review")
    assert (blocked["error"], blocked["reason"], blocked["conditions"]) == (
        "hub_refused",
        "condition_failed",
        ["assignee_required"],
    )
    assert blocked["next"] == NEXT_FOR_REASON[("hub_refused", "condition_failed")]
    none = _refused(ada, "task", "move", "--task", task, "--to", "Done")
    assert (none["reason"], none["next"]) == (
        "transition_not_allowed",
        NEXT_FOR_REASON[("hub_refused", "transition_not_allowed")],
    )
    assert _refused(ada, "task", "move", "--task", task, "--to", "Nowhere")["reason"] == "status_unknown"
    run_ok(tool, "task", "edit", "--task", task, "--assignee", "me")
    in_review = run_ok(tool, "task", "move", "--task", task, "--to", "in review")
    assert (in_review["status"], in_review["status_id"], in_review["status_name"]) == (
        "inProgress",
        ids["In review"],
        "In review",
    )
    assert _refused(ada, "task", "move", "--task", task, "--to", ids["Done"])["conditions"] == ["resolution_required"]
    unknown = _refused(ada, "task", "move", "--task", task, "--to", "Done", "--resolution", "Later")
    assert unknown["reason"] == "resolution_unknown"
    done = run_ok(tool, "task", "move", "--task", task, "--to", "Done", "--resolution", "solved")
    assert (done["status"], done["state"], done["resolution_id"], done["status_id"]) == (
        "completed",
        "closed",
        fixed["resolution_id"],
        None,
    )
    assert run_ok(tool, "task", "move", "--task", task, "--to", "Done", "--resolution", "none")["resolution_id"] is None
    # `task edit --status` keeps moving a task to the default status of a category, with the same checks
    code, document = tool.run("task", "edit", "--task", task, "--status", "todo")
    assert (code != 0, document["hub_error"]) == (True, "conflict")
    parked = run_ok(tool, "task", "move", "--task", task, "--to", waiting)
    assert (parked["status"], parked["status_name"], parked["state"]) == ("todo", "Waiting", "idle")

    # back to the built-in default workflow, the status mapped by name; then the workflow can go
    assert (
        _refused(ada, "topic", "workflow", "--org", org, "--topic", topic, "--workflow", "default", "--map", "Waiting")[
            "reason"
        ]
        == "status_map_invalid"
    )
    assert (
        _refused(
            ada, "topic", "workflow", "--org", org, "--topic", topic, "--workflow", "default", "--map", "Nowhere=Open"
        )["reason"]
        == "status_map_invalid"
    )
    other = run_ok(tool, "workflow", "save", "--org", org, "--file", _file(tmp_path, {**SPEC, "name": "Other"}))
    target = str(other["workflow"]["workflow_id"])
    swapped = run_ok(
        tool, "topic", "workflow", "--org", org, "--topic", topic, "--workflow", target, "--map", "Waiting=Open"
    )
    assert swapped["topic"]["workflow_id"] == target
    after = run_ok(tool, "task", "transitions", "--task", task)
    assert (after["workflow_id"], after["status_name"]) == (target, "Open")
    assert run_ok(tool, "topic", "workflow", "--org", org, "--topic", topic, "--workflow", "default")["topic"] == {
        "topic_id": topic,
        "workflow_id": None,
    }
    built_in = run_ok(tool, "task", "transitions", "--task", task)
    assert (built_in["workflow_id"], built_in["status_name"]) == (None, None)
    assert [(row["name"], row["category"]) for row in built_in["transitions"]] == [
        (None, "inProgress"),
        (None, "completed"),
    ]
    archived = run_ok(tool, "workflow", "archive", "--org", org, "--workflow", flow)["workflow"]
    assert archived["archived_at"] is not None
    assert archived["name"] == "Support desk"
    assert [row["workflow_id"] for row in run_ok(tool, "workflow", "list", "--org", org)["workflows"]] == [target]
    assert len(run_ok(tool, "workflow", "list", "--org", org, "--archived")["workflows"]) == 2
    restored = run_ok(tool, "workflow", "unarchive", "--org", org, "--workflow", flow)["workflow"]
    assert restored["archived_at"] is None


def _search(ada: Person, org: str, query: str, *more: str) -> dict[str, Any]:
    return run_ok(ada.tool, "task", "search", "--org", org, "--query", query, *more)


def _found(answer: dict[str, Any]) -> list[str]:
    return [str(row["task_id"]) for row in answer["tasks"]]


def test_a_search_names_statuses_and_resolutions_by_their_names(
    real: RealHub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The query fields of this package (ADR-906 sections 1 and 6) through `task search` and the real hub: a status
    and a resolution named by their sealed names, the own status of a task in a default status empty, the time of the
    last status change, a count per own status - and the names of statuses and resolutions read only for a query
    that names one of them."""
    ada, org, wg = setup(real)
    tool = ada.tool
    saved = run_ok(tool, "workflow", "save", "--org", org, "--file", _file(tmp_path, SPEC))["workflow"]
    ids = {row["name"]: row["status_id"] for row in saved["statuses"]}
    topic = str(run_ok(tool, "topic", "create", "--org", org, "--name", "Security")["topic_id"])
    run_ok(tool, "topic", "workflow", "--org", org, "--topic", topic, "--workflow", str(saved["workflow_id"]))
    fixed = run_ok(tool, "resolution", "save", "--org", org, "--name", "Fixed")["resolution"]["resolution_id"]
    reviewed, parked, loose = (
        str(run_ok(tool, "task", "capture", "--wg", wg, "--title", title, *more)["task_id"])
        for title, more in (("Review", ("--topic", topic)), ("Parked", ("--topic", topic)), ("Loose", ()))
    )
    run_ok(tool, "task", "edit", "--task", reviewed, "--assignee", "me")
    run_ok(tool, "task", "move", "--task", reviewed, "--to", "In review")

    in_review = _search(ada, org, 'workflow_status = "in review"')
    assert _found(in_review) == [reviewed]
    assert in_review["plan"]["hub"] == {"where": {"field": "workflow_status", "op": "=", "value": ids["In review"]}}
    assert in_review["count"] == {"source": "hub", "total": 1}
    # a task in a default status holds no own status: the default status is asked by its category
    assert sorted(_found(_search(ada, org, "status = todo AND workflow_status IS EMPTY"))) == sorted([parked, loose])
    code, document = tool.run("task", "search", "--org", org, "--query", "workflow_status = Open")
    assert (code, document["reason"], document["problem"], document["field"]) == (
        1,
        "query_invalid",
        "value_unknown",
        "workflow_status",
    )
    grouped = _search(ada, org, "topic = Security", "--group-by", "workflow_status")
    assert grouped["count"]["groups"]["values"] == [
        {"value": None, "count": 1},
        {"value": ids["In review"], "count": 1},
    ] or grouped["count"]["groups"]["values"] == [
        {"value": ids["In review"], "count": 1},
        {"value": None, "count": 1},
    ]
    # a resolution by its name, and the client part over the rows reads the same columns
    run_ok(tool, "task", "move", "--task", reviewed, "--to", "Done", "--resolution", "Fixed")
    assert _found(_search(ada, org, "resolution = fixed")) == [reviewed]
    assert _found(_search(ada, org, f"resolution IN ({fixed}) OR title ~ zzz")) == [reviewed]
    assert _found(_search(ada, org, "status = completed AND resolution IS NOT EMPTY")) == [reviewed]
    assert set(_found(_search(ada, org, "status_changed >= startOfDay(-1d)"))) == {reviewed, parked, loose}
    assert _found(_search(ada, org, "status_changed > now()")) == []
    ordered = _search(ada, org, "ORDER BY status_changed DESC")
    assert _found(ordered)[0] == reviewed
    assert ordered["plan"]["client_order"] is False

    # the names of statuses and resolutions are read only for a query that names one
    def unread(*_args: object) -> dict[str, str]:
        raise AssertionError("not read")

    from agent_platform import workflows  # noqa: PLC0415 - the module whose readers are replaced

    monkeypatch.setattr(workflows, "status_names", unread)
    monkeypatch.setattr(workflows, "resolution_names", unread)
    assert len(_found(_search(ada, org, f"workflow_status = {ids['In review']} OR topic = Security"))) == 2


def test_switched_off_every_command_ends_with_the_sentence(real_off: RealHub, tmp_path: Path) -> None:
    ada, org, wg = setup(real_off)
    task = str(run_ok(ada.tool, "task", "capture", "--wg", wg, "--title", "Plan")["task_id"])
    sentence = {
        "ok": False,
        "error": "hub_refused",
        "reason": "work_management_off",
        "next": NEXT_FOR_REASON[("hub_refused", "work_management_off")],
    }
    some = "01930000-0000-7000-8000-000000000001"
    for argv in (
        ("workflow", "list", "--org", org),
        ("workflow", "show", "--org", org, "--workflow", some),
        ("workflow", "save", "--org", org, "--file", _file(tmp_path, SPEC)),
        ("workflow", "archive", "--org", org, "--workflow", some),
        ("workflow", "unarchive", "--org", org, "--workflow", some),
        ("resolution", "list", "--org", org),
        ("resolution", "save", "--org", org, "--name", "Fixed"),
        ("resolution", "archive", "--org", org, "--resolution", some),
        ("resolution", "unarchive", "--org", org, "--resolution", some),
        ("topic", "work", "--org", org),
        ("topic", "workflow", "--org", org, "--topic", some, "--workflow", "default"),
        ("task", "transitions", "--task", task),
        ("task", "move", "--task", task, "--to", "Done"),
    ):
        code, document = ada.tool.run(*argv)
        assert (code != 0, document) == (True, sentence), argv
    # the commands that exist keep working
    edited = run_ok(ada.tool, "task", "edit", "--task", task, "--status", "inProgress")
    assert edited["status"] == "inProgress"
