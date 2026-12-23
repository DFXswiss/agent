"""The agent tool's commands of issue types, the hierarchy and keys against the real hub (ADR-906 section 2, work
package WM-03; `agent_platform.issuetypes`, `agent_platform.taskkeys`): own types with their sealed names, the types
of a topic, a sealed key prefix, the start of keys with the adoption of a number list, a key wherever a command names
a task, the key beside the handle, the children of a task - and the same commands on a hub with work management off."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from agent_hub import features
from agent_platform.errors import NEXT_FOR_REASON
from tests.platform import feature_switches
from tests.platform.hub.conftest import HubDatabase

from .support import Person, RealHub, pair, person, real_hub, run_ok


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


def test_types_hierarchy_and_keys_through_the_tool(real: RealHub) -> None:  # noqa: PLR0915
    ada, org, wg = setup(real)
    tool = ada.tool
    listed = run_ok(tool, "type", "list", "--org", org)
    assert [row["issue_type"] for row in listed["built_in"]] == ["epic", "story", "task", "bug", "subtask"]
    assert listed["types"] == []
    saved = run_ok(tool, "type", "save", "--org", org, "--level", "epic", "--icon", "design", "--name", "Theme")
    theme = str(saved["type"]["type_id"])
    assert (saved["type"]["name"], saved["type"]["level"], saved["type"]["names_locked"]) == ("Theme", "epic", False)
    renamed = run_ok(tool, "type", "save", "--org", org, "--type", theme, "--name", "Initiative", "--color", "blue")
    assert (renamed["type"]["name"], renamed["type"]["color"]) == ("Initiative", "blue")
    assert [row["name"] for row in run_ok(tool, "type", "list", "--org", org)["types"]] == ["Initiative"]
    # the types a topic offers, an own type named by its name
    topic = str(run_ok(tool, "topic", "create", "--org", org, "--name", "Security")["topic_id"])
    offer = run_ok(tool, "topic", "types", "--org", org, "--topic", topic, "--offer", "story,subtask,initiative,-bug")
    assert (offer["topic"]["offered"], offer["topic"]["hidden"]) == (3, 1)
    assert offer["topic"]["types"][2]["name"] == "Initiative"
    # the list's version: the tool names the one it read; a stale one is refused and writes nothing
    assert offer["topic"]["version"] == 1
    code, stale = tool.run(
        "topic", "types", "--org", org, "--topic", topic, "--offer", "story,subtask,initiative,bug",
        "--expected-version", "0",
    )  # fmt: skip
    assert (code, stale["error"], stale["hub_error"]) == (1, "hub_refused", "version_conflict")
    kept = run_ok(tool, "topic", "types", "--org", org, "--topic", topic)["topic"]
    assert (kept["version"], kept["hidden"]) == (1, 1)
    again = run_ok(
        tool, "topic", "types", "--org", org, "--topic", topic, "--offer", "story,subtask,initiative,bug",
        "--expected-version", "1",
    )  # fmt: skip
    assert (again["topic"]["version"], again["topic"]["hidden"]) == (2, 0)
    # a tree of three levels: an own epic type, a story, a sub-task
    epic = str(run_ok(tool, "task", "capture", "--wg", wg, "--title", "Harden", "--topic", topic)["task_id"])
    story = str(run_ok(tool, "task", "capture", "--wg", wg, "--title", "Rotate", "--topic", topic)["task_id"])
    sub = str(run_ok(tool, "task", "capture", "--wg", wg, "--title", "Script", "--topic", topic)["task_id"])
    assert run_ok(tool, "task", "hierarchy", "--task", epic, "--type", "Initiative")["task"]["issue_type"] == "custom"
    assert (
        run_ok(tool, "task", "hierarchy", "--task", story, "--type", "story", "--parent", epic)["task"]["parent_id"]
        == epic
    )
    # keys: a prefix sealed by the tool, the start numbers the tasks by creation
    assert run_ok(tool, "topic", "key", "--org", org, "--topic", topic, "--set", "SEC")["key"] == "SEC"
    bad = tool.run("topic", "key", "--org", org, "--topic", topic, "--set", "sec")[1]
    assert (bad["error"], bad["reason"]) == ("invalid_argument", "key_invalid")
    started = run_ok(tool, "topic", "keys-start", "--org", org, "--topic", topic)
    assert started["keys"]["adopted"] == 0
    assert run_ok(tool, "task", "key", "--key", "SEC-2")["task"]["task_id"] == story
    assert run_ok(tool, "task", "key", "--key", "SEC-002")["task"]["key"] == "SEC-2"
    # a key wherever a command names a task: the sub-task gets its parent by key, the children are read by key
    assert (
        run_ok(tool, "task", "hierarchy", "--task", "SEC-3", "--type", "subtask", "--parent", "SEC-2")["task"][
            "parent_id"
        ]
        == story
    )
    children = run_ok(tool, "task", "children", "--task", "SEC-2")
    assert ([child["task_id"] for child in children["children"]], children["task"]["key"]) == ([sub], "SEC-2")
    assert children["children"][0]["key"] == "SEC-3"
    assert children["progress"] == {"total": 1, "todo": 1, "inProgress": 0, "completed": 0}
    # the key beside the handle in the objects of the base's commands
    shown = run_ok(tool, "task", "show", "--task", "SEC-1")["task"]
    assert (shown["task_id"], shown["key"], shown["number"]) == (epic, "SEC-1", 1)
    rows = run_ok(tool, "task", "list", "--wg", wg)["tasks"]
    assert {row["task_id"]: row["key"] for row in rows} == {epic: "SEC-1", story: "SEC-2", sub: "SEC-3"}
    # a renamed prefix keeps the former one resolving
    assert run_ok(tool, "topic", "key", "--org", org, "--topic", topic, "--set", "SAFE")["former_keys"] == ["SEC"]
    assert run_ok(tool, "task", "key", "--key", "SEC-2")["task"]["task_id"] == story
    assert run_ok(tool, "task", "key", "--key", "SAFE-2")["task"]["task_id"] == story
    missing = tool.run("task", "key", "--key", "SAFE-99")[1]
    assert missing["error"] == "not_found"
    # another topic cannot take a prefix the first one holds, also a former one
    other = str(run_ok(tool, "topic", "create", "--org", org, "--name", "Ops")["topic_id"])
    taken = tool.run("topic", "key", "--org", org, "--topic", other, "--set", "SEC")[1]
    assert (taken["error"], taken["reason"]) == ("invalid_argument", "key_taken")
    # a query names a task by its key
    found = run_ok(tool, "task", "search", "--org", org, "--query", "parent = SAFE-2")
    assert [row["task_id"] for row in found["tasks"]] == [sub]
    # `task link --to` takes a key as well (ADR-906 section 2: wherever a command names a task)
    linked = run_ok(tool, "task", "link", "--task", "SAFE-1", "--to", "SAFE-3", "--kind", "blocks")
    assert sub in str(linked)
    assert epic in str(linked)
    # every task object of these commands carries the handle and the key
    objects = [
        run_ok(tool, "task", "key", "--key", "SAFE-1")["task"],
        run_ok(tool, "task", "children", "--task", "SAFE-2")["task"],
        *run_ok(tool, "task", "children", "--task", "SAFE-2")["children"],
        run_ok(tool, "task", "hierarchy", "--task", "SAFE-1", "--color", "green")["task"],
        run_ok(tool, "task", "show", "--task", "SAFE-1")["task"],
        *run_ok(tool, "task", "list", "--wg", wg)["tasks"],
    ]
    for item in objects:
        assert item.get("key", "").startswith("SAFE-"), item
        assert "#" in str(item.get("handle") or item.get("agent")), item


def test_own_types_and_offers_through_the_tool_with_their_refusals(real: RealHub) -> None:
    ada, org, wg = setup(real)
    tool = ada.tool
    kept = str(
        run_ok(tool, "type", "save", "--org", org, "--level", "standard", "--icon", "feature", "--name", "Feature")[
            "type"
        ]["type_id"]
    )
    assert run_ok(tool, "type", "archive", "--org", org, "--type", kept)["type"]["archived_at"] is not None
    assert run_ok(tool, "type", "list", "--org", org)["types"] == []
    assert [row["name"] for row in run_ok(tool, "type", "list", "--org", org, "--archived")["types"]] == ["Feature"]
    assert run_ok(tool, "type", "unarchive", "--org", org, "--type", kept)["type"]["archived_at"] is None
    topic = str(run_ok(tool, "topic", "create", "--org", org, "--name", "Security")["topic_id"])
    read = run_ok(tool, "topic", "types", "--org", org, "--topic", topic)["topic"]
    assert (read["listed"], read["offered"]) == (False, 5)
    task = str(run_ok(tool, "task", "capture", "--wg", wg, "--title", "Plan")["task_id"])
    for argv, reason in (
        (("type", "save", "--org", org, "--name", "Lonely"), "type_needs_level_icon_name"),
        (("type", "save", "--org", org, "--level", "epic", "--icon", "epic", "--name", " "), "name_invalid"),
        (("topic", "types", "--org", org, "--topic", topic, "--offer", "story,,bug"), "offer_invalid"),
        (("topic", "types", "--org", org, "--topic", topic, "--offer", "Nobody"), "type_unknown"),
        (("topic", "key", "--org", org, "--topic", topic, "--set", "1X"), "key_invalid"),
        (("task", "hierarchy", "--task", task), "nothing_to_change"),
        (("task", "key", "--key", "sec-1"), "key_invalid"),
    ):
        code, document = tool.run(*argv)
        assert (code, document["error"], document.get("reason")) == (1, "invalid_argument", reason), argv


def test_an_existing_number_list_is_adopted(real: RealHub) -> None:
    """`topic keys-start --adopt <field>`: the dry run names the items and the notice of the tasks the tool cannot
    read; `--apply` starts the keys with them; values out of form and a number two tasks hold end the dry run."""
    ada, org, wg = setup(real)
    tool = ada.tool
    topic = str(run_ok(tool, "topic", "create", "--org", org, "--name", "Security")["topic_id"])
    run_ok(tool, "topic", "field", "add", "--org", org, "--topic", topic, "--name", "Ref", "--type", "text", "--unique")
    numbered = {}
    for title, ref in (("Seven", "SEC-007"), ("Twelve", "SEC-12"), ("None", None)):
        task = str(run_ok(tool, "task", "capture", "--wg", wg, "--title", title, "--topic", topic)["task_id"])
        if ref is not None:
            run_ok(tool, "task", "edit", "--task", task, "--field", f"Ref={ref}")
        numbered[title] = task
    dry = run_ok(tool, "topic", "keys-start", "--org", org, "--topic", topic, "--adopt", "Ref")
    assert dry["dry_run"] is True
    assert "notice" in dry
    assert sorted((item["task_id"], item["number"]) for item in dry["adopt"]) == sorted(
        [(numbered["Seven"], 7), (numbered["Twelve"], 12)]
    )
    assert dry["prefixes"] == ["SEC"]
    applied = run_ok(tool, "topic", "keys-start", "--org", org, "--topic", topic, "--adopt", "Ref", "--apply")
    assert (applied["dry_run"], applied["keys"]["adopted"]) == (False, 2)
    run_ok(tool, "topic", "key", "--org", org, "--topic", topic, "--set", "SEC")
    assert run_ok(tool, "task", "key", "--key", "SEC-7")["task"]["task_id"] == numbered["Seven"]
    assert run_ok(tool, "task", "key", "--key", "SEC-13")["task"]["task_id"] == numbered["None"]
    # a value out of form and a number two tasks hold
    other = str(run_ok(tool, "topic", "create", "--org", org, "--name", "Ops")["topic_id"])
    run_ok(tool, "topic", "field", "add", "--org", org, "--topic", other, "--name", "Ref", "--type", "text")
    for title, ref in (("A", "OPS-1"), ("B", "OPS-001"), ("C", "free text")):
        task = str(run_ok(tool, "task", "capture", "--wg", wg, "--title", title, "--topic", other)["task_id"])
        run_ok(tool, "task", "edit", "--task", task, "--field", f"Ref={ref}")
    code, refused = tool.run("topic", "keys-start", "--org", org, "--topic", other, "--adopt", "Ref")
    assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", "adopt_invalid")
    assert len(refused["unparsed"]) == 1
    assert len(refused["number_twice"]) == 2


def test_switched_off_every_command_ends_with_the_sentence(real_off: RealHub) -> None:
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
        ("type", "list", "--org", org),
        ("type", "save", "--org", org, "--level", "epic", "--icon", "epic", "--name", "Theme"),
        ("type", "archive", "--org", org, "--type", some),
        ("type", "unarchive", "--org", org, "--type", some),
        ("topic", "types", "--org", org, "--topic", some),
        ("topic", "key", "--org", org, "--topic", some),
        ("topic", "keys-start", "--org", org, "--topic", some),
        ("task", "hierarchy", "--task", task, "--type", "bug"),
        ("task", "children", "--task", task),
        ("task", "key", "--key", "SEC-1"),
        # a key where a command of the base names a task: the base command keeps its behaviour for an ID
        ("task", "show", "--task", "SEC-1"),
    ):
        code, document = ada.tool.run(*argv)
        assert (code, document) == (1, sentence), argv
    # the base's objects carry no key while the hub serves no work management
    shown = run_ok(ada.tool, "task", "show", "--task", task)["task"]
    assert "key" not in shown
