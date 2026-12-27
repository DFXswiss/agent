"""Saved views, the import file, links and the history join of the agent tool without a hub (ADR-455 sections 1, 4,
6 and 7): the forms a view is stored and applied in, the parsing of an import file and its columns, a link as seen from
either task, the refusals of an older hub and the entries of the history."""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_platform import customfields, taskhistory, taskimport, tasklinks, taskviews
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import uuid7

A, B, C, D, F1, F2, O1, L1 = (uuid7() for _ in range(8))
UNKNOWN = "01930000-0000-7000-8000-000000000001"


def _reason(error: pytest.ExceptionInfo[PlatformError]) -> object:
    return error.value.fields.get("reason")


def _refused(reason: str, call: Any, *args: Any) -> None:
    with pytest.raises(PlatformError) as error:
        call(*args)
    assert _reason(error) == reason, (reason, args)


# --- saved views ---

VIEW: dict[str, Any] = {
    "name": "Security",
    "shared": True,
    "mode": "table",
    "filters": {"topic": A},
    "columns": ["number", f"field:{F1}"],
    "sort": {"column": "number", "direction": "asc"},
}


def test_stored_view() -> None:
    empty: dict[str, Any] = {"widths": {}, "group_by": None, "collapsed": [], "titles": {}, "deleted": False}
    assert taskviews.stored_view(VIEW) == {**VIEW, **empty}
    assert taskviews.stored_view({**VIEW, "mode": "board"}) == {**VIEW, **empty, "mode": "board"}
    titled = taskviews.stored_view({**VIEW, "titles": {"number": "Nr.", "title": 3}})
    assert titled is not None
    assert titled["titles"] == {"number": "Nr."}
    assert taskviews.stored_view({**VIEW, "titles": ["x"]})["titles"] == {}  # type: ignore[index]
    widths = taskviews.stored_view({**VIEW, "widths": {"number": 80}, "deleted": True, "shared": "yes"})
    assert widths is not None
    assert (widths["widths"], widths["deleted"], widths["shared"]) == ({"number": 80}, True, False)
    assert taskviews.stored_view({**VIEW, "widths": []})["widths"] == {}  # type: ignore[index]
    for broken in (
        {**VIEW, "name": ""},
        {**VIEW, "mode": "kanban"},
        {**VIEW, "filters": []},
        {**VIEW, "columns": "number"},
        {**VIEW, "sort": []},
        {**VIEW, "columns": ["nope"]},
        {**VIEW, "sort": {"column": "field:x", "direction": "asc"}},
        {**VIEW, "sort": {"column": "number", "direction": "up"}},
    ):
        assert taskviews.stored_view(broken) is None, broken


def test_newest_views_keep_the_owner() -> None:
    def same(author: str, owner: str) -> bool:
        return author == owner

    events = [
        {"ref": A, "author": "ada", "body": VIEW},
        None,
        {"ref": A, "author": "bob", "body": {**VIEW, "name": "Taken over"}},
        {"ref": A, "author": "ada", "locked": True},
        {"ref": A, "author": "ada", "body": {**VIEW, "name": "Renamed"}},
        {"ref": B, "author": "bob", "body": {"name": "broken"}},
    ]
    found = taskviews.newest_views(events, same)
    assert list(found) == [A]
    assert (found[A]["name"], found[A]["owner_id"], found[A]["locked"]) == ("Renamed", "ada", False)
    # the owner's newest event is locked (or does not fit): shown as it was, but locked against changes
    for newest in ({"ref": A, "author": "ada", "locked": True}, {"ref": A, "author": "ada", "body": {"name": "x"}}):
        held = taskviews.newest_views([*events, newest], same)
        assert (held[A]["name"], held[A]["locked"]) == ("Renamed", True)


def test_view_owners_through_the_rule_of_the_log(monkeypatch: pytest.MonkeyPatch) -> None:
    """`views` with two real authors and the person rule of the organization's log: the first author of a view owns
    it, the owner's agent account counts as the owner, another member's or an unknown author's event is ignored, and
    `mine` is the reading user's own."""
    ada, ada_agent, bob, device = (uuid7() for _ in range(4))

    class State:
        def __init__(self) -> None:
            self.principals = {ada: "user", ada_agent: "agent", bob: "user"}

        @staticmethod
        def acting(principal: str) -> str:
            return ada if principal == ada_agent else principal

    kind = taskviews.VIEW_KIND
    events = [
        # an event of another kind the hub answered names no view and no owner
        {"ref": A, "kind": "label.profile", "author": bob, "body": {**VIEW, "name": "Not a view"}},
        {"ref": A, "kind": kind, "author": ada, "body": {**VIEW, "name": "Ada's"}},
        {"ref": A, "kind": kind, "author": bob, "body": {**VIEW, "name": "Taken over"}},
        {"ref": A, "kind": kind, "author": ada_agent, "body": {**VIEW, "name": "By Ada's agent"}},
        {"ref": A, "kind": kind, "author": device, "body": {**VIEW, "name": "By a device"}},
        {"ref": B, "kind": kind, "author": bob, "body": {**VIEW, "name": "Bob's", "shared": False}},
    ]
    monkeypatch.setattr(taskviews, "new_kind_events", lambda *_args: events)
    monkeypatch.setattr(taskviews, "open_item", lambda *args, **_kwargs: args[3])

    def account(user: str) -> Any:
        return SimpleNamespace(
            user_id=user, org_log=lambda _org: SimpleNamespace(state=State()), keys=lambda _org: None
        )

    as_ada = taskviews.views(account(ada), C)
    assert {ref: (view["name"], view["owner_id"], view["mine"]) for ref, view in as_ada.items()} == {
        A: ("By Ada's agent", ada, True),
        B: ("Bob's", bob, False),
    }
    as_bob = taskviews.views(account(bob), C)
    assert (as_bob[A]["mine"], as_bob[B]["mine"]) == (False, True)
    assert set(taskviews.listed(as_ada)) == {A}  # Bob's private view is not listed for Ada


def test_listing_and_finding_views() -> None:
    views = {
        A: {"name": "Mine", "shared": False, "mine": True, "deleted": False},
        B: {"name": "Theirs", "shared": False, "mine": False, "deleted": False},
        C: {"name": "mine", "shared": True, "mine": False, "deleted": False},
        F1: {"name": "Gone", "shared": True, "mine": True, "deleted": True},
    }
    listed = taskviews.listed(views)
    assert set(listed) == {A, C}
    assert taskviews.find_view(listed, C) == C
    _refused("view_ambiguous", taskviews.find_view, listed, "MINE")
    _refused("view_unknown", taskviews.find_view, listed, "Theirs")
    assert taskviews.find_view({A: views[A]}, " mine ") == A


