"""Groups of the task lists without a hub (ADR-455 section 5a): what may group, the order of the groups, the group
without a value last, a task in each of its label groups, the rows in the list's order, and the keys of `collapsed`."""

from __future__ import annotations

from typing import Any

import pytest

from agent_platform import customfields, grouping, labels, taskviews, tickets
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import uuid7

ORG, WG, TOPIC, T1, T2, F1, O1, O2, L1, L2, U1 = (uuid7() for _ in range(11))
OPTIONS = [{"id": O1, "label": "Fix"}, {"id": O2, "label": "Analyse"}]
PHASE: dict[str, Any] = {"id": F1, "name": "Phase", "type": "single", "options": OPTIONS}


def _reason(call: Any, *args: Any) -> object:
    with pytest.raises(PlatformError) as error:
        call(*args)
    return error.value.fields.get("reason")


def test_what_may_group(monkeypatch: pytest.MonkeyPatch) -> None:
    multi = {**PHASE, "id": uuid7(), "name": "Areas", "type": "multi"}

    def definitions(_account: Any, org: str, topic: str | None = None) -> dict[str, Any]:
        return {TOPIC: [PHASE, multi]} if org == ORG else {}

    monkeypatch.setattr(customfields, "definitions", definitions)
    assert grouping.grouping(None, [ORG], None, None) is None  # type: ignore[arg-type]
    assert grouping.grouping(None, [ORG], "label", None) == grouping.Grouping("labels")  # type: ignore[arg-type]
    for kind in grouping.KINDS:
        assert grouping.grouping(None, [ORG], kind, None).stored() == kind  # type: ignore[arg-type, union-attr]
    found = grouping.grouping(None, ["other", ORG], "field:phase", TOPIC)  # type: ignore[arg-type]
    assert found is not None
    assert (found.kind, found.stored()) == ("field", f"field:{F1}")
    assert grouping.grouping(None, [ORG], f"field:{F1}", TOPIC) == found  # type: ignore[arg-type]
    wrong = (
        ("field:Areas", TOPIC),
        ("field:Nope", TOPIC),
        ("field:Phase", None),
        ("field:Phase", "none"),
        ("owner", None),
    )
    for text, topic in wrong:
        assert _reason(grouping.grouping, None, [ORG], text, topic) == "group_invalid", text
        assert grouping.fitting(None, [ORG], text, topic) is None  # type: ignore[arg-type]
    assert grouping.fitting(None, [ORG], "field:phase", TOPIC) == found  # type: ignore[arg-type]

    def failing(_account: Any, _org: str, topic: str | None = None) -> dict[str, Any]:
        raise PlatformError("hub_unreachable")

    monkeypatch.setattr(customfields, "definitions", failing)
    with pytest.raises(PlatformError) as error:
        grouping.fitting(None, [ORG], "field:phase", TOPIC)  # type: ignore[arg-type]
    assert error.value.code == "hub_unreachable"


def test_collapsed_keys() -> None:
    assert grouping.checked_collapsed(["none", "todo", "urgent", L1, "none"]) == ["none", "todo", "urgent", L1]
    assert _reason(grouping.checked_collapsed, ["Open"]) == "collapsed_invalid"
    assert _reason(grouping.checked_collapsed, [str(uuid7()) for _ in range(201)]) == "collapsed_invalid"


def _row(task: str, **fields: Any) -> dict[str, Any]:
    base = {"task_id": task, "org_id": ORG, "wg_id": WG, "status": "todo", "urgency": "normal", "topic_id": None}
    return {**base, "assignee_id": None, "topic": None, "labels": [], "values": {}, **fields}


def _keys(found: list[dict[str, Any]]) -> list[tuple[str, str, int, list[str]]]:
    return [(group["key"], group["name"], group["count"], [row["task_id"] for row in group["rows"]]) for group in found]


