"""Every sealed body the agent tool writes for ADR-455 matches its contract (`contracts/events/objects.json`):
`view.profile` (saved and deleted views with every filter), `task.fields`, `label.profile` and `topic.fields`, checked
with the contracts harness; and a view the web client saves is read by the tool."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from agent_platform import customfields, labels, taskviews
from agent_runner.crypto.ids import uuid7
from tests.platform.contracts.harness import Contracts

ORG, WG, TOPIC, USER, F1, F2, F3, F4, O1, L1 = (uuid7() for _ in range(10))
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
    return found


def _account() -> Any:
    member = SimpleNamespace(kind="user")
    state = SimpleNamespace(workgroups={WG}, member=lambda user: member if user == USER else None)
    return SimpleNamespace(
        user_id=USER,
        me=lambda: {"orgs": [{"org_id": ORG}]},
        org_log=lambda _org: SimpleNamespace(state=state),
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
        "search": "keys",
    }
    columns = ",".join([*taskviews.COLUMNS, f"field:{F1}"])
    saved = taskviews.view_save(
        _account(),
        ORG,
        "Security",
        shared=True,
        filters=filters,
        columns=columns,
        sort=f"field:{F1}:asc",
        widths=["title=20", "number=2000"],
    )
    plain = taskviews.view_save(_account(), ORG, "Plain", filters={"assignee": "none", "topic": "none"})
    # grouped views (ADR-455 section 5a): `labels` for label, `field:<id>` for a single choice field of the topic
    labelled = taskviews.view_save(_account(), ORG, "By label", group_by="label", collapsed=["none", L1, "todo"])
    staged = taskviews.view_save(_account(), ORG, "By stage", filters={"topic": TOPIC}, group_by="field:stage")
    assert (labelled["group_by"], labelled["collapsed"]) == ("labels", ["none", L1, "todo"])
    assert staged["group_by"] == f"field:{F4}"
    assert "collapsed" not in staged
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
    }
    assert (saved["mode"], plain["mode"]) == ("table", "list")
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
        "deleted": False,
        "mine": True,
        "owner_id": USER,
    }
    monkeypatch.setattr(taskviews, "views", lambda _a, _o: {L1: view})
    taskviews.view_delete(_account(), ORG, "Mine")
    contracts.validate("events/view.profile.json", written[-1][1])
    assert written[-1][1]["deleted"] is True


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
        },
        "columns": ["title", "assignee", "github_repo", "activity", f"field:{F1}"],
        "sort": {"column": "activity", "direction": "desc"},
        "widths": {"title": 20},
        "group_by": f"field:{F4}",
        "collapsed": ["none", O1],
    }
    contracts.validate("events/view.profile.json", body)
    stored = taskviews.stored_view(body)
    assert stored is not None
    assert (stored["filters"], stored["columns"], stored["widths"]) == (body["filters"], body["columns"], {"title": 20})
    assert (stored["group_by"], stored["collapsed"]) == (f"field:{F4}", ["none", O1])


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