def test_view_arguments() -> None:
    assert taskviews.parse_sort(None) == taskviews.DEFAULT_SORT
    assert taskviews.parse_sort(f"field:{F1}:desc") == {"column": f"field:{F1}", "direction": "desc"}
    _refused("sort_invalid", taskviews.parse_sort, "number")
    _refused("column_invalid", taskviews.parse_sort, "nope:asc")
    assert taskviews.parse_columns(None) == ["number", "title", "status", "urgency", "assignee", "activity"]
    assert taskviews.parse_titles([" number = Nr. ", f"field:{F1}=Key"]) == {"number": "Nr.", f"field:{F1}": "Key"}
    for wrong in ("number", "number= ", "number=" + "x" * 61, "number=a\nb"):
        _refused("column_title_invalid", taskviews.parse_titles, [wrong])
    _refused("column_invalid", taskviews.parse_titles, ["nope=X"])
    assert taskviews.parse_columns(" title, number ,") == ["title", "number"]
    for wrong in ("", "title,title", "title,x"):
        _refused("column_invalid", taskviews.parse_columns, wrong)
    assert taskviews.parse_widths(["title=300", "number=40"]) == {"title": 300, "number": 40}
    assert taskviews.parse_widths(["title=20", "number=2000"]) == {"title": 20, "number": 2000}
    for width in ("title=19", "title=2001", "title=x", "title"):
        _refused("width_invalid", taskviews.parse_widths, [width])
    _refused("column_invalid", taskviews.parse_widths, ["nope=100"])
    assert taskviews.parse_range("number", " 10:250 ") == {"min": 10, "max": 250}
    assert taskviews.parse_range("number", ":5") == {"max": 5}
    assert taskviews.parse_range("number", "5:5") == {"min": 5, "max": 5}
    assert taskviews.parse_range("number", f"{2**53 - 1}:") == {"min": 2**53 - 1}
    assert taskviews.parse_range("created", "2026-01-01:") == {"from": "2026-01-01"}
    assert taskviews.parse_range("activity", "2026-01-01:2026-01-31") == {"from": "2026-01-01", "to": "2026-01-31"}
    for kind, text in (
        ("number", "5"),
        ("number", ":"),
        ("number", "0:"),
        ("number", f"{2**53}:"),
        ("number", "-1:"),
        ("number", "x:"),
        ("number", chr(0xFF11) + ":"),  # a digit, but not an ASCII one
        ("number", "9:3"),
        ("created", "2026-02-30:"),
        ("created", ":20260101"),
        ("activity", "2026-02-01:2026-01-01"),
    ):
        _refused("range_invalid", taskviews.parse_range, kind, text)


INTEGER = {"id": F1, "name": "Severity", "type": "integer"}
DATE = {"id": F1, "name": "Due", "type": "date"}
CHOICE = {"id": F1, "name": "Phase", "type": "multi", "options": [{"id": O1, "label": "Fix"}]}


def test_field_filters() -> None:
    assert taskviews.field_filter(INTEGER, "1..5") == {"min": 1, "max": 5}
    assert taskviews.field_filter(INTEGER, "..5") == {"max": 5}
    assert taskviews.field_filter(INTEGER, "3") == {"min": 3, "max": 3}
    assert taskviews.field_filter(DATE, "2026-01-01..") == {"from": "2026-01-01"}
    assert taskviews.field_filter(CHOICE, "fix;Fix") == {"options": [O1]}
    assert taskviews.field_filter({"type": "bool"}, "Ja") == {"bool": "yes"}
    assert taskviews.field_filter({"type": "bool"}, "nein") == {"bool": "no"}
    assert taskviews.field_filter({"type": "bool"}, "EMPTY") == {"bool": "empty"}
    assert taskviews.field_filter({"type": "text"}, " sec ") == {"text": "sec"}
    for field, spec in (
        (INTEGER, ".."),
        (INTEGER, "x..3"),
        (INTEGER, str(2**60)),
        # the one form of an integer bound (the web's `checkRange`): no `_` and no digits that are not ASCII
        (INTEGER, "1_000"),
        (INTEGER, chr(0xFF11)),
        (INTEGER, "1e3"),
        (DATE, "2026-02-30"),
        (CHOICE, ";"),
        ({"type": "bool"}, "maybe"),
        ({"type": "text"}, " "),
    ):
        _refused("field_filter_invalid", taskviews.field_filter, field, spec)
    assert taskviews.field_filter(INTEGER, "-3..+3") == {"min": -3, "max": 3}
    # a reversed range is refused, as `parse_range` and the web refuse it - never an empty result
    _refused("range_invalid", taskviews.field_filter, INTEGER, "5..1")
    _refused("range_invalid", taskviews.field_filter, DATE, "2026-02-01..2026-01-01")
    _refused("option_unknown", taskviews.field_filter, CHOICE, "Other")


def test_rows_against_the_filters_of_a_view() -> None:
    row = {"org_id": A, "wg_id": B, "labels": [L1, C], "values": {F1: 3, F2: [O1]}}
    assert taskviews.row_matches(row, {})
    assert taskviews.row_matches(row, {"orgs": [A], "workgroups": [B], "labels": [L1]})
    assert not taskviews.row_matches(row, {"orgs": [C]})
    assert not taskviews.row_matches(row, {"workgroups": [C]})
    assert not taskviews.row_matches(row, {"labels": [L1, F1]})  # every one of them
    assert taskviews.row_matches(row, {"fields": {F1: {"min": 1, "max": 3}, F2: {"options": [O1]}, C: "x"}})
    assert not taskviews.row_matches(row, {"fields": {F1: {"min": 4}}})
    assert not taskviews.row_matches({**row, "fields_locked": True}, {"fields": {F1: {"min": 1}}})
    # an old view's title column's filter is no row filter here: it is the dashboard's search (`dashboard`), as the web
    assert taskviews.row_matches({**row, "title": "Rotate"}, {"title": "keys"})
    view = {"filters": {"title": "keys"}, "sort": {"column": "activity", "direction": "desc"}}
    assert taskviews.dashboard(A, view)[0].search == "keys"
    # both set (the web reads `title` only without a `search`): the search alone
    both = {**view, "filters": {"title": "keys", "search": "rotate"}}
    assert (taskviews.dashboard(A, both)[0].search, taskviews.dashboard(A, both)[1]) == ("rotate", [])
    # the ranges: task number, the day of creation and of the last activity (local days, both bounds included)
    day = taskviews.local_day("2026-06-15T12:00:00.000Z")
    assert day is not None
    assert day.startswith("2026-06-1")
    assert taskviews.local_day(None) is None
    assert taskviews.local_day("yesterday") is None
    dated = {
        **row,
        "number": 7,
        "created_at": "2026-06-15T12:00:00.000Z",
        "last_activity_at": "2026-06-15T12:00:00.000Z",
    }
    assert taskviews.row_matches(dated, {"number": {"min": 7, "max": 7}})
    assert taskviews.row_matches(dated, {"number": {"max": 9}, "created": {"from": "2026-06-01"}})
    assert taskviews.row_matches(dated, {"activity": {"from": "2026-06-01", "to": "2026-06-30"}})
    assert not taskviews.row_matches(dated, {"number": {"min": 8}})
    assert not taskviews.row_matches(dated, {"created": {"to": "2026-06-01"}})
    assert not taskviews.row_matches(dated, {"activity": {"from": "2026-07-01"}})
    assert not taskviews.row_matches(row, {"number": {"min": 1}})  # no number: in no range
    assert not taskviews.row_matches({**dated, "number": True}, {"number": {"min": 1}})
    assert not taskviews.row_matches(dated, {"number": {"min": "7"}})  # a bound of another type matches nothing
    assert taskviews.row_matches(dated, {"number": "7..9"})  # not a range: no filter
    assert taskviews.within(3, {}, ("min", "max"))
    match = taskviews.value_matches
    assert match({"bool": "empty"}, None)
    assert not match({"bool": "empty"}, False)
    assert match({"bool": "no"}, False)
    assert not match({"bool": "yes"}, None)
    assert not match({"max": 3}, "3")
    assert match({"from": "2026-01-01", "to": "2026-12-31"}, "2026-06-01")
    assert not match({"from": "2026-01-01"}, "2025-12-31")
    assert not match({"to": "2026-01-01"}, 3)
    assert match({"options": [O1]}, O1)
    assert not match({"options": [O1]}, None)
    assert match({"text": "SEC"}, "sec-001")
    assert not match({"text": "x"}, 3)


