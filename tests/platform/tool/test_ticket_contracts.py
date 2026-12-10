"""Every sealed body the agent tool writes for ADR-455 matches its contract (`contracts/events/objects.json`):
`view.profile` (saved and deleted views with every filter), `task.fields`, `label.profile` and `topic.fields`, checked
with the contracts harness; and a view the web client saves is read by the tool."""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from agent_platform import customfields, labels, taskviews
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import uuid7
from tests.platform.contracts.harness import Contracts

ORG, WG, TOPIC, USER, F1, F2, F3, F4, O1, L1, L2 = (uuid7() for _ in range(11))
FIELDS: list[dict[str, Any]] = [
    {"id": F1, "name": "Severity", "type": "integer", "min": 1, "max": 10},
    {"id": F2, "name": "Phase", "type": "multi", "options": [{"id": O1, "label": "Fix"}]},
    {"id": F3, "name": "Active", "type": "bool"},
    {"id": F4, "name": "Stage", "type": "single", "options": [{"id": O1, "label": "Fix"}]},
]


@pytest.fixture(scope="module")
def contracts() -> Contracts:
    return Contracts.load()


@pytest.fixture
def written(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    """The bodies sealed instead of sent: `(kind, body)`."""
    found: list[tuple[str, Any]] = []

    def capture(_account: Any, _org: str, _scope: Any, kind: str, body: Any, **_extra: str) -> dict[str, Any]:
        found.append((kind, body))
        return {}

    for module in (taskviews, customfields, labels):
        monkeypatch.setattr(module, "seal", capture)
        monkeypatch.setattr(module, "posted", lambda _account, _event: 1)
    monkeypatch.setattr(labels, "labels", lambda _a, _o: {L1: {"name": "security", "color": None, "archived": False}})
    monkeypatch.setattr(customfields, "definitions", lambda _a, _o, topic=None: {TOPIC: FIELDS})
    monkeypatch.setattr(taskviews, "views", lambda _a, _o: {})  # no stored view unless a test names some
    return found


def _account() -> Any:
    member = SimpleNamespace(kind="user")
    state = SimpleNamespace(workgroups={WG}, member=lambda user: member if user == USER else None)
    return SimpleNamespace(
        user_id=USER,
        me=lambda: {"orgs": [{"org_id": ORG}]},
        org_log=lambda _org: SimpleNamespace(state=state),
        # the re-read right before a write (`Account.fresh_reads`): these tests read no cache
        fresh_reads=contextlib.nullcontext,
    )


def test_saved_views_match_the_contract(contracts: Contracts, written: list[tuple[str, Any]]) -> None:
    filters = {
        "orgs": [ORG],
        "workgroups": [WG],
        "state": "idle",
        "overview": "no-agent",
        "status": "todo",
        "urgency": "high",
        "assignee": "me",
        "topic": TOPIC,
        "github_org": "example-org",
        "github_repo": "example-org/app",
        "labels": ["security"],
        "fields": ["Severity=2..5", "Phase=Fix", "Active=empty"],
        "mine": True,
        "search": " keys ",
        "title": "rotate",  # never written: the one search is `search` (the web writes no `title` either)
        "not_unique": True,
    }
    columns = ",".join([*taskviews.COLUMNS, f"field:{F1}"])
    change = taskviews.ViewChange(
        shared=True,
        filters=filters,
        columns=columns,
        sort=f"field:{F1}:asc",
        widths=("title=20", "number=2000"),
        titles=("number=Nr.", f"field:{F1}=Schwere"),
    )
    saved = taskviews.view_save(_account(), ORG, "Security", change)
    assert saved["titles"] == {"number": "Nr.", f"field:{F1}": "Schwere"}
    plain_change = taskviews.ViewChange(filters={"assignee": "none", "topic": "none"})
    plain = taskviews.view_save(_account(), ORG, "Plain", plain_change)
    # grouped views (ADR-455 section 5a): `labels` for label, `field:<id>` for a single choice field of the topic
    by_label = taskviews.ViewChange(group_by="label", collapsed=("none", L1, "todo"))
    labelled = taskviews.view_save(_account(), ORG, "By label", by_label)
    by_stage = taskviews.ViewChange(filters={"topic": TOPIC}, group_by="field:stage")
    staged = taskviews.view_save(_account(), ORG, "By stage", by_stage)
    board = taskviews.view_save(_account(), ORG, "Board", taskviews.ViewChange(mode="board"))
    assert (labelled["group_by"], labelled["collapsed"]) == ("labels", ["none", L1, "todo"])
    assert staged["group_by"] == f"field:{F4}"
    assert "collapsed" not in staged
    assert board["mode"] == "board"
    for kind, body in written:
        assert kind == "view.profile"
        contracts.validate("events/view.profile.json", body)
    assert written[0][1]["filters"] == {
        "orgs": [ORG],
        "workgroups": [WG],
        "state": "idle",
        "overview": "no_agent",
        "status": "todo",
        "urgency": "high",
        "assignee": USER,
        "topic": TOPIC,
        "github_org": "example-org",
        "github_repo": "example-org/app",
        "labels": [L1],
        "fields": {F1: {"min": 2, "max": 5}, F2: {"options": [O1]}, F3: {"bool": "empty"}},
        "mine": True,
        "search": "keys",
        "not_unique": True,
    }
    assert (saved["mode"], plain["mode"]) == ("table", "list")
    assert plain["columns"] == list(taskviews.DEFAULT_COLUMNS)
    assert plain["filters"] == {"assignee": "none", "topic": "none"}


def test_a_deleted_view_matches_the_contract(
    contracts: Contracts, written: list[tuple[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    view = {
        "name": "Mine",
        "shared": False,
        "mode": "list",
        "filters": {"mine": True},
        "columns": ["number"],
        "sort": {"column": "activity", "direction": "desc"},
        "widths": {},
        "group_by": None,
        "collapsed": [],
        "titles": {},
        "deleted": False,
        "locked": False,
        "mine": True,
        "owner_id": USER,
    }
    monkeypatch.setattr(taskviews, "views", lambda _a, _o: {L1: view})
    taskviews.view_delete(_account(), ORG, "Mine")
    contracts.validate("events/view.profile.json", written[-1][1])
    assert written[-1][1]["deleted"] is True


STORED: dict[str, Any] = {
    "name": "Security",
    "shared": False,
    "mode": "table",
    "filters": {"topic": TOPIC, "title": "keys"},
    "columns": ["number", "title", f"field:{F1}"],
    "sort": {"column": "number", "direction": "asc"},
    "widths": {"title": 300},
    "group_by": "status",
    "collapsed": ["todo"],
    "titles": {"number": "Nr."},
    "deleted": False,
    "locked": False,
    "mine": True,
    "owner_id": USER,
}


def test_new_versions_of_a_view_keep_its_body(
    contracts: Contracts, written: list[tuple[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`task view save --view`, `rename` and `share` start from the stored body and change only what they are
    given; another member's view and a locked one are refused."""
    found = {L1: dict(STORED)}
    monkeypatch.setattr(taskviews, "views", lambda _a, _o: found)
    kept = {key: STORED[key] for key in ("columns", "sort", "widths", "group_by", "collapsed", "titles")}
    # the stored `title` of an earlier version is written again as the search, never as `title` (the web alike)
    kept["filters"] = {"topic": TOPIC, "search": "keys"}
    resorted = taskviews.ViewChange(sort="urgency:desc")
    sorted_only = taskviews.view_save(_account(), ORG, "Security", resorted, "Security")
    assert sorted_only == {
        "org_id": ORG,
        "view_id": L1,
        "name": "Security",
        "shared": False,
        "mode": "table",
        **kept,
        "sort": {"column": "urgency", "direction": "desc"},
    }
    change = taskviews.ViewChange(
        shared=True,
        mode="list",
        filters={"status": "todo", "mine": False},
        columns="title",
        widths=("title=100",),
        collapsed=("inProgress",),
        titles=("title=Titel",),
    )
    replaced = taskviews.view_save(_account(), ORG, "Security 2", change, L1)
    # each filter given replaces only that filter: the stored topic filter and search are kept (ADR-455 section 6)
    assert (replaced["shared"], replaced["mode"], replaced["filters"], replaced["columns"]) == (
        True,
        "list",
        {"topic": TOPIC, "search": "keys", "status": "todo"},
        ["title"],
    )
    # `--clear-filters` drops the stored ones: only the filters given are written
    fresh = taskviews.ViewChange(filters={"status": "todo"}, cleared=frozenset({"filters"}))
    assert taskviews.view_save(_account(), ORG, "Security", fresh, L1)["filters"] == {"status": "todo"}
    assert taskviews.merged_filters({"fields": {F1: {"min": 1}}, "mine": True}, {"fields": {F2: {"text": "x"}}}) == {
        "mine": True,
        "fields": {F1: {"min": 1}, F2: {"text": "x"}},
    }
    # a stored `title` beside a `search` is dropped: the web reads `title` only without a search
    assert taskviews.merged_filters({"title": "keys", "search": "rotate"}, {}) == {"search": "rotate"}
    assert taskviews.merged_filters({"title": "keys"}, {"search": "new"}) == {"search": "new"}
    assert (replaced["widths"], replaced["collapsed"], replaced["titles"]) == (
        {"title": 100},
        ["inProgress"],
        {"title": "Titel"},
    )
    assert replaced["group_by"] == "status"
    # the stored widths, grouping, closed groups and display names can be dropped
    dropped = taskviews.ViewChange(cleared=frozenset(taskviews.OPTIONAL))
    bare = taskviews.view_save(_account(), ORG, "Security", dropped, L1)
    assert not set(taskviews.OPTIONAL) & set(bare)
    assert (bare["columns"], bare["filters"]) == (STORED["columns"], kept["filters"])
    renamed = taskviews.view_rename(_account(), ORG, "security", " Security list ")
    plain = {"name": "Security list", "shared": False, "mode": "table"}
    assert renamed == {"org_id": ORG, "view_id": L1, **plain, **kept}
    shared = taskviews.view_share(_account(), ORG, L1, True)
    assert (shared["shared"], shared["name"], shared["titles"]) == (True, "Security", {"number": "Nr."})
    for _kind, body in written:
        contracts.validate("events/view.profile.json", body)
    with pytest.raises(PlatformError) as error:
        taskviews.view_rename(_account(), ORG, L1, "")
    assert error.value.fields["reason"] == "view_name_invalid"
    # a name another of the user's own listed views has (case-insensitive) is refused; another member's shared view
    # or a deleted one of that name is no obstacle
    found[L2] = {**STORED, "name": "Triage"}
    taken_calls: list[Callable[[], object]] = [
        lambda: taskviews.view_save(_account(), ORG, " triage ", taskviews.ViewChange()),
        lambda: taskviews.view_save(_account(), ORG, "TRIAGE", taskviews.ViewChange(), L1),
        lambda: taskviews.view_rename(_account(), ORG, L1, "Triage"),
    ]
    for taken in taken_calls:
        with pytest.raises(PlatformError) as error:
            taken()
        assert error.value.fields["reason"] == "view_name_taken"
        assert "Another of your own views" in str(error.value.to_json()["next"])
    # only a new name is checked (the web alike): an unchanged name and a change of case only are kept beside an
    # older duplicate among the user's own views
    found[L2] = {**STORED, "name": "security"}
    assert taskviews.view_save(_account(), ORG, "Security", taskviews.ViewChange(), L1)["name"] == "Security"
    assert taskviews.view_rename(_account(), ORG, L1, "SECURITY")["name"] == "SECURITY"
    for other in ({"mine": False, "shared": True}, {"deleted": True}):
        found[L2] = {**STORED, "name": "Triage", **other}
        assert taskviews.view_rename(_account(), ORG, L1, "Triage")["name"] == "Triage"
    del found[L2]
    refusals: tuple[tuple[dict[str, Any], str], ...] = (
        ({"mine": False, "shared": True}, "view_not_owned"),
        ({"locked": True}, "view_locked"),
    )
    for change_of_view, reason in refusals:
        found[L1] = {**STORED, **change_of_view}
        calls: list[Callable[[], object]] = [
            lambda: taskviews.view_share(_account(), ORG, L1, False),
            lambda: taskviews.view_rename(_account(), ORG, L1, "X"),
            lambda: taskviews.view_delete(_account(), ORG, L1),
            lambda: taskviews.view_save(_account(), ORG, "X", taskviews.ViewChange(), L1),
        ]
        for call in calls:
            with pytest.raises(PlatformError) as error:
                call()
            assert error.value.fields["reason"] == reason


def test_a_view_of_the_web_client_is_read(contracts: Contracts) -> None:
    """A body as the web client saves it (every key of `view_filters`) is valid and read as it is."""
    body = {
        "name": "Web",
        "shared": True,
        "mode": "table",
        "filters": {
            "orgs": [ORG],
            "workgroups": [WG],
            "labels": [L1],
            "fields": {F1: {"min": 1}, F2: {"options": [O1]}, F3: {"bool": "yes"}},
            "github_repo": "example-org/app",
            "search": "x",
            "title": "keys",
            "not_unique": True,
            "number": {"min": 1, "max": 99},
            "created": {"from": "2026-01-01"},
            "activity": {"to": "2026-12-31"},
        },
        "columns": ["title", "assignee", "github_repo", "activity", f"field:{F1}"],
        "sort": {"column": "activity", "direction": "desc"},
        "widths": {"title": 20},
        "group_by": f"field:{F4}",
        "collapsed": ["none", O1],
        "titles": {f"field:{F1}": "Severity (1-10)"},
    }
    contracts.validate("events/view.profile.json", body)
    stored = taskviews.stored_view(body)
    assert stored is not None
    assert (stored["filters"], stored["columns"], stored["widths"]) == (body["filters"], body["columns"], {"title": 20})
    assert (stored["group_by"], stored["collapsed"]) == (f"field:{F4}", ["none", O1])
    assert stored["titles"] == {f"field:{F1}": "Severity (1-10)"}


def test_fields_labels_and_definitions_match_the_contract(contracts: Contracts, written: list[tuple[str, Any]]) -> None:
    customfields.write(None, (ORG, WG, uuid7()), {F1: 3, F2: [O1], F3: False}, [L1])  # type: ignore[arg-type]
    customfields.write(None, (ORG, WG, uuid7()), {}, [])  # type: ignore[arg-type]
    labels._post(None, ORG, uuid7(), {"name": "ops", "color": "red", "archived": True})  # type: ignore[arg-type]
    labels._post(None, ORG, uuid7(), {"name": "plain", "color": None, "archived": False})  # type: ignore[arg-type]
    empty = {**FIELDS[1], "id": uuid7(), "name": "Empty", "options": []}
    customfields._post_definitions(None, ORG, TOPIC, [*FIELDS, empty])  # type: ignore[arg-type]
    schema = {
        "task.fields": "events/task.fields.json",
        "label.profile": "events/label.profile.json",
        "topic.fields": "events/topic.fields.json",
    }
    kinds = [kind for kind, _body in written]
    assert kinds == ["task.fields", "task.fields", "label.profile", "label.profile", "topic.fields"]
    for kind, body in written:
        contracts.validate(schema[kind], body)
