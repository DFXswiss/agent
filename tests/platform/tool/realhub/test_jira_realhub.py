"""Tickets like in Jira with the agent tool on the real hub (ADR-455): custom fields of a topic and their values,
labels and the label filter, links between tasks, the history of a task, saved views and the bulk import (dry run,
apply, re-run, update, every error form), and the history through the tool's MCP server (`run`)."""

from __future__ import annotations

import itertools
import json
from pathlib import Path
from typing import Any

import pytest

from agent_hub.errors import HubError
from agent_hub.events import routes as hub_routes
from agent_hub.events import store as hub_store
from agent_hub.tasks import fields as hub_fields
from agent_platform import customfields, sessions
from agent_platform.errors import PlatformError

from ..test_mcp import INIT, call, stdio
from .support import Person, RealHub, pair, person, run_ok


def _setup(real: RealHub) -> tuple[Person, str, str, str]:
    ada = person(real, "Ada")
    pair(real, ada)
    org = str(
        run_ok(ada.tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Ada")["org_id"]
    )
    wg = str(run_ok(ada.tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Research")["wg_id"])
    topic = str(run_ok(ada.tool, "topic", "create", "--org", org, "--name", "Security")["topic_id"])
    return ada, org, wg, topic


def _fields(ada: Person, org: str, topic: str) -> dict[str, str]:
    """The fields of the list of ADR-455 section 5 (and a choice): name -> field ID."""
    for argv in (
        ("--name", "ID", "--type", "text", "--unique"),
        ("--name", "Dringlichkeit", "--type", "integer", "--min", "1", "--max", "10"),
        ("--name", "Aktiv", "--type", "bool"),
        ("--name", "Phase", "--type", "single", "--option", "Analysis", "--option", "Fix"),
    ):
        run_ok(ada.tool, "topic", "field", "add", "--org", org, "--topic", topic, *argv)
    listed = run_ok(ada.tool, "topic", "field", "list", "--org", org, "--topic", topic)
    return {field["name"]: field["id"] for field in listed["fields"]}


def _error(who: Person, *argv: str) -> tuple[object, object]:
    code, document = who.tool.run(*argv)
    assert (code, document["ok"]) == (1, False), (argv, document)
    return document["error"], document.get("reason")


def _refused(who: Person, *argv: str) -> dict[str, Any]:
    code, document = who.tool.run(*argv)
    assert (code, document["ok"], document["error"]) == (1, False, "invalid_argument"), (argv, document)
    found: dict[str, Any] = document
    return found


def _invite(real: RealHub, ada: Person, org: str, wg: str, name: str) -> Person:
    other = person(real, name)
    pair(real, other)
    invited = run_ok(ada.tool, "org", "invite", "--org", org, "--wg", f"{wg}:write")
    run_ok(other.tool, "org", "join", "--display-name", name, stdin=invited["invite_link"])
    return other


def test_field_refusals_and_label_changes(real: RealHub) -> None:
    """The refusals of field definitions and the changes of the organization's labels. A test of its own on a hub of
    its own: together with `test_custom_fields_and_labels` one person's requests outgrew the hub's limit of an agent
    (600 a minute, `agent_hub.http.limits`) on a fast run and were refused with `429 rate_limited`."""
    ada, org, _wg, topic = _setup(real)
    ids = _fields(ada, org, topic)
    assert list(ids) == ["ID", "Dringlichkeit", "Aktiv", "Phase"]
    for argv, reason in (
        (("--name", "id", "--type", "text"), "field_name_taken"),
        (("--name", "X", "--type", "integer", "--min", "5", "--max", "1"), "field_range_invalid"),
        (("--name", "X", "--type", "text", "--min", "1"), "field_range_invalid"),
    ):
        assert _error(ada, "topic", "field", "add", "--org", org, "--topic", topic, *argv) == (
            "invalid_argument",
            reason,
        )
    other_topic = "01930000-0000-7000-8000-000000000000"
    assert _error(ada, "topic", "field", "list", "--org", org, "--topic", other_topic) == ("not_found", "topic_unknown")
    assert _error(ada, "topic", "field", "edit", "--org", org, "--topic", topic, "--field", "Nope", "--name", "X") == (
        "invalid_argument",
        "field_unknown",
    )
    security = run_ok(ada.tool, "label", "create", "--org", org, "--name", "security", "--color", "red")
    run_ok(ada.tool, "label", "create", "--org", org, "--name", "ops")
    assert _error(ada, "label", "create", "--org", org, "--name", "OPS") == ("invalid_argument", "label_taken")
    run_ok(ada.tool, "label", "edit", "--org", org, "--label", "ops", "--archive")
    renamed = run_ok(ada.tool, "label", "edit", "--org", org, "--label", "security", "--color", "orange")
    assert (renamed["name"], renamed["color"], renamed["label_id"]) == ("security", "orange", security["label_id"])
    assert [(row["name"], row["archived"]) for row in run_ok(ada.tool, "label", "list", "--org", org)["labels"]] == [
        ("ops", True),
        ("security", False),
    ]
    assert _error(ada, "label", "edit", "--org", org, "--label", "ops") == ("invalid_argument", "nothing_to_change")
    plain = run_ok(ada.tool, "label", "edit", "--org", org, "--label", "ops", "--color", "", "--name", "Ops")
    assert (plain["name"], plain["color"], plain["archived"]) == ("Ops", None, True)
    # the label filter of the lists: for the one organization asked for a label it lacks is refused; over every
    # organization it matches nothing there
    assert _error(ada, "task", "list", "--org", org, "--label", "nope") == ("invalid_argument", "label_unknown")
    assert run_ok(ada.tool, "task", "overview", "--label", "nope")["tasks"] == []


def test_custom_fields_and_labels(real: RealHub) -> None:
    ada, org, wg, topic = _setup(real)
    ids = _fields(ada, org, topic)
    edited = run_ok(
        ada.tool,
        "topic",
        "field",
        "edit",
        "--org",
        org,
        "--topic",
        topic,
        "--field",
        "phase",
        "--add-option",
        "Review",
        "--rename-option",
        "Fix=Fixing",
        "--archive-option",
        "Analysis",
    )
    assert [(o["label"], o.get("archived", False)) for o in edited["field"]["options"]] == [
        ("Analysis", True),
        ("Fixing", False),
        ("Review", False),
    ]
    run_ok(ada.tool, "topic", "field", "edit", "--org", org, "--topic", topic, "--field", "Aktiv", "--archive")
    back = run_ok(
        ada.tool, "topic", "field", "edit", "--org", org, "--topic", topic, "--field", ids["Aktiv"], "--unarchive"
    )
    assert "archived" not in back["field"]
    # the labels of the tasks below: one offered, one archived (label changes: `test_field_refusals_and_label_changes`)
    security = run_ok(ada.tool, "label", "create", "--org", org, "--name", "security", "--color", "red")
    run_ok(ada.tool, "label", "create", "--org", org, "--name", "ops")
    run_ok(ada.tool, "label", "edit", "--org", org, "--label", "ops", "--archive")
    # a second workgroup without tasks of the topic: the uniqueness check reads it and finds none
    run_ok(ada.tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Elsewhere")

    first = run_ok(
        ada.tool,
        "task",
        "capture",
        "--wg",
        wg,
        "--title",
        "Rotate the keys",
        "--topic",
        topic,
        "--field",
        "ID=SEC-001",
        "--field",
        "Dringlichkeit=3",
        "--label",
        "security",
    )
    task = str(first["task_id"])
    assert {row["name"]: row["value"] for row in first["fields"]} == {
        "ID": "SEC-001",
        "Dringlichkeit": 3,
        "Aktiv": None,
        "Phase": None,
    }
    assert [label["name"] for label in first["labels"]] == ["security"]
    assert _error(
        ada, "task", "capture", "--wg", wg, "--title", "Twice", "--topic", topic, "--field", "ID= sec-001 "
    ) == ("invalid_argument", "unique_taken")
    edited_task = run_ok(
        ada.tool,
        "task",
        "edit",
        "--task",
        task,
        "--field",
        "Dringlichkeit=",
        "--field",
        "Aktiv=ja",
        "--field",
        "Phase=Fixing",
        "--field",
        "ID=SEC-001",
        "--label",
        "security",
    )
    assert {row["name"]: row["value"] for row in edited_task["fields"]} == {
        "ID": "SEC-001",
        "Dringlichkeit": None,
        "Aktiv": True,
        "Phase": "Fixing",
    }
    # a new unique value: the task's own old value does not count
    rekeyed = run_ok(ada.tool, "task", "edit", "--task", task, "--field", "ID=SEC-011")
    assert {row["name"]: row["value"] for row in rekeyed["fields"]}["ID"] == "SEC-011"
    run_ok(ada.tool, "task", "edit", "--task", task, "--field", "ID=SEC-001")
    for option, value, reason in (
        ("--field", "Dringlichkeit=11", "value_invalid"),
        ("--field", "Phase=Analysis", "option_archived"),
        ("--label", "ops", "label_archived"),
        ("--label", "nope", "label_unknown"),
        ("--field", "Nope=1", "field_unknown"),
    ):
        assert _error(ada, "task", "edit", "--task", task, option, value) == ("invalid_argument", reason), value
    shown = run_ok(ada.tool, "task", "show", "--task", task)["task"]
    assert ([label["name"] for label in shown["labels"]], shown["fields_locked"]) == (["security"], False)
    second = str(run_ok(ada.tool, "task", "capture", "--wg", wg, "--title", "Without topic")["task_id"])
    assert _error(ada, "task", "edit", "--task", second, "--field", "ID=SEC-002") == (
        "invalid_argument",
        "topic_missing",
    )
    run_ok(ada.tool, "task", "edit", "--task", second, "--label", "security")
    unlabelled = run_ok(ada.tool, "task", "edit", "--task", second, "--unlabel", "security")
    assert unlabelled["labels"] == []

    # the label filter of the lists and the dashboard
    def ids_of(*argv: str) -> list[str]:
        return [str(row["task_id"]) for row in run_ok(ada.tool, *argv)["tasks"]]

    assert ids_of("task", "list", "--wg", wg, "--label", "security") == [task]
    assert ids_of("task", "list", "--org", org, "--label", "SECURITY") == [task]
    assert ids_of("task", "overview", "--label", security["label_id"]) == [task]
    assert ids_of("task", "list", "--wg", wg, "--label", "ops") == []
    assert _error(ada, "task", "list", "--wg", wg, "--label", "nope") == ("invalid_argument", "label_unknown")
    # a moved task keeps its values: shown as fields of another topic
    run_ok(ada.tool, "task", "edit", "--task", task, "--topic", "none")
    moved = run_ok(ada.tool, "task", "show", "--task", task)["task"]
    assert {row["name"] for row in moved["fields"] if row["other_topic"]} == {"ID", "Aktiv", "Phase"}


def test_links_and_history(real: RealHub) -> None:
    ada, org, wg, topic = _setup(real)
    ids = _fields(ada, org, topic)
    one = str(run_ok(ada.tool, "task", "capture", "--wg", wg, "--title", "One", "--urgency", "high")["task_id"])
    two = str(run_ok(ada.tool, "task", "capture", "--wg", wg, "--title", "Two")["task_id"])
    made = run_ok(ada.tool, "task", "link", "--task", one, "--to", two, "--kind", "blocked-by")["link"]
    assert (made["relation"], made["other_task_id"], made["direction"]) == ("blocked-by", two, "in")
    run_ok(ada.tool, "task", "link", "--task", one, "--to", two, "--kind", "relates")
    # newest first, as the hub lists them
    seen = [
        (row["relation"], row["other_task_id"]) for row in run_ok(ada.tool, "task", "links", "--task", one)["links"]
    ]
    assert seen == [("relates", two), ("blocked-by", two)]
    other = [
        (row["relation"], row["other_task_id"]) for row in run_ok(ada.tool, "task", "links", "--task", two)["links"]
    ]
    assert other == [("relates", one), ("blocks", one)]
    assert _error(ada, "task", "link", "--task", one, "--to", one, "--kind", "relates") == (
        "invalid_argument",
        "link_self",
    )
    removed = run_ok(ada.tool, "task", "unlink", "--task", two, "--link", made["link_id"])
    assert (removed["task_id"], removed["link_id"], removed["removed"]) == (two, made["link_id"], True)
    assert _error(ada, "task", "unlink", "--task", two, "--link", made["link_id"]) == ("not_found", "link_unknown")

    run_ok(ada.tool, "task", "edit", "--task", one, "--title", "One, renamed", "--repo", "example-org/app")
    run_ok(ada.tool, "task", "edit", "--task", one, "--topic", topic, "--field", "ID=SEC-007", "--assignee", "me")
    run_ok(ada.tool, "task", "edit", "--task", one, "--field", "Phase=Fix", "--status", "completed")
    run_ok(ada.tool, "task", "edit", "--task", one, "--status", "inProgress")
    history = run_ok(ada.tool, "task", "history", "--task", one)
    assert (history["complete"], history["read_back_to"], history["unverified"]) == (True, None, 0)
    changes = [(e["field"], e["old"], e["new"], e["source"]) for e in history["entries"]]
    assert changes[0] == ("task", None, "captured", "audit")
    # oldest to newest, one set per command (the changes of one command share their moment)
    steps: list[set[tuple[Any, ...]]] = [
        {("urgency", None, "high", "audit"), ("title", None, "One", "event")},
        {("title", "One", "One, renamed", "event"), ("github_repo", None, "example-org/app", "event")},
        {("topic", None, "Security", "audit"), ("person", None, "Ada", "audit"), ("ID", None, "SEC-007", "event")},
        {
            ("Phase", None, "Fix", "event"),
            ("status", "todo", "completed", "audit"),
            ("state", "open", "closed", "audit"),
        },
        {("status", "completed", "inProgress", "audit")},
        {("state", "closed", "open", "audit")},
    ]
    places = [[changes.index(change) for change in step] for step in steps]
    for before, after in itertools.pairwise(places):
        assert max(before) < min(after), (before, after, changes)
    links = [e for e in history["entries"] if e["field"] == "link"]
    assert [(e["old"] is None, (e["new"] or e["old"])["relation"]) for e in links] == [
        (True, "blocked-by"),
        (True, "relates"),
        (False, "blocked-by"),
    ]
    assert all(e["by_agent"] for e in history["entries"] if e["source"] == "event")
    assert {e["actor"] for e in history["entries"]} == {"Ada"}
    assert ids["ID"] in {e["field_id"] for e in history["entries"]}
    trimmed = run_ok(ada.tool, "task", "history", "--task", one, "--limit", "2")
    assert len(trimmed["entries"]) == 2
    # the same through the MCP server
    replies, _stderr, code = stdio(ada.tool.env, [INIT, call(2, "run", {"args": ["task", "history", "--task", one]})])
    assert code == 0
    assert replies[1]["result"]["structuredContent"]["entries"] == history["entries"]


def _unreadable_link(ada: Person, bob: Person, task: str, unseen: str) -> None:
    """A link to a task Bob cannot read: his history names no ID of it, Ada's does."""
    run_ok(ada.tool, "task", "link", "--task", task, "--to", unseen, "--kind", "relates")
    seen = run_ok(bob.tool, "task", "history", "--task", task)["entries"]
    assert [entry["new"]["task_id"] for entry in seen if entry["field"] == "link"] == ["unreadable"]
    mine = run_ok(ada.tool, "task", "history", "--task", task)["entries"]
    assert [entry["new"]["task_id"] for entry in mine if entry["field"] == "link"] == [unseen]


def test_saved_views(real: RealHub) -> None:
    ada, org, wg, topic = _setup(real)
    ids = _fields(ada, org, topic)
    bob = _invite(real, ada, org, wg, "Bob")
    label_id = run_ok(ada.tool, "label", "create", "--org", org, "--name", "security")["label_id"]
    for key, urgency in (("SEC-002", "low"), ("SEC-010", "high"), ("SEC-001", "urgent")):
        run_ok(
            ada.tool,
            "task",
            "capture",
            "--wg",
            wg,
            "--title",
            f"Task {key}",
            "--topic",
            topic,
            "--urgency",
            urgency,
            "--field",
            f"ID={key}",
            "--label",
            "security",
        )
    elsewhere = str(run_ok(ada.tool, "task", "capture", "--wg", wg, "--title", "Elsewhere")["task_id"])
    # Bob reads only the first workgroup: his uniqueness check skips the second one
    hidden = str(run_ok(ada.tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Hidden")["wg_id"])
    unseen = run_ok(
        ada.tool, "task", "capture", "--wg", hidden, "--title", "Hidden", "--topic", topic, "--field", "ID=SEC-900"
    )
    _unreadable_link(ada, bob, elsewhere, str(unseen["task_id"]))
    bobs = run_ok(
        bob.tool, "task", "capture", "--wg", wg, "--title", "Bob's", "--topic", topic, "--field", "ID=SEC-900"
    )
    run_ok(bob.tool, "task", "close", "--task", str(bobs["task_id"]))
    columns = f"field:{ids['ID']},title,urgency,labels,assignee,github_repo,number"
    shared = run_ok(
        ada.tool,
        "task",
        "view",
        "save",
        "--org",
        org,
        "--name",
        "Security",
        "--shared",
        "--topic",
        topic,
        "--label",
        "security",
        "--columns",
        columns,
        "--sort",
        f"field:{ids['ID']}:asc",
        "--width",
        "title=300",
    )
    assert (shared["mode"], shared["filters"]) == (
        "table",
        {"topic": topic, "labels": [label_id]},
    )
    private = run_ok(ada.tool, "task", "view", "save", "--org", org, "--name", "Mine", "--mine")
    assert (private["mode"], private["filters"], private["sort"]) == (
        "list",
        {"mine": True},
        {"column": "activity", "direction": "desc"},
    )
    board = run_ok(
        ada.tool,
        "task",
        "view",
        "save",
        "--org",
        org,
        "--name",
        "Mine",
        "--view",
        "Mine",
        "--mode",
        "board",
    )
    assert board["mode"] == "board"
    applied = run_ok(ada.tool, "task", "view", "apply", "--org", org, "--view", "security")
    assert [row[f"field:{ids['ID']}"] for row in applied["rows"]] == ["SEC-001", "SEC-002", "SEC-010"]
    assert applied["rows"][0]["labels"] == ["security"]
    assert applied["columns"] == columns.split(",")
    assert applied["ignored_filters"] == []
    assert len(run_ok(ada.tool, "task", "view", "apply", "--org", org, "--view", "Mine")["rows"]) == 5
    assert [view["name"] for view in run_ok(ada.tool, "task", "view", "list", "--org", org)["views"]] == [
        "Mine",
        "Security",
    ]
    # Bob sees only the shared view, may apply it, but neither change nor delete it
    assert [(v["name"], v["mine"]) for v in run_ok(bob.tool, "task", "view", "list", "--org", org)["views"]] == [
        ("Security", False)
    ]
    assert len(run_ok(bob.tool, "task", "view", "apply", "--org", org, "--view", "Security")["rows"]) == 3
    assert _error(bob, "task", "view", "delete", "--org", org, "--view", "Security") == (
        "invalid_argument",
        "view_not_owned",
    )
    assert _error(bob, "task", "view", "save", "--org", org, "--name", "X", "--view", "Security") == (
        "invalid_argument",
        "view_not_owned",
    )
    assert _error(bob, "task", "view", "apply", "--org", org, "--view", "Mine") == ("invalid_argument", "view_unknown")
    replaced = run_ok(
        ada.tool,
        "task",
        "view",
        "save",
        "--org",
        org,
        "--name",
        "Security (desc)",
        "--view",
        "Security",
        "--shared",
        "--topic",
        topic,
        "--sort",
        "urgency:desc",
        "--clear-filters",
    )
    assert replaced["view_id"] == shared["view_id"]
    # a new version keeps what it is not given: columns and widths; each filter given replaces only that filter, and
    # `--clear-filters` drops the stored others (here the label)
    assert (replaced["columns"], replaced["widths"], replaced["filters"]) == (
        columns.split(","),
        {"title": 300},
        {"topic": topic},
    )
    names = [
        row["title"]
        for row in run_ok(ada.tool, "task", "view", "apply", "--org", org, "--view", shared["view_id"])["rows"]
    ]
    # urgent, high, the two of normal urgency (Bob's and the hidden one), low
    assert (len(names), names[:2], names[-1]) == (5, ["Task SEC-001", "Task SEC-010"], "Task SEC-002")
    run_ok(ada.tool, "task", "view", "delete", "--org", org, "--view", "Mine")
    assert [v["name"] for v in run_ok(ada.tool, "task", "view", "list", "--org", org)["views"]] == ["Security (desc)"]
    _rename_and_share(ada, bob, org, replaced)
    _titles_and_not_unique(ada, org, topic)


def test_saved_view_filters(real: RealHub) -> None:
    """The filters of a view (a workgroup, a custom field, the organizations, the person, the repository, the search,
    the state, the open-task group) and the refusals of unknown ones. A test of its own on a hub of its own: together
    with `test_saved_views` one person's requests outgrew the hub's limit of an agent (600 a minute,
    `agent_hub.http.limits`) on a fast run and were refused with `429 rate_limited`."""
    ada, org, wg, topic = _setup(real)
    ids = _fields(ada, org, topic)
    for key in ("SEC-002", "SEC-010", "SEC-001"):
        run_ok(
            ada.tool, "task", "capture", "--wg", wg, "--title", f"Task {key}", "--topic", topic, "--field", f"ID={key}"
        )
    for argv, reason in (
        (("--name", "X", "--columns", "nope"), "column_invalid"),
        (("--name", "X", "--wg", "01930000-0000-7000-8000-000000000000"), "wg_not_in_org"),
        (("--name", "X", "--label", "nope"), "label_unknown"),
        (("--name", ""), "view_name_invalid"),
    ):
        assert _error(ada, "task", "view", "save", "--org", org, *argv) == ("invalid_argument", reason), argv
    wg_view = run_ok(ada.tool, "task", "view", "save", "--org", org, "--name", "WG", "--wg", wg, "--status", "todo")
    assert wg_view["filters"] == {"workgroups": [wg], "status": "todo"}
    applied_wg = run_ok(ada.tool, "task", "view", "apply", "--org", org, "--view", "WG")
    # the counters of exactly the view's workgroup, counted by the hub as the web client asks them (rule E-58)
    assert (len(applied_wg["rows"]), applied_wg["counts"]["total"]) == (3, 3)
    fields = run_ok(
        ada.tool,
        "task",
        "view",
        "save",
        "--org",
        org,
        "--name",
        "Keys",
        "--topic",
        topic,
        "--field-filter",
        "ID=sec-00",
        "--filter-org",
        org,
        "--assignee",
        "none",
        "--repo",
        "example-org/app",
        "--search",
        "Task",
        "--state",
        "idle",
        "--overview",
        "no-agent",
    )
    assert fields["filters"] == {
        "orgs": [org],
        "state": "idle",
        "overview": "no_agent",
        "assignee": "none",
        "topic": topic,
        "github_repo": "example-org/app",
        "fields": {ids["ID"]: {"text": "sec-00"}},
        "search": "Task",
    }
    assert run_ok(ada.tool, "task", "view", "apply", "--org", org, "--view", "Keys")["rows"] == []
    keys = ("--name", "Keys2", "--field-filter", "ID=sec-00", "--topic", topic)
    run_ok(ada.tool, "task", "view", "save", "--org", org, *keys)
    assert len(run_ok(ada.tool, "task", "view", "apply", "--org", org, "--view", "Keys2")["rows"]) == 2
    # without a topic, a field name of two topics is ambiguous
    other = str(run_ok(ada.tool, "topic", "create", "--org", org, "--name", "Other")["topic_id"])
    run_ok(ada.tool, "topic", "field", "add", "--org", org, "--topic", other, "--name", "id", "--type", "text")
    for argv, reason in (
        (("--field-filter", "ID=x"), "field_ambiguous"),
        (("--field-filter", "Nope=1"), "field_unknown"),
        (("--filter-org", "01930000-0000-7000-8000-000000000000"), "org_unknown"),
        (("--search", "a\nb"), "search_invalid"),
    ):
        assert _error(ada, "task", "view", "save", "--org", org, "--name", "X", *argv) == ("invalid_argument", reason)


def _rename_and_share(ada: Person, bob: Person, org: str, saved: dict[str, Any]) -> None:
    """`task view rename` and `task view share` keep everything else of the view; only its owner may."""
    view = ("--org", org, "--view", "Security (desc)")
    renamed = run_ok(ada.tool, "task", "view", "rename", *view, "--name", "Security list")
    assert (renamed["view_id"], renamed["name"], renamed["sort"], renamed["shared"]) == (
        saved["view_id"],
        "Security list",
        saved["sort"],
        True,
    )
    view = ("--org", org, "--view", "Security list")
    refused = _error(bob, "task", "view", "rename", *view, "--name", "Mine now")
    assert refused == ("invalid_argument", "view_not_owned")
    private = run_ok(ada.tool, "task", "view", "share", *view, "--private")
    assert (private["shared"], private["columns"]) == (False, saved["columns"])
    assert run_ok(bob.tool, "task", "view", "list", "--org", org)["views"] == []
    assert run_ok(ada.tool, "task", "view", "share", *view)["shared"] is True
    assert [v["name"] for v in run_ok(bob.tool, "task", "view", "list", "--org", org)["views"]] == ["Security list"]


def _titles_and_not_unique(ada: Person, org: str, topic: str) -> None:
    """The search (the web's title column's filter as well), column display names and "not unique" of a saved view."""
    titled = ("--name", "Titled", "--search", "sec-01", "--columns", "number,title")
    saved = run_ok(ada.tool, "task", "view", "save", "--org", org, *titled, "--column-title", "title=Titel")
    assert saved["filters"] == {"search": "sec-01"}  # never `title`, as the web
    applied = run_ok(ada.tool, "task", "view", "apply", "--org", org, "--view", "Titled")
    assert [row["title"] for row in applied["rows"]] == ["Task SEC-010"]
    assert applied["titles"] == {"number": "number", "title": "Titel"}
    doubled = ("--name", "Doubled", "--topic", topic, "--not-unique", "--columns", "title")
    assert run_ok(ada.tool, "task", "view", "save", "--org", org, *doubled)["filters"]["not_unique"] is True
    applied = run_ok(ada.tool, "task", "view", "apply", "--org", org, "--view", "Doubled")
    assert sorted(row["title"] for row in applied["rows"]) == ["Bob's", "Hidden"]
    assert applied["unchecked"] == 0
    for argv, reason in (
        (("--column-title", "nope=X"), "column_invalid"),
        (("--column-title", "title"), "column_title_invalid"),
        (("--search", "a\nb"), "search_invalid"),
    ):
        assert _error(ada, "task", "view", "save", "--org", org, "--name", "X", *argv) == ("invalid_argument", reason)


def test_moving_a_task_into_a_topic_checks_its_unique_values(real: RealHub) -> None:
    """`task edit --topic` keeps the task's values: a unique text another task of the new topic holds is refused."""
    ada, org, wg, topic = _setup(real)
    _fields(ada, org, topic)
    other = str(run_ok(ada.tool, "topic", "create", "--org", org, "--name", "Other")["topic_id"])
    capture = ("task", "capture", "--wg", wg, "--topic", topic, "--field", "ID=SEC-1")
    one = str(run_ok(ada.tool, *capture, "--title", "One")["task_id"])
    run_ok(ada.tool, "task", "edit", "--task", one, "--topic", other)  # the other topic has no unique field
    run_ok(ada.tool, *capture, "--title", "Two")  # SEC-1 is free in the first topic now
    back = ("task", "edit", "--task", one, "--topic", topic)
    assert _error(ada, *back) == ("invalid_argument", "unique_taken")
    moved = run_ok(ada.tool, *back, "--field", "ID=SEC-2")  # with a new value of its own it may move
    assert moved["topic_id"] == topic
    assert [row["value"] for row in moved["fields"] if row["name"] == "ID"] == ["SEC-2"]


def test_view_ranges_and_a_cut_list(real: RealHub, monkeypatch: pytest.MonkeyPatch) -> None:
    """The ranges of a saved view (task number, day of creation, day of the last activity, both bounds included) and
    `complete`/`read`/`cut` of a list the tool read only in part."""
    ada, org, wg, _topic = _setup(real)
    for title in ("One", "Two", "Three", "Four"):
        run_ok(ada.tool, "task", "capture", "--wg", wg, "--title", title)
    every = ("--name", "Every", "--columns", "number,title", "--sort", "number:asc")
    run_ok(ada.tool, "task", "view", "save", "--org", org, *every)
    applied = run_ok(ada.tool, "task", "view", "apply", "--org", org, "--view", "Every")
    numbers = [row["number"] for row in applied["rows"]]
    assert (applied["complete"], applied["read"], "cut" in applied) == (True, len(numbers), False)
    low, high = numbers[1], numbers[2]
    ranged = ("--name", "Ranged", "--columns", "number", "--sort", "number:asc", "--number-range", f"{low}:{high}")
    saved = run_ok(ada.tool, "task", "view", "save", "--org", org, *ranged, "--created", "2000-01-01:")
    assert saved["filters"] == {"number": {"min": low, "max": high}, "created": {"from": "2000-01-01"}}
    shown = run_ok(ada.tool, "task", "view", "apply", "--org", org, "--view", "Ranged")["rows"]
    assert [row["number"] for row in shown] == [low, high]
    run_ok(ada.tool, "task", "view", "save", "--org", org, "--name", "Old", "--activity", ":2000-01-01")
    assert run_ok(ada.tool, "task", "view", "apply", "--org", org, "--view", "Old")["rows"] == []
    run_ok(ada.tool, "task", "view", "save", "--org", org, "--name", "Upper", "--number-range", f":{low}")
    upper = run_ok(ada.tool, "task", "view", "apply", "--org", org, "--view", "Upper")["rows"]
    assert sorted(row["number"] for row in upper) == numbers[:2]
    for argv in (
        ("--number-range", "0:"),
        ("--number-range", "5:2"),
        ("--created", "2026-13-01:"),
        ("--activity", "x"),
    ):
        assert _error(ada, "task", "view", "save", "--org", org, "--name", "X", *argv) == (
            "invalid_argument",
            "range_invalid",
        )
    # a list read only in part (one row per page, one page): complete false, and the sort applied here says so
    monkeypatch.setattr(sessions, "TASK_PAGE", 1)
    monkeypatch.setattr(sessions, "OVERVIEW_PAGES", 1)
    cut = run_ok(ada.tool, "task", "view", "apply", "--org", org, "--view", "Every")
    assert (cut["complete"], cut["read"], cut["cut"]["applied_here"]) == (False, len(cut["rows"]), ["sort"])
    assert cut["read"] < len(numbers)
    assert "`read`" in cut["cut"]["note"]
    run_ok(ada.tool, "task", "view", "save", "--org", org, "--name", "Latest", "--sort", "activity:desc")
    latest = run_ok(ada.tool, "task", "view", "apply", "--org", org, "--view", "Latest")
    assert (latest["complete"], "cut" in latest) == (False, False)  # the hub's own order: nothing applied here


CSV = """ID,title,Dringlichkeit,Aktiv,assignee,status,repo,labels,Notes
SEC-001,Rotate keys,3,ja,Ada,offen,app,security,x
SEC-002,Pin the base images,,nein,me,In Progress,example-org/web,security;ops,y
SEC-003,Remove the old tokens,10,,,erledigt,,,z
"""


def test_import(real: RealHub, tmp_path: Path) -> None:
    ada, org, wg, topic = _setup(real)
    _fields(ada, org, topic)
    bob = _invite(real, ada, org, wg, "Bob")
    run_ok(ada.tool, "label", "create", "--org", org, "--name", "security")
    path = tmp_path / "tasks.csv"
    path.write_text(CSV, encoding="utf-8")
    base: tuple[str, ...] = (
        "task",
        "import",
        "--wg",
        wg,
        "--topic",
        topic,
        "--file",
        str(path),
        "--repo-owner",
        "example-org",
    )
    assert _error(ada, *base) == ("invalid_argument", "column_unknown")
    base = (*base, "--ignore-column", "notes")
    dry = run_ok(ada.tool, *base)
    assert (dry["dry_run"], dry["applied"], dry["key"]) == (True, False, "ID")
    assert [(row["action"], row["errors"]) for row in dry["rows"]] == [
        ("create", []),
        ("error", [{"column": "labels", "reason": "label_unknown"}]),
        ("create", []),
    ]
    # a row that names no task yet (a dry run draws no ID) has no link (`agent_platform.weblinks`)
    assert [(row["task_id"], row["url"]) for row in dry["rows"]] == [(None, None)] * 3
    # a row with an error: the apply fails and nothing is written
    refused = _refused(ada, *base, "--apply")
    assert (refused["reason"], refused["counts"]["error"], refused["rows"]) == (
        "rows_invalid",
        1,
        [{"row": 2, "reasons": ["label_unknown"]}],
    )
    assert run_ok(ada.tool, "task", "list", "--wg", wg)["tasks"] == []
    applied = run_ok(ada.tool, *base, "--apply", "--create-labels")
    assert (applied["applied"], applied["counts"]) == (True, {"create": 3, "update": 0, "unchanged": 0, "error": 0})
    created = {row["key"]: row["task_id"] for row in applied["rows"]}
    first = run_ok(ada.tool, "task", "show", "--task", created["SEC-001"])["task"]
    # every row of a written task with the link of its page
    origin = first["url"].split("/o/")[0]
    assert all(row["url"] == f"{origin}/o/{first['org_id']}/t/{row['task_id']}" for row in applied["rows"])
    assert [row["url"] for row in applied["rows"] if row["task_id"] == created["SEC-001"]] == [first["url"]]
    assert (first["status"], first["assignee_id"], first["github_repo"], first["topic_id"]) == (
        "todo",
        ada.id,
        "example-org/app",
        topic,
    )
    assert {row["name"]: row["value"] for row in first["fields"]} == {
        "ID": "SEC-001",
        "Dringlichkeit": 3,
        "Aktiv": True,
        "Phase": None,
    }
    third = run_ok(ada.tool, "task", "show", "--task", created["SEC-003"])["task"]
    assert (third["status"], third["state"]) == ("completed", "closed")
    second = run_ok(ada.tool, "task", "show", "--task", created["SEC-002"])["task"]
    assert (second["status"], sorted(label["name"] for label in second["labels"])) == (
        "inProgress",
        ["ops", "security"],
    )
    history = run_ok(ada.tool, "task", "history", "--task", created["SEC-001"])["entries"]
    assert history[0]["new"] == "imported"
    # re-running the same file changes nothing
    again = run_ok(ada.tool, *base, "--apply", "--create-labels")
    assert again["counts"] == {"create": 0, "update": 0, "unchanged": 3, "error": 0}
    # a changed row updates only what differs; Bob by his exact name; a new label is created
    text = CSV.replace("SEC-001,Rotate keys,3,ja,Ada", "SEC-001,Rotate all keys,4,ja,Bob").replace("ops,y", "infra,y")
    path.write_text(text, encoding="utf-8")
    changed = run_ok(ada.tool, *base, "--apply", "--create-labels")
    assert [(row["action"], row["changes"]) for row in changed["rows"]] == [
        ("update", ["title", "assignee_id", "Dringlichkeit"]),
        ("update", ["labels"]),
        ("unchanged", []),
    ]
    shown = run_ok(ada.tool, "task", "show", "--task", created["SEC-001"])
    now = shown["task"]
    assert (shown["title"], now["assignee_id"], {r["name"]: r["value"] for r in now["fields"]}["Dringlichkeit"]) == (
        "Rotate all keys",
        bob.id,
        4,
    )
    relabelled = run_ok(ada.tool, "task", "show", "--task", created["SEC-002"])["task"]
    assert sorted(label["name"] for label in relabelled["labels"]) == ["infra", "security"]
    _import_more(ada, (org, wg, topic), created["SEC-003"], tmp_path)


def test_import_refusals(real: RealHub, tmp_path: Path) -> None:
    """Every error form of an imported row and the refusals of a whole import. A test of its own on a hub of its own:
    together with `test_import` one person's requests outgrew the hub's limit of an agent (600 a minute,
    `agent_hub.http.limits`) on a fast run and were refused with `429 rate_limited`."""
    ada, org, wg, topic = _setup(real)
    _fields(ada, org, topic)
    path = tmp_path / "tasks.csv"
    path.write_text(CSV, encoding="utf-8")
    _import_errors(ada, (wg, topic), path, tmp_path)


def _import_more(ada: Person, place: tuple[str, str, str], task: str, tmp_path: Path) -> None:
    org, wg, topic = place
    # a file without some columns: only its columns count
    partial = tmp_path / "partial.json"
    rows = [{"ID": "SEC-003", "Dringlichkeit": "", "Aktiv": "yes"}, {"title": "No key", "urgency": "High"}]
    partial.write_text(json.dumps(rows), encoding="utf-8")
    # a row without a key would create a task on every run: an error, nothing is written
    refused = _refused(ada, "task", "import", "--wg", wg, "--topic", topic, "--file", str(partial), "--apply")
    assert refused["rows"] == [{"row": 2, "reasons": ["key_empty"]}]
    partial.write_text(json.dumps(rows[:1]), encoding="utf-8")
    done = run_ok(ada.tool, "task", "import", "--wg", wg, "--topic", topic, "--file", str(partial), "--apply")
    assert [(row["action"], row["changes"]) for row in done["rows"]] == [("update", ["Dringlichkeit", "Aktiv"])]
    values = {r["name"]: r["value"] for r in run_ok(ada.tool, "task", "show", "--task", task)["task"]["fields"]}
    assert (values["Dringlichkeit"], values["Aktiv"]) == (None, True)
    # only the title differs: no new custom fields
    retitle = tmp_path / "retitle.json"
    retitle.write_text(json.dumps([{"ID": "SEC-003", "title": "Remove all old tokens"}]), encoding="utf-8")
    again = run_ok(ada.tool, "task", "import", "--wg", wg, "--topic", topic, "--file", str(retitle), "--apply")
    assert [(row["action"], row["changes"]) for row in again["rows"]] == [("update", ["title"])]
    assert run_ok(ada.tool, "task", "show", "--task", task)["title"] == "Remove all old tokens"
    # a key held by a task of another workgroup
    elsewhere = str(
        run_ok(ada.tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Elsewhere")["wg_id"]
    )
    run_ok(ada.tool, "task", "capture", "--wg", elsewhere, "--title", "Far", "--topic", topic, "--field", "ID=SEC-777")
    far = tmp_path / "far.json"
    far.write_text(json.dumps([{"ID": "sec-777", "title": "Near"}]))
    report = run_ok(ada.tool, "task", "import", "--wg", wg, "--topic", topic, "--file", str(far))
    assert report["rows"][0]["errors"] == [{"column": "ID", "reason": "key_other_workgroup"}]
    # a topic without fields: no key, every row creates
    plain = str(run_ok(ada.tool, "topic", "create", "--org", org, "--name", "Plain")["topic_id"])
    simple = run_ok(
        ada.tool, "task", "import", "--wg", wg, "--topic", plain, "--file", str(far), "--ignore-column", "ID"
    )
    assert (simple["key"], simple["counts"]["create"]) == (None, 1)
    keyless = tmp_path / "keyless.json"
    keyless.write_text(json.dumps([{"title": "No key", "urgency": "High"}]), encoding="utf-8")
    made = run_ok(ada.tool, "task", "import", "--wg", wg, "--topic", plain, "--file", str(keyless), "--apply")
    created = run_ok(ada.tool, "task", "show", "--task", made["rows"][0]["task_id"])["task"]
    assert (created["urgency"], created["topic_id"]) == ("high", plain)


def _import_errors(ada: Person, place: tuple[str, str], path: Path, tmp_path: Path) -> None:
    wg, topic = place
    # every error form of a row
    broken = tmp_path / "broken.json"
    rows: list[dict[str, Any]] = [
        {"ID": "SEC-100", "title": " "},
        {"ID": "SEC-109", "title": "two\nlines"},
        {"ID": "SEC-101", "title": "x", "Dringlichkeit": 11},
        {"ID": "SEC-102", "title": "x", "Aktiv": "maybe"},
        {"ID": "SEC-103", "title": "x", "status": "done"},
        {"ID": "SEC-104", "title": "x", "urgency": "critical"},
        {"ID": "SEC-105", "title": "x", "assignee": "Nobody"},
        {"ID": "SEC-106", "title": "x", "repo": "a/b/c"},
        {"ID": "sec-106", "title": "x"},
        {"ID": "SEC-107"},
        {"ID": "SEC-108", "title": "x", "description": "y" * 5000, "assignee": ada.id},
    ]
    broken.write_text(json.dumps(rows), encoding="utf-8")
    report = run_ok(ada.tool, "task", "import", "--wg", wg, "--topic", topic, "--file", str(broken))
    assert [error["reason"] for row in report["rows"] for error in row["errors"]] == [
        "title_missing",
        "title_invalid",
        "value_invalid",
        "value_invalid",
        "status_invalid",
        "urgency_invalid",
        "assignee_unknown",
        "github_repo_invalid",
        "unique_duplicate",
        "title_missing",
        "description_invalid",
    ]
    assert report["counts"]["error"] == len(rows)
    for argv, reason in (
        (("--file", str(tmp_path / "missing.csv")), "file_unreadable"),
        (("--file", str(path), "--key", "Dringlichkeit"), "key_invalid"),
        (("--file", str(path), "--repo-owner", "bad_owner"), "github_org_invalid"),
    ):
        assert _error(ada, "task", "import", "--wg", wg, "--topic", topic, "--ignore-column", "notes", *argv) == (
            "invalid_argument",
            reason,
        ), argv
    unknown_topic = "01930000-0000-7000-8000-000000000000"
    assert _error(ada, "task", "import", "--wg", wg, "--topic", unknown_topic, "--file", str(path)) == (
        "not_found",
        "topic_unknown",
    )


SEVEN = """ID,Repo,Name,Dringlichkeit,Zuständig,Status,Aktiv
SEC-001,app,Rotate the keys,3,Ada,offen,ja
SEC-002,web,Pin the base images,,,erledigt,nein
"""


def test_import_of_a_list_kept_elsewhere(real: RealHub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The seven headers of a list kept as a Markdown table, imported as they are; a run that fails after a task was
    created (before its status) and the re-run, which finds that task by its key instead of creating it twice."""
    ada, org, wg, topic = _setup(real)
    _fields(ada, org, topic)
    path = tmp_path / "security.csv"
    path.write_text(SEVEN, encoding="utf-8")
    base = ("task", "import", "--wg", wg, "--topic", topic, "--file", str(path), "--repo-owner", "example-org")
    dry = run_ok(ada.tool, *base)
    assert (dry["key"], [row["action"] for row in dry["rows"]]) == ("ID", ["create", "create"])
    failed: list[str] = []

    def refuse(_context: Any, _user: Any, task: Any, _changes: Any) -> None:
        failed.append(str(task))
        raise HubError("forbidden")

    # the hub refuses the status write of the new task (its route, not the tool, is replaced)
    monkeypatch.setattr(hub_fields, "put_fields", refuse)
    refused = ada.tool.run(*base, "--apply")[1]
    assert (refused["error"], refused["hub_error"]) == ("hub_refused", "forbidden")
    # the second row stopped after its task was created: the first row is done, the second names its orphan
    assert (refused["stopped_at_row"], refused["rows_done"], refused["orphan_task_id"]) == (2, [1], failed[0])
    monkeypatch.undo()
    again = run_ok(ada.tool, *base, "--apply")
    assert [(row["action"], row["changes"], row["task_id"]) for row in again["rows"]][1] == (
        "update",
        ["status"],
        failed[0],
    )
    assert again["rows"][0]["action"] == "unchanged"
    assert len(run_ok(ada.tool, "task", "list", "--wg", wg)["tasks"]) == 2
    shown = run_ok(ada.tool, "task", "show", "--task", failed[0])
    task = shown["task"]
    assert (shown["title"], task["status"], task["github_repo"], task["assignee_id"]) == (
        "Pin the base images",
        "completed",
        "example-org/web",
        None,
    )
    first = run_ok(ada.tool, "task", "show", "--task", str(again["rows"][0]["task_id"]))["task"]
    assert (first["assignee_id"], {row["name"]: row["value"] for row in first["fields"]}["Aktiv"]) == (ada.id, True)
    assert run_ok(ada.tool, *base, "--apply")["counts"]["unchanged"] == 2


def test_an_import_stopped_before_the_key_is_completed(
    real: RealHub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub refuses the `task.fields` of a new task (the key, written right after `POST /v1/tasks`): the run names
    the task created without its key (`orphan_task_id`), and the re-run finds it by its title and completes it - an
    update of the same task, never a second one."""
    ada, org, wg, topic = _setup(real)
    _fields(ada, org, topic)
    path = tmp_path / "security.csv"
    path.write_text(SEVEN, encoding="utf-8")
    base = ("task", "import", "--wg", wg, "--topic", topic, "--file", str(path), "--repo-owner", "example-org")
    appended = hub_store.append_events  # the one `POST /v1/events` calls (`agent_hub.events.routes`)
    seen: list[str] = []

    def refuse_second_values(connection: Any, events: Any, *args: Any, **kwargs: Any) -> Any:
        kinds = [event.get("header", {}).get("kind") for event in events if isinstance(event, dict)]
        if "task.fields" in kinds:
            seen.append("task.fields")
            if len(seen) == 2:  # the key of the second row
                raise HubError("forbidden")
        return appended(connection, events, *args, **kwargs)

    monkeypatch.setattr(hub_routes, "append_events", refuse_second_values)
    refused = ada.tool.run(*base, "--apply")[1]
    monkeypatch.undo()
    assert (refused["hub_error"], refused["stopped_at_row"], refused["rows_done"]) == ("forbidden", 2, [1])
    orphan = refused["orphan_task_id"]
    again = run_ok(ada.tool, *base, "--apply")
    assert [(row["action"], row["task_id"]) for row in again["rows"]] == [
        ("unchanged", again["rows"][0]["task_id"]),
        ("update", orphan),
    ]
    assert "ID" in again["rows"][1]["changes"]
    assert len(run_ok(ada.tool, "task", "list", "--wg", wg)["tasks"]) == 2
    assert run_ok(ada.tool, "task", "show", "--task", orphan)["task"]["status"] == "completed"


def test_grouped_lists_and_views(real: RealHub) -> None:
    """ADR-455 section 5a: `--group-by` of the lists and a grouped view with collapsed groups."""
    ada, org, wg, topic = _setup(real)
    _fields(ada, org, topic)
    run_ok(ada.tool, "label", "create", "--org", org, "--name", "security")
    run_ok(ada.tool, "label", "create", "--org", org, "--name", "ops")

    def capture(title: str, *argv: str) -> str:
        return str(run_ok(ada.tool, "task", "capture", "--wg", wg, "--title", title, *argv)["task_id"])

    fix = capture("Fix", "--topic", topic, "--field", "Phase=Fix", "--label", "security", "--label", "ops")
    analysis = capture("Analysis", "--topic", topic, "--field", "Phase=Analysis", "--urgency", "urgent")
    loose = capture("Loose", "--topic", topic, "--assignee", "me", "--label", "ops")
    plain = capture("Plain")

    def grouped(*argv: str) -> list[tuple[str, int, list[str]]]:
        found = run_ok(ada.tool, *argv)["groups"]
        return [(group["name"], group["count"], [str(row["task_id"]) for row in group["rows"]]) for group in found]

    by_topic = grouped("task", "list", "--wg", wg, "--group-by", "topic")
    assert [(name, count) for name, count, _rows in by_topic] == [("Security", 3), ("No topic", 1)]
    by_label = grouped("task", "list", "--wg", wg, "--group-by", "label")
    assert [(name, count) for name, count, _rows in by_label] == [("ops", 2), ("security", 1), ("No label", 2)]
    assert set(by_label[0][2]) == {fix, loose}
    by_phase = grouped("task", "list", "--wg", wg, "--topic", topic, "--group-by", "field:Phase")
    assert by_phase == [("Analysis", 1, [analysis]), ("Fix", 1, [fix]), ("No value", 1, [loose])]
    # the org dashboard groups by a field of its topic as well
    by_org_phase = grouped("task", "list", "--org", org, "--topic", topic, "--group-by", "field:Phase")
    assert by_org_phase == by_phase
    assert grouped("task", "overview", "--org", org, "--topic", topic, "--group-by", "field:Phase") == by_phase
    by_urgency = grouped("task", "overview", "--org", org, "--group-by", "urgency")
    assert [(name, count) for name, count, _rows in by_urgency] == [("urgent", 1), ("normal", 3)]
    by_person = grouped("task", "list", "--org", org, "--group-by", "assignee")
    assert by_person[0][:2] == ("Ada", 1)
    assert by_person[-1][:2] == ("No person", 3)
    run_ok(ada.tool, "task", "edit", "--task", loose, "--status", "inProgress")
    by_status = grouped("task", "overview", "--group-by", "status")
    # in code order, not by name
    assert [(name, count, set(rows)) for name, count, rows in by_status] == [
        ("todo", 3, {fix, analysis, plain}),
        ("inProgress", 1, {loose}),
    ]
    wrong = (
        ("--group-by", "field:Phase"),
        ("--topic", topic, "--group-by", "field:Dringlichkeit"),
        ("--group-by", "x"),
    )
    for argv in wrong:
        assert _error(ada, "task", "list", "--wg", wg, *argv) == ("invalid_argument", "group_invalid"), argv
    assert _error(ada, "task", "list", "--wg", wg, "--by-person", "--group-by", "topic")[0] == "invalid_argument"
    saved = run_ok(
        ada.tool,
        "task",
        "view",
        "save",
        "--org",
        org,
        "--name",
        "Phases",
        "--topic",
        topic,
        "--group-by",
        "field:phase",
        "--collapsed",
        "none",
        "--columns",
        "title,status",
    )
    assert (saved["group_by"].startswith("field:"), saved["collapsed"]) == (True, ["none"])
    applied = run_ok(ada.tool, "task", "view", "apply", "--org", org, "--view", "Phases")
    assert (applied["collapsed"], applied["group_by"]) == (["none"], saved["group_by"])
    assert [(group["name"], [row["title"] for row in group["rows"]]) for group in applied["groups"]] == [
        ("Analysis", ["Analysis"]),
        ("Fix", ["Fix"]),
        ("No value", ["Loose"]),
    ]
    # the view's topic filter changes: its field grouping no longer fits and is ignored, as the web does
    phases = ("--org", org, "--name", "Phases", "--view", "Phases")
    moved = run_ok(ada.tool, "task", "view", "save", *phases, "--topic", "none")
    assert (moved["group_by"], moved["filters"]) == (saved["group_by"], {"topic": "none"})
    ungrouped = run_ok(ada.tool, "task", "view", "apply", "--org", org, "--view", "Phases")
    assert ("groups" not in ungrouped, [row["title"] for row in ungrouped["rows"]]) == (True, ["Plain"])
    cleared = run_ok(ada.tool, "task", "view", "save", *phases, "--no-group-by", "--clear-collapsed")
    kept = cleared["columns"]
    assert ("group_by" not in cleared, "collapsed" not in cleared, kept) == (True, True, ["title", "status"])
    assert _error(ada, "task", "view", "save", "--org", org, "--name", "X", "--collapsed", "Open") == (
        "invalid_argument",
        "collapsed_invalid",
    )


def test_list_filters_on_fields_and_not_unique(real: RealHub, monkeypatch: pytest.MonkeyPatch) -> None:
    """`--field` of the lists (equal, at least, at most, no value) and "not unique": a key two tasks hold after a race
    of two writers is shown on `task show` and found by `--not-unique`."""
    ada, org, wg, topic = _setup(real)
    _fields(ada, org, topic)

    def capture(*fields: str) -> str:
        argv = [item for field in fields for item in ("--field", field)]
        made = run_ok(ada.tool, "task", "capture", "--wg", wg, "--title", "T", "--topic", topic, *argv)
        return str(made["task_id"])

    first = capture("ID=SEC-1", "Dringlichkeit=3", "Aktiv=ja")
    second = capture("ID=SEC-2", "Dringlichkeit=7")
    run_ok(ada.tool, "task", "capture", "--wg", wg, "--title", "Without topic")
    # two writers at the same second: the check of the one did not see the other
    monkeypatch.setattr(customfields, "check_unique", lambda *_args: None)
    twin = capture("ID=sec-1")
    monkeypatch.undo()
    shown = run_ok(ada.tool, "task", "show", "--task", twin)["task"]["fields"]
    doubled = {row["name"]: row["not_unique"] for row in shown}
    assert doubled == {"ID": True, "Dringlichkeit": False, "Aktiv": False, "Phase": False}
    single = run_ok(ada.tool, "task", "show", "--task", second)["task"]["fields"]
    assert not any(row["not_unique"] for row in single)

    def ids(*argv: str) -> set[str]:
        return {str(row["task_id"]) for row in run_ok(ada.tool, *argv)["tasks"]}

    assert ids("task", "list", "--wg", wg, "--not-unique") == {first, twin}
    assert ids("task", "overview", "--not-unique") == {first, twin}
    checked = run_ok(ada.tool, "task", "list", "--wg", wg, "--not-unique")
    assert (checked["complete"], checked["unchecked"]) == (True, 0)
    # values that cannot be opened are unknown, never "no value": the twin is not counted as holding nothing, the
    # answers say so (`complete` false, `unchecked`); a workgroup that cannot be read is no failure either
    read = customfields.task_values

    def locked_twin(*args: Any, **kwargs: Any) -> dict[str, customfields.Stored]:
        return {**read(*args, **kwargs), twin: customfields.Stored({}, [], locked=True)}

    monkeypatch.setattr(customfields, "task_values", locked_twin)
    for argv in (("task", "list", "--wg", wg, "--not-unique"), ("task", "overview", "--not-unique")):
        unknown = run_ok(ada.tool, *argv)
        assert (unknown["tasks"], unknown["complete"], unknown["unchecked"]) == ([], False, 1)

    def unreadable(*_args: Any, **_kwargs: Any) -> dict[str, customfields.Stored]:
        raise PlatformError("hub_refused", reason="unavailable")

    monkeypatch.setattr(customfields, "task_values", unreadable)
    failed = run_ok(ada.tool, "task", "overview", "--not-unique")
    assert (failed["tasks"], failed["complete"], failed["unchecked"]) == ([], False, 0)
    monkeypatch.undo()
    assert ids("task", "list", "--wg", wg, "--field", "Dringlichkeit>=5") == {second}
    assert ids("task", "list", "--wg", wg, "--field", "Dringlichkeit<=5", "--field", "Aktiv=ja") == {first}
    assert ids("task", "list", "--wg", wg, "--topic", topic, "--field", "Dringlichkeit=") == {twin}
    assert ids("task", "list", "--org", org, "--field", "ID=SEC-2") == {second}
    # over every organization: one without the field has no task with it
    assert ids("task", "overview", "--field", "Dringlichkeit>=5") == {second}
    assert _error(ada, "task", "list", "--wg", wg, "--field", "Nope=1") == ("invalid_argument", "field_unknown")
    assert _error(ada, "task", "overview", "--field", "Dringlichkeit>=x") == ("invalid_argument", "value_invalid")