def test_the_dashboard_of_a_view() -> None:
    view = {
        **VIEW,
        "filters": {
            "status": "todo",
            "github_repo": "o/r",
            "overview": "no_agent",
            "mine": True,
            "search": "x",
            "number": {"min": 2},
            "created": {"from": "2026-01-01"},
            "activity": {"to": "2026-12-31"},
        },
        "sort": {"column": "urgency", "direction": "desc"},
    }
    query, ignored = taskviews.dashboard("org", view)
    assert (query.org, query.wg, query.mine, query.search, query.order, query.details) == (
        "org",
        None,
        True,
        "x",
        "urgency",
        True,
    )
    assert query.filters is not None
    assert (query.filters.status, query.filters.github_repo, query.filters.overview) == ("todo", "o/r", "no-agent")
    assert ignored == []
    plain, ignored = taskviews.dashboard("org", {**VIEW, "filters": {"orgs": [A], "later": 1}, "sort": VIEW["sort"]})
    assert (plain.org, plain.filters, plain.order, ignored) == (None, None, "activity", ["later"])
    # what applying does here on the rows the hub listed (a cut list says so)
    assert taskviews.applied_here(view) == ["filter"]  # repository and search; urgency is a hub order
    latest = {"column": "activity", "direction": "desc"}
    assert taskviews.applied_here({"filters": {"status": "todo"}, "sort": latest}) == []
    # "My tasks" is the hub's filter (`mine=1`): nothing of it is applied here, so a cut list misses none for it
    assert taskviews.applied_here({"filters": {"status": "todo", "mine": True}, "sort": latest}) == []
    assert "mine" not in taskviews.LOCAL_FILTERS
    assert taskviews.applied_here({"filters": {"number": {"min": 1}}, "sort": VIEW["sort"]}) == ["filter", "sort"]
    oldest = {"column": "activity", "direction": "asc"}
    assert taskviews.applied_here({"filters": {}, "sort": oldest}) == ["sort"]


def test_cells_and_their_order() -> None:
    own: dict[str, Any] = {
        "people": {"u1": "Ada"},
        "labels": {L1: {"name": "security", "color": None, "archived": False}},
        "fields": {F1: {"id": F1, "name": "Phase", "type": "single", "options": [{"id": O1, "label": "Fix"}]}},
    }
    other: dict[str, Any] = {
        "people": {"u1": "Ada (B)"},
        "labels": {L1: {"name": "sicherheit", "color": None, "archived": False}},
        "fields": {F1: {"id": F1, "name": "Phase", "type": "single", "options": [{"id": O1, "label": "Behoben"}]}},
    }
    # each row is named by its own organization (a view over several organizations)
    names: dict[str, Any] = {C: own, B: other}
    row: dict[str, Any] = {
        "org_id": C,
        "task_id": A,
        "number": 7,
        "title": "T",
        "github_repo": "o/r",
        "assignee_id": "u1",
        "labels": [L1, "gone"],
        "values": {F1: O1},
    }
    assert taskviews.cell(row, "github_repo", names) == "o/r"
    assert taskviews.cell(row, "assignee", names) == "Ada"
    assert taskviews.cell({**row, "assignee_id": "u2"}, "assignee", names) == "u2"
    assert taskviews.cell({**row, "assignee_id": None}, "assignee", names) is None
    assert taskviews.cell(row, "labels", names) == ["security", "gone"]
    assert taskviews.cell(row, f"field:{F1}", names) == "Fix"
    assert taskviews.cell(row, f"field:{F2}", names) is None
    assert taskviews.cell({**row, "fields_locked": True}, f"field:{F1}", names) == "locked"
    elsewhere = {**row, "org_id": B}
    assert [taskviews.cell(elsewhere, column, names) for column in ("assignee", "labels", f"field:{F1}")] == [
        "Ada (B)",
        ["sicherheit", "gone"],
        "Behoben",
    ]
    # an organization whose names were not read: the IDs and values as they are
    unknown = {**row, "org_id": UNKNOWN}
    assert [taskviews.cell(unknown, column, names) for column in ("assignee", "labels", f"field:{F1}")] == [
        "u1",
        [L1, "gone"],
        O1,
    ]
    assert taskviews.sort_key(True) == (0, 1)
    assert taskviews.sort_key(2.5) == (0, 2.5)
    assert taskviews.sort_key(["B", "a"]) == (1, "b, a")
    assert taskviews.sort_key("Abc") == (1, "abc")
    rows = [
        {**row, "task_id": A, "number": 2},
        {**row, "task_id": B, "number": None},
        {**row, "task_id": C, "number": 10},
    ]
    view = {**VIEW, "columns": ["number", "title"], "sort": {"column": "number", "direction": "desc"}}
    assert [item["task_id"] for item in taskviews.projected(rows, view, names)] == [C, A, B]
    view["sort"] = {"column": "labels", "direction": "asc"}
    empty = [{**row, "task_id": A, "labels": []}, {**row, "task_id": B}]
    assert [item["task_id"] for item in taskviews.projected(empty, view, names)] == [B, A]
    assert taskviews.projected(rows[:1], view, names) == [{"task_id": A, "url": None, "number": 2, "title": "T"}]
    # the link the dashboard row carries (`sessions.task_overview`) stays beside the task's ID
    linked = [{**rows[0], "url": f"https://hub.example/o/{UNKNOWN}/t/{A}"}]
    assert taskviews.projected(linked, view, names)[0]["url"] == f"https://hub.example/o/{UNKNOWN}/t/{A}"
    # codes in their order, not by their text
    view["sort"] = {"column": "urgency", "direction": "desc"}
    urgent = [{**row, "task_id": task, "urgency": code} for task, code in ((A, "low"), (B, "urgent"), (C, "normal"))]
    assert [item["task_id"] for item in taskviews.projected(urgent, view, names)] == [B, C, A]