def test_groups_in_their_order(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [
        _row("a", status="completed", urgency="low", topic_id=TOPIC, topic="Security", labels=[L1, L2]),
        _row("b", status="todo", urgency="urgent", assignee_id=U1, labels=[L2], values={F1: O1}),
        _row("c", status="inProgress", urgency="odd", topic_id=T2, topic="Alpha", values={F1: O2}),
        _row("d", status="todo", urgency="high", topic_id=T1, assignee_id="gone", values={F1: 3}),
    ]
    status = grouping.groups(None, rows, grouping.Grouping("status"))  # type: ignore[arg-type]
    assert _keys(status) == [
        ("todo", "todo", 2, ["b", "d"]),
        ("inProgress", "inProgress", 1, ["c"]),
        ("completed", "completed", 1, ["a"]),
    ]
    urgency = grouping.groups(None, rows, grouping.Grouping("urgency"))  # type: ignore[arg-type]
    assert [group["key"] for group in urgency] == ["urgent", "high", "low", "odd"]  # an unknown code last
    topic = grouping.groups(None, rows, grouping.Grouping("topic"))  # type: ignore[arg-type]
    # by name (a topic without a known name by its ID), the group without a value last
    assert [(key, name) for key, name, _n, _rows in _keys(topic)] == [
        (T1, T1),
        (T2, "Alpha"),
        (TOPIC, "Security"),
        ("none", "No topic"),
    ]
    monkeypatch.setattr(tickets, "person_names", lambda _a, _o: {U1: "Ada"})
    people = grouping.groups(None, rows, grouping.Grouping("assignee"))  # type: ignore[arg-type]
    assert _keys(people)[0][:2] == (U1, "Ada")
    assert _keys(people)[-1] == ("none", "No person", 2, ["a", "c"])
    monkeypatch.setattr(labels, "labels", lambda _a, _o: {L1: {"name": "security", "color": None, "archived": False}})
    labelled = grouping.groups(None, rows, grouping.Grouping("labels"))  # type: ignore[arg-type]
    # a task with several labels is in each of their groups; an unknown label shows its ID
    assert _keys(labelled) == [
        (L2, L2, 2, ["a", "b"]),
        (L1, "security", 1, ["a"]),
        ("none", "No label", 2, ["c", "d"]),
    ]
    field = grouping.groups(None, rows, grouping.Grouping("field", PHASE))  # type: ignore[arg-type]
    assert _keys(field) == [(O2, "Analyse", 1, ["c"]), (O1, "Fix", 1, ["b"]), ("none", "No value", 2, ["a", "d"])]
    # values this user cannot open: neither "No label" nor "No value", but their own group, last (as the web)
    locked = [*rows, _row("e", labels=[], values={}, fields_locked=True)]
    shut = ("locked", "Locked", 1, ["e"])
    assert _keys(grouping.groups(None, locked, grouping.Grouping("labels")))[-2:] == [  # type: ignore[arg-type]
        ("none", "No label", 2, ["c", "d"]),
        shut,
    ]
    by_field = grouping.groups(None, locked, grouping.Grouping("field", PHASE))  # type: ignore[arg-type]
    assert _keys(by_field)[-1] == shut
    with pytest.raises(PlatformError):  # never stored as a collapsed group: it opens expanded
        grouping.checked_collapsed(["locked"])


def test_rows_without_their_values_are_read(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[str, str, list[str]]] = []

    def values(_account: Any, org: str, wg: str, tasks: list[str], bulk: bool) -> dict[str, customfields.Stored]:
        assert bulk  # a list's rows: pages of the workgroup, not a request per task
        asked.append((org, wg, tasks))
        return {task: customfields.Stored({}, [L1]) for task in tasks}

    monkeypatch.setattr(customfields, "task_values", values)
    monkeypatch.setattr(labels, "labels", lambda _a, _o: {})
    rows = [{"task_id": "a", "org_id": ORG, "wg_id": WG}, {"task_id": "b", "org_id": ORG, "wg_id": WG}]
    found = grouping.groups(None, rows, grouping.Grouping("labels"))  # type: ignore[arg-type]
    assert _keys(found) == [(L1, L1, 2, ["a", "b"])]
    assert asked == [(ORG, WG, ["a", "b"])]
    listed = {"tasks": rows}
    assert grouping.grouped(None, listed, None) is listed  # type: ignore[arg-type]
    result = grouping.grouped(None, listed, grouping.Grouping("labels"))  # type: ignore[arg-type]
    assert (result["group_by"], result["groups"][0]["count"]) == ("labels", 2)


def test_a_view_keeps_its_groups() -> None:
    body = {
        "name": "V",
        "shared": False,
        "mode": "list",
        "filters": {},
        "columns": ["title"],
        "sort": {"column": "title", "direction": "asc"},
    }
    stored = taskviews.stored_view({**body, "group_by": f"field:{F1}", "collapsed": ["none", 3]})
    assert stored is not None
    assert (stored["group_by"], stored["collapsed"]) == (f"field:{F1}", ["none"])
    plain = taskviews.stored_view({**body, "group_by": "owner", "collapsed": "none"})
    assert plain is not None
    assert (plain["group_by"], plain["collapsed"]) == (None, [])