# --- the import file ---


def test_parse_file() -> None:
    csv_text = "title,Severity,labels\nFirst,3,a;b\nSecond,,\n"
    assert taskimport.parse_file("x.CSV", csv_text) == [
        {"title": "First", "Severity": "3", "labels": "a;b"},
        {"title": "Second", "Severity": "", "labels": ""},
    ]
    assert taskimport.parse_file("x.csv", "title,b\nshort\n") == [{"title": "short", "b": ""}]
    json_text = '[{"title": "T", "n": 3, "f": 1.5, "i": 5.0, "ok": true, "no": false, "none": null, "tags": ["a","b"]}]'
    assert taskimport.parse_file("x.json", json_text) == [
        {"title": "T", "n": "3", "f": "1.5", "i": "5", "ok": "yes", "no": "no", "none": "", "tags": "a;b"}
    ]
    # two equal headers of a CSV file: the second would hide the first
    with pytest.raises(PlatformError) as error:
        taskimport.parse_file("x.csv", "ID,Name,ID\n1,a,2\n")
    assert error.value.fields == {"reason": "column_duplicate", "column": 3}
    for name, text in (
        ("x.csv", "title\nA,B\n"),
        ("x.json", "{"),
        ("x.json", "{}"),
        ("x.json", "[1]"),
        ("x.json", '[{"a": {"b": 1}}]'),
        ("x.json", '[{"a": [1]}]'),
    ):
        _refused("file_invalid", taskimport.parse_file, name, text)
    _refused("file_too_large", taskimport.parse_file, "x.json", "[" + ",".join(["{}"] * 5001) + "]")
    assert taskimport.columns_of([{"a": "1", "b": ""}, {"b": "", "c": ""}]) == ["a", "b", "c"]


def test_the_forms_of_an_import_file(tmp_path: Path) -> None:
    """The delimiter told by the header line, a header-only file, German status words, an empty repository cell and a
    field named like a standard column (`field:<name>`)."""
    assert taskimport.delimiter("a;b;c\n1;2;3") == ";"
    assert taskimport.delimiter("a\tb\n1\t2") == "\t"
    assert taskimport.delimiter('"x;y",b\n') == ","  # a delimiter inside quotes does not count
    assert taskimport.delimiter("title\n") == ","
    assert taskimport.parse_table("x.csv", "title;ID\nA;1\n") == (["title", "ID"], [{"title": "A", "ID": "1"}])
    assert taskimport.parse_table("x.csv", "title\tID\n") == (["title", "ID"], [])  # the columns of a header-only file
    assert taskimport.parse_table("x.json", '[{"a": "1"}]') == (["a"], [{"a": "1"}])
    path = tmp_path / "only.csv"
    path.write_text("title;Nope\n", encoding="utf-8")
    assert taskimport.read_table(str(path)) == (["title", "Nope"], [])
    known: Any = SimpleNamespace(people={}, account=SimpleNamespace(user_id="u1"))
    words = (("In Arbeit", "inProgress"), ("BEGONNEN", "inProgress"), ("offen", "todo"), ("Erledigt", "completed"))
    for word, status in words:
        assert taskimport.plain_cell(known, "status", word) == ("status", status), word
    # a field named like a standard column: the column keeps its name, the field is reached as field:<name>
    status_field = {"id": F2, "name": "Status", "type": "text"}
    mapped = taskimport.mapped_columns(["status", "field:Status"], [status_field], taskimport.Options())
    assert mapped == {"status": "status", "field:Status": f"field:{F2}"}
    zustand = taskimport.Options(mapping=("Zustand=field:status",))
    assert taskimport.mapped_columns(["Zustand"], [status_field], zustand) == {"Zustand": f"field:{F2}"}
    _refused("map_invalid", taskimport.mapped_columns, ["X"], [], taskimport.Options(mapping=("X=field:nope",)))
    # the topic's only unique field is the key: the file must have its column
    _refused("key_column_missing", taskimport.key_field, FIELDS, None, {"Title": "title"})


def test_read_file(tmp_path: Path) -> None:
    path = tmp_path / "tasks.csv"
    path.write_bytes(b"\xef\xbb\xbf" + "title\nÄ\n".encode())
    assert taskimport.read_file(str(path)) == [{"title": "Ä"}]
    _refused("file_unreadable", taskimport.read_file, str(tmp_path / "missing.csv"))
    (tmp_path / "bad.csv").write_bytes(b"\xff\xfe\x00")
    _refused("file_unreadable", taskimport.read_file, str(tmp_path / "bad.csv"))


FIELDS: list[dict[str, Any]] = [
    {"id": F1, "name": "ID", "type": "text", "unique": True},
    {"id": F2, "name": "Severity", "type": "integer"},
]


def test_columns_and_key() -> None:
    ignore = taskimport.Options(ignore=("notes",))
    mapped = taskimport.mapped_columns(["Title", "id", "Severity", "Notes"], FIELDS, ignore)
    assert mapped == {"Title": "title", "id": f"field:{F1}", "Severity": f"field:{F2}"}
    with pytest.raises(PlatformError) as error:
        taskimport.mapped_columns(["title", "Other"], FIELDS, taskimport.Options())
    assert error.value.fields == {"reason": "column_unknown", "column": 2}
    with pytest.raises(PlatformError) as error:
        taskimport.mapped_columns(["title", "TITLE"], FIELDS, taskimport.Options())
    assert error.value.fields == {"reason": "column_duplicate", "column": 2}
    # the headers of a list kept elsewhere: Name is the title, Zuständig/Zustaendig the person (any case)
    seven = ["ID", "Repo", "Name", "Severity", "Zuständig", "Status", "Notes"]
    assert taskimport.mapped_columns(seven, FIELDS, ignore) == {
        "ID": f"field:{F1}",
        "Repo": "repo",
        "Name": "title",
        "Severity": f"field:{F2}",
        "Zuständig": "assignee",
        "Status": "status",
    }
    assert taskimport.mapped_columns(["ZUSTAENDIG"], FIELDS, taskimport.Options())["ZUSTAENDIG"] == "assignee"
    # --map reads any column as a standard column or a field (its name or ID)
    mapping = taskimport.Options(mapping=("Kürzel=id", "Thema=Title", f"Grad={F2}"))
    assert taskimport.mapped_columns(["Kürzel", "Thema", "Grad"], FIELDS, mapping) == {
        "Kürzel": f"field:{F1}",
        "Thema": "title",
        "Grad": f"field:{F2}",
    }
    for wrong in ("Kürzel", "Kürzel=nothing", "=title"):
        _refused("map_invalid", taskimport.mapped_columns, ["Kürzel"], FIELDS, taskimport.Options(mapping=(wrong,)))
    # a --map or --ignore-column naming a column the file lacks, or one column mapped twice: refused, never ignored
    for wrong_options in (
        taskimport.Options(mapping=("Kuerzel=id",)),
        taskimport.Options(ignore=("Notiz",)),
        taskimport.Options(mapping=("Kürzel=id", "kürzel=title")),
    ):
        _refused("map_invalid", taskimport.mapped_columns, ["Kürzel", "Title"], FIELDS, wrong_options)
    with pytest.raises(PlatformError) as error:
        taskimport.mapped_columns(["Kürzel"], FIELDS, taskimport.Options(ignore=("Notiz",)))
    assert "the file does not have" in str(error.value.to_json()["next"])
    # a field's exact name first; `ä`/`ae` alike only when no name is exact, and then two such fields are ambiguous
    sizes = [{"id": C, "name": "Grösse", "type": "text"}, {"id": D, "name": "Groesse", "type": "text"}]
    exact = taskimport.mapped_columns(["Groesse", "GRÖSSE"], sizes, taskimport.Options())
    assert exact == {"Groesse": f"field:{D}", "GRÖSSE": f"field:{C}"}
    assert taskimport.mapped_columns(["groeße"], sizes[:1], taskimport.Options()) == {"groeße": f"field:{C}"}
    _refused("field_ambiguous", taskimport.mapped_columns, ["Groeße"], sizes, taskimport.Options())
    assert taskimport.key_field(FIELDS, None, mapped) == F1
    assert taskimport.key_field(FIELDS, "id", mapped) == F1
    assert taskimport.key_field([*FIELDS, {**FIELDS[0], "id": C, "name": "Other"}], None, mapped) is None
    _refused("key_invalid", taskimport.key_field, FIELDS, "Severity", mapped)
    _refused("key_invalid", taskimport.key_field, [{**FIELDS[0], "archived": True}], "ID", mapped)
    _refused("key_column_missing", taskimport.key_field, FIELDS, "ID", {"Title": "title"})
    assert taskimport.repository(" app ", "example-org") == "example-org/app"
    assert taskimport.repository("o/app", "example-org") == "o/app"
    assert taskimport.repository("app", None) == "app"
    assert taskimport.repository("", "example-org") == ""


# --- links ---


def test_a_link_seen_from_either_task() -> None:
    row = {"link_id": C, "from_task_id": A, "to_task_id": B, "kind": "blocks", "created_by": "u", "created_at": "t"}
    out = tasklinks.link_row({**row, "direction": "out"}, A)
    assert out is not None
    assert (out["other_task_id"], out["relation"]) == (B, "blocks")
    seen_in = tasklinks.link_row({**row, "direction": "in"}, B)
    assert seen_in is not None
    assert (seen_in["other_task_id"], seen_in["relation"]) == (A, "blocked-by")
    for broken in (
        {**row, "direction": "out", "kind": "parent"},
        {**row, "direction": "sideways"},
        {**row, "direction": "out", "to_task_id": "x"},
        {**row, "direction": "out", "link_id": "x"},
    ):
        assert tasklinks.link_row(broken, A) is None
    assert tasklinks.link_row({**row, "direction": "out"}, B) is None


class Hub:
    """An account whose hub answers from a table (`(method, path)` -> answer or error)."""

    origin = "https://hub.example"
    """The address the account signs in with: the origin of the tasks' links (`agent_platform.weblinks`)."""

    def __init__(self, answers: dict[tuple[str, str], Any]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, str, object]] = []

    def unique_name(self, _org: str) -> None:
        """No unique name: the links carry the organization's ID."""

    def call(self, method: str, path: str, body: object | None = None) -> dict[str, Any]:
        self.calls.append((method, path, body))
        found = self.answers[(method, path.split("?", maxsplit=1)[0])]
        if isinstance(found, PlatformError):
            raise found
        answer: dict[str, Any] = found(body) if callable(found) else found
        return answer


def _missing() -> PlatformError:
    return PlatformError("hub_refused", hub_error="not_found", status=404)


def _tasks(*tasks: str) -> dict[tuple[str, str], Any]:
    return {("GET", f"/v1/tasks/{task}"): {"task": {"task_id": task, "wg_id": F1, "org_id": UNKNOWN}} for task in tasks}


def _url(task: str) -> str:
    """The link of a task of `_tasks` (`agent_platform.weblinks`)."""
    return f"https://hub.example/o/{UNKNOWN}/t/{task}"


def test_a_link_between_two_organizations_is_refused_before_it_is_sent() -> None:
    """Two tasks of different organizations: refused here (`link_other_org`), never sent - the hub's `404` for them
    would read as an older hub."""
    apart = Hub({**_tasks(A, B), ("GET", f"/v1/tasks/{B}"): {"task": {"task_id": B, "wg_id": F1, "org_id": C}}})
    _refused("link_other_org", tasklinks.task_link, apart, A, B, "relates")
    assert [call[0] for call in apart.calls] == ["GET", "GET"]


def test_links_on_an_older_hub_and_their_answers() -> None:
    old = Hub(
        {**_tasks(A, B), ("GET", f"/v1/tasks/{A}/links"): _missing(), ("POST", f"/v1/tasks/{A}/links"): _missing()}
    )
    old.answers[("DELETE", f"/v1/tasks/{A}/links/{C}")] = _missing()
    outdated: list[tuple[Any, tuple[str, ...]]] = [
        (tasklinks.task_links, (A,)),
        (tasklinks.task_link, (A, B, "relates")),
        (tasklinks.task_unlink, (A, C)),
    ]
    for call, args in outdated:
        _refused("hub_outdated", call, old, *args)
    _refused("link_kind_invalid", tasklinks.task_link, old, A, B, "parent")
    _refused("link_self", tasklinks.task_link, old, A, A, "relates")

    def stored(body: Any) -> dict[str, Any]:
        return {"link": {"link_id": body["link_id"], "from_task_id": B, "to_task_id": A, "kind": body["kind"]}}

    # an inverse kind is written on the same task with `direction: in`: the link runs from the other task to it
    new = Hub({**_tasks(A, B), ("POST", f"/v1/tasks/{A}/links"): stored})
    made = tasklinks.task_link(new, A, B, "blocked-by")  # type: ignore[arg-type]
    assert (made["link"]["direction"], made["link"]["relation"], made["link"]["other_task_id"]) == (
        "in",
        "blocked-by",
        B,
    )
    # the task's link and the other task's (`agent_platform.weblinks`)
    assert (made["url"], made["link"]["other_url"]) == (_url(A), _url(B))
    sent = {"link_id": made["link"]["link_id"], "to_task_id": B, "kind": "blocks", "direction": "in"}
    assert new.calls[-1][2] == sent
    # a hub that does not know `direction` refuses it by its pointer: an older hub
    unknown = PlatformError("hub_refused", hub_error="request_invalid", status=400)
    unknown.detail = {"pointers": ["/direction"]}
    older = Hub({**_tasks(A, B), ("POST", f"/v1/tasks/{A}/links"): unknown})
    _refused("hub_outdated", tasklinks.task_link, older, A, B, "duplicated-by")
    unknown.detail = {"pointers": "/direction"}
    with pytest.raises(PlatformError) as error:
        tasklinks.task_link(older, A, B, "relates")  # type: ignore[arg-type]
    assert error.value.fields["hub_error"] == "request_invalid"
    wrong = Hub({**_tasks(A, B), ("POST", f"/v1/tasks/{A}/links"): {"link": {"link_id": C}}})
    _refused("response_invalid", tasklinks.task_link, wrong, A, B, "relates")
    refused = Hub(
        {**_tasks(A, B), ("POST", f"/v1/tasks/{A}/links"): PlatformError("hub_refused", hub_error="id_conflict")}
    )
    with pytest.raises(PlatformError) as error:
        tasklinks.task_link(refused, A, B, "relates")  # type: ignore[arg-type]
    assert error.value.fields["hub_error"] == "id_conflict"
    # only the hub's `conflict` (the link exists, either way round) and its bound of a task's links have next steps
    cases: list[tuple[str, int, dict[str, object], str | None]] = [
        ("conflict", 409, {}, "link_exists"),
        ("quota_exceeded", 413, {"quota": {"scope": "task"}}, "link_limit"),
        # any other 409, 413 or 429 keeps its generic handling
        ("id_conflict", 409, {}, None),
        ("quota_exceeded", 413, {"quota": {"scope": "org"}}, None),
        ("quota_exceeded", 413, {"quota": "task"}, None),
        ("rate_limited", 429, {}, None),
    ]
    for hub_error, status, detail, reason in cases:
        refusal = PlatformError("hub_refused", hub_error=hub_error, status=status)
        refusal.detail = detail
        answers: dict[tuple[str, str], Any] = {
            **_tasks(A, B),
            ("POST", f"/v1/tasks/{A}/links"): refusal,
            ("GET", f"/v1/tasks/{A}/links"): {"links": []},
        }
        with pytest.raises(PlatformError) as error:
            tasklinks.task_link(Hub(answers), A, B, "relates")  # type: ignore[arg-type]
        assert (_reason(error), error.value.fields["hub_error"], error.value.fields["status"]) == (
            reason,
            hub_error,
            status,
        )
        if reason is not None:
            next_step = str(error.value.to_json()["next"])
            assert "task links" in next_step or "unlink" in next_step
    gone = Hub(
        {
            **_tasks(A),
            ("DELETE", f"/v1/tasks/{A}/links/{C}"): _missing(),
            ("GET", f"/v1/tasks/{A}/links"): {"links": []},
        }
    )
    with pytest.raises(PlatformError) as error:
        tasklinks.task_unlink(gone, A, C)  # type: ignore[arg-type]
    assert (error.value.code, _reason(error)) == ("not_found", "link_unknown")


def test_a_link_that_exists_is_named() -> None:
    """A `conflict` names the existing link (ADR-455 section 4): of the same relation first, else the reverse pair;
    when the links cannot be read, the refusal as it is; other refusals of `unlink` and `links` pass as they are."""
    conflict = PlatformError("hub_refused", hub_error="conflict", status=409)
    stored = [
        {"link_id": D, "from_task_id": B, "to_task_id": A, "kind": "relates", "direction": "in"},
        {"link_id": C, "from_task_id": A, "to_task_id": B, "kind": "relates", "direction": "out"},
    ]
    shown = Hub(
        {**_tasks(A, B), ("POST", f"/v1/tasks/{A}/links"): conflict, ("GET", f"/v1/tasks/{A}/links"): {"links": stored}}
    )
    with pytest.raises(PlatformError) as error:
        tasklinks.task_link(shown, A, B, "relates")  # type: ignore[arg-type]
    assert (error.value.fields["link_id"], error.value.fields["relation"]) == (D, "relates")
    with pytest.raises(PlatformError) as error:
        tasklinks.task_link(shown, A, B, "blocks")  # type: ignore[arg-type]
    assert error.value.fields["link_id"] == D
    # the links cannot be read: the refusal as it is
    shown.answers[("GET", f"/v1/tasks/{A}/links")] = PlatformError("hub_refused", hub_error="forbidden")
    with pytest.raises(PlatformError) as error:
        tasklinks.task_link(shown, A, B, "relates")  # type: ignore[arg-type]
    assert "link_id" not in error.value.fields
    other = Hub(
        {**_tasks(A), ("DELETE", f"/v1/tasks/{A}/links/{C}"): PlatformError("hub_refused", hub_error="forbidden")}
    )
    other.answers[("GET", f"/v1/tasks/{A}/links")] = PlatformError("hub_refused", hub_error="forbidden")
    calls: list[tuple[Any, tuple[str, ...]]] = [(tasklinks.task_unlink, (A, C)), (tasklinks.task_links, (A,))]
    for call, args in calls:
        with pytest.raises(PlatformError) as error:
            call(other, *args)
        assert error.value.fields["hub_error"] == "forbidden"
    odd = Hub({**_tasks(A), ("DELETE", f"/v1/tasks/{A}/links/{C}"): {"link_id": B}})
    _refused("response_invalid", tasklinks.task_unlink, odd, A, C)


# --- the history join ---


class State:
    def __init__(self, principals: dict[str, Any]) -> None:
        self.principals = principals

    def acting(self, principal: str) -> str:
        return "u1" if principal in ("u1", "agent1") else principal


class Principal:
    def __init__(self, kind: str) -> None:
        self.kind = kind


def _join() -> taskhistory.Join:
    join = object.__new__(taskhistory.Join)
    join.state = State({"u1": Principal("user"), "agent1": Principal("agent")})  # type: ignore[assignment]
    join.people = {"u1": "Ada"}
    join.topics = {A: "Security"}
    join.fields = {
        F1: {"id": F1, "name": "Phase", "type": "single", "options": [{"id": O1, "label": "Fix"}]},
        F2: {"id": F2, "name": "Severity", "type": "integer"},
    }
    join.defined = {}
    join.labels = {L1: {"name": "security", "color": None, "archived": False}}
    join.entries = []
    join.account = Hub({**_tasks(B), ("GET", f"/v1/tasks/{C}"): _missing()})  # type: ignore[assignment]
    join.org = UNKNOWN
    join.reads = {}
    join.links_checked = True
    return join


def _row(at: str, action: str, detail: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"at": at, "action": action, "detail": detail, "actor_kind": "user", "actor_id": "u1", **extra}


def test_the_day_ranges_use_the_local_day_of_this_computer(monkeypatch: pytest.MonkeyPatch) -> None:
    """A moment near midnight UTC falls on another local day east and west of UTC (the web's `localDay` alike)."""
    late, early = "2026-06-15T23:30:00.000Z", "2026-06-15T00:30:00.000Z"
    row = {"number": 7, "created_at": late, "last_activity_at": early}
    zones = (("Europe/Zurich", ("2026-06-16", "2026-06-15")), ("America/New_York", ("2026-06-15", "2026-06-14")))
    for zone, days in zones:
        monkeypatch.setenv("TZ", zone)
        time.tzset()
        try:
            assert (taskviews.local_day(late), taskviews.local_day(early)) == days, zone
            assert taskviews.row_matches(row, {"created": {"from": days[0], "to": days[0]}}), zone
            assert taskviews.row_matches(row, {"activity": {"from": days[1], "to": days[1]}}), zone
            assert not taskviews.row_matches(row, {"created": {"to": "2026-06-14"}}), zone
        finally:
            monkeypatch.undo()
            time.tzset()


def test_history_from_the_audit_rows() -> None:
    join = _join()
    join.audit(
        [
            _row(
                "2026-12-01T10:00:00.000Z",
                "task.create",
                {"origin": "browser", "imported": True, "urgency": "high", "assignee_id": "u1", "topic_id": A},
            ),
            # the close the status causes, at the same moment (listed first): the status comes first
            _row("2026-12-01T11:00:00.000Z", "task.close", {"by": "user"}),
            _row("2026-12-01T11:00:00.000Z", "task.fields", {"status": "completed", "assignee_id": None}, agent_id="x"),
            _row(
                "2026-12-01T12:00:00.000Z",
                "task.link",
                {"link_id": C, "kind": "blocks", "other_task_id": B, "direction": "in"},
            ),
            _row(
                "2026-12-01T13:00:00.000Z",
                "task.unlink",
                {"link_id": C, "kind": "relates", "other_task_id": B, "direction": "out"},
                actor_kind="main_agent",
                on_behalf_of="u1",
            ),
            _row("2026-12-01T13:30:00.000Z", "event.append", {"kind": "task.meta"}),
            # a link to a task this user cannot read: never its ID
            _row("2026-12-01T13:40:00.000Z", "task.link", {"link_id": A, "kind": "relates", "other_task_id": C}),
            _row("2026-12-01T13:41:00.000Z", "task.unlink", {"link_id": A, "kind": "relates", "other_task_id": C}),
            # reopened: the status leaves completed
            _row("2026-12-01T14:00:00.000Z", "task.fields", {"status": "todo"}),
        ]
    )
    entries = join.sorted()
    assert [(e["field"], e["old"], e["new"]) for e in entries] == [
        ("task", None, "imported"),
        ("status", None, "todo"),
        ("urgency", None, "high"),
        ("person", None, "Ada"),
        ("topic", None, "Security"),
        ("status", "todo", "completed"),
        ("person", "Ada", None),
        ("state", "open", "closed"),
        # the other task's link only when this user reads it (`agent_platform.weblinks`)
        ("link", None, {"link_id": C, "relation": "blocked-by", "task_id": B, "url": _url(B)}),
        ("link", {"link_id": C, "relation": "relates", "task_id": B, "url": _url(B)}, None),
        ("link", None, {"link_id": A, "relation": "relates", "task_id": "unreadable", "url": None}),
        ("link", {"link_id": A, "relation": "relates", "task_id": "unreadable", "url": None}, None),
        ("status", "completed", "todo"),
        ("state", "closed", "open"),
    ]
    assert [e["by_agent"] for e in entries][5:10] == [True, True, False, False, True]
    assert entries[9]["actor"] == "Ada"
    # each other task is asked once
    assert [call[1] for call in join.account.calls] == [f"/v1/tasks/{B}", f"/v1/tasks/{C}"]  # type: ignore[attr-defined]
    closed = _join()
    closed.audit(
        [
            _row("2026-12-01T10:00:00.000Z", "task.create", {"origin": "browser", "captured": True, "urgency": "low"}),
            _row("2026-12-01T11:00:00.000Z", "task.close", {"by": "user"}),
            _row("2026-12-01T11:30:00.000Z", "task.fields", {"status": "completed"}),  # unchanged: no entry
            _row("2026-12-01T12:00:00.000Z", "task.fields", {"status": "inProgress"}),
        ]
    )
    assert [(e["field"], e["old"], e["new"]) for e in closed.sorted()][-3:] == [
        ("state", "open", "closed"),
        ("status", "completed", "inProgress"),
        ("state", "closed", "open"),
    ]
    _history_of_prompts()
    failing = _join()
    forbidden = PlatformError("hub_refused", hub_error="forbidden")
    failing.account = Hub({("GET", f"/v1/tasks/{C}"): forbidden})  # type: ignore[assignment]
    with pytest.raises(PlatformError):
        failing.readable(C)
    older = _join()
    older.audit(
        [
            _row("2026-12-01T10:00:00.000Z", "task.create", {"origin": "browser"}),
            _row("2026-12-01T11:00:00.000Z", "task.fields", {"urgency": "low", "topic_id": B}),
            _row("2026-12-01T12:00:00.000Z", "task.fields", {"status": "completed"}),
        ]
    )
    # a task created with an agent starts as inProgress, the status the hub stores for it
    assert [(e["field"], e["old"], e["new"]) for e in older.sorted()] == [
        ("task", None, "created"),
        ("status", None, "inProgress"),
        ("urgency", "not recorded", "low"),
        ("topic", "not recorded", B),
        ("status", "inProgress", "completed"),
    ]
    captured = _join()
    captured.audit(
        [
            _row("2026-12-01T10:00:00.000Z", "task.close", {"by": "hub"}, actor_kind="hub", actor_id=None),
            _row("2026-12-01T10:00:01.000Z", "task.create", {"origin": "browser", "captured": True}),
        ]
    )
    # the creation comes first; an actor without an ID has no name
    shown = [(e["new"], e["actor"]) for e in captured.sorted()]
    assert shown == [("captured", "Ada"), ("todo", "Ada"), ("closed", None)]


def _history_of_prompts() -> None:
    """The status rows the hub writes when the first prompt starts a captured task and a prompt reopens it."""
    join = _join()
    join.audit(
        [
            _row("2026-12-01T10:00:00.000Z", "task.create", {"origin": "browser", "captured": True}),
            _row("2026-12-01T10:05:00.000Z", "task.fields", {"status": "inProgress"}),
            _row("2026-12-01T11:00:00.000Z", "task.close", {"by": "user"}),
            _row("2026-12-01T11:00:00.000Z", "task.fields", {"status": "completed"}),
            _row("2026-12-01T12:00:00.000Z", "task.fields", {"status": "inProgress"}),
        ]
    )
    assert [(e["field"], e["old"], e["new"]) for e in join.sorted()][1:] == [
        ("status", None, "todo"),
        ("status", "todo", "inProgress"),
        ("status", "inProgress", "completed"),
        ("state", "open", "closed"),
        ("status", "completed", "inProgress"),
        ("state", "closed", "open"),
    ]


def test_the_history_asks_about_at_most_fifty_other_tasks() -> None:
    join = _join()
    join.reads = {uuid7(): True for _ in range(taskhistory.READS_MAX)}
    assert taskhistory.READS_MAX == 50
    # beyond the bound: not asked, not known (never its ID), and the history says so
    assert (join.links_checked, join.readable(B), join.links_checked) == (True, None, False)
    assert join.account.calls == []  # type: ignore[attr-defined]
    known = next(iter(join.reads))
    assert join.readable(known) is True
    # the link rows: unchecked beyond the bound, unreadable only after a 404
    join.link_row("2026-12-01T10:00:00.000Z", {}, {"link_id": A, "kind": "relates", "other_task_id": B}, True)
    join.reads = {}
    join.link_row("2026-12-01T10:01:00.000Z", {}, {"link_id": A, "kind": "relates", "other_task_id": C}, False)
    join.link_row("2026-12-01T10:02:00.000Z", {}, {"link_id": A, "kind": "relates", "other_task_id": 3}, False)
    assert [entry["new"] or entry["old"] for entry in join.sorted()] == [
        {"link_id": A, "relation": "relates", "task_id": "unchecked", "url": None},
        {"link_id": A, "relation": "relates", "task_id": "unreadable", "url": None},
        {"link_id": A, "relation": "relates", "task_id": "unreadable", "url": None},
    ]


def _event(seq: int, kind: str, body: dict[str, Any] | None, author: str = "u1") -> dict[str, Any]:
    found: dict[str, Any] = {"seq": seq, "kind": kind, "author": author, "ts": f"2026-12-02T10:00:0{seq}.000Z"}
    return {**found, "locked": True} if body is None else {**found, "body": body}


def test_history_from_the_signed_events() -> None:
    join = _join()
    join.events(
        [
            _event(1, "task.meta", {"title": "First"}),
            _event(2, "task.fields", {"values": {F1: O1, F2: 3}, "labels": [L1]}, author="agent1"),
            _event(3, "task.meta", {"title": "First", "github_repo": "o/r"}),
            _event(4, "task.meta", None),
            _event(5, "task.meta", {"title": "Second"}),
            _event(6, "task.fields", {"values": {F2: 4, F1: O1}, "labels": [L1]}),
            _event(7, "task.fields", None),
            _event(8, "task.fields", {"values": {F2: 4, UNKNOWN: 1}, "labels": []}),
            _event(9, "task.fields", {"values": {"x": 1}}),
            _event(8, "task.fields", {"values": {F2: 4}, "labels": [L1]}, author="device"),
        ]
    )
    shown = [(e["field"], e["old"], e["new"], e["by_agent"]) for e in join.sorted()]
    assert shown == [
        ("title", None, "First", False),
        ("Phase", None, "Fix", True),
        ("Severity", None, 3, True),
        ("labels", [], ["security"], True),
        ("github_repo", None, "o/r", False),
        ("task.meta", None, "locked", False),
        ("title", "locked", "Second", False),
        ("Severity", 3, 4, False),
        ("task.fields", None, "locked", False),
        # after a locked event: every value it carries, the old one locked (a field it no longer carries, and no label,
        # names no change: "locked -> none" says nothing, as the web)
        ("Severity", "locked", 4, False),
        (UNKNOWN, "locked", 1, False),
        # the device's event of the same second, read after the body that does not fit: that body is as unknown as a
        # locked one, so the device's values come from "locked" - its change is never credited to the device
        ("Severity", "locked", 4, False),
        ("labels", "locked", ["security"], False),
        ("task.fields", None, "locked", False),
    ]
    assert join.sorted()[7]["field_id"] == F2


def test_the_history_reads_only_its_two_kinds_of_the_task(monkeypatch: pytest.MonkeyPatch) -> None:
    """`task_events`: only `task.meta` and `task.fields` of the task, in scope order (an event of another kind or task
    the hub answered changes no history and counts as not verified)."""
    meta = {"scope_seq": 2, "kind": "task.meta", "task": A}
    other_kind = {"scope_seq": 1, "kind": "prompt", "task": A}
    other_task = {"scope_seq": 3, "kind": "task.fields", "task": B}
    monkeypatch.setattr(taskhistory, "scope_events", lambda *_args: [meta, other_kind])
    monkeypatch.setattr(customfields, "new_kind_events", lambda *_args: [other_task])
    monkeypatch.setattr(taskhistory, "open_item", lambda *args, **_kwargs: args[3])
    found, unverified = taskhistory.task_events(SimpleNamespace(keys=lambda _org: None), C, F1, A)  # type: ignore[arg-type]
    assert (found, unverified) == ([meta], 2)
    # an event that does not open stays in its place as a marker of the kind asked for, and counts as not verified
    broken = {"scope_seq": 4, "kind": "task.fields", "task": A}
    monkeypatch.setattr(customfields, "new_kind_events", lambda *_args: [broken])
    monkeypatch.setattr(taskhistory, "open_item", lambda *args, **_kwargs: None if args[3] is broken else args[3])
    found, unverified = taskhistory.task_events(SimpleNamespace(keys=lambda _org: None), C, F1, A)  # type: ignore[arg-type]
    assert (found, unverified) == ([meta, {"kind": "task.fields", "unverified": True}], 2)


def test_the_history_starts_from_locked_after_an_unverified_event() -> None:
    join = _join()
    join.events(
        [
            _event(1, "task.meta", {"title": "First"}),
            _event(2, "task.fields", {"values": {F2: 3}, "labels": [L1]}),
            {"kind": "task.meta", "unverified": True},
            {"kind": "task.fields", "unverified": True},
            # no entry for the unverified events; the equal values after them come from "locked"
            _event(5, "task.meta", {"title": "First"}),
            _event(6, "task.fields", {"values": {F2: 3}, "labels": [L1]}),
            # the lock is over: an equal value is no change again
            _event(7, "task.fields", {"values": {F2: 3}, "labels": [L1]}),
            # an empty text after a lock names no change ("locked -> none" says nothing), as a value of `task.fields`
            _event(8, "task.meta", None),
            _event(9, "task.meta", {"title": "First", "description": ""}),
        ]
    )
    assert [(e["field"], e["old"], e["new"]) for e in join.sorted()] == [
        ("title", None, "First"),
        ("Severity", None, 3),
        ("labels", [], ["security"]),
        ("title", "locked", "First"),
        ("Severity", "locked", 3),
        ("labels", "locked", ["security"]),
        ("task.meta", None, "locked"),
        ("title", "locked", "First"),
    ]
    # an empty text against no earlier one is no change either
    fresh = _join()
    fresh.events([_event(1, "task.meta", {"title": "One", "description": ""})])
    assert [(e["field"], e["old"], e["new"]) for e in fresh.sorted()] == [("title", None, "One")]


def test_history_of_a_device_author() -> None:
    join = _join()
    join.events([_event(1, "task.meta", {"title": "T"}, author="device")])
    entry = join.sorted()[0]
    assert (entry["actor_kind"], entry["actor"], entry["by_agent"]) == (None, None, False)


def test_unique_values_of_the_import_stay_values() -> None:
    assert customfields.unique_values(FIELDS, {F1: "A", F2: 3}) == {F1: "a"}
