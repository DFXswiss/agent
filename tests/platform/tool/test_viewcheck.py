"""The contract of a saved view's body in the agent tool (`agent_platform.viewcheck`): every filter's form and bound,
the body a view is written with, and the same checks as the JSON schema of `contracts/events/objects.json`."""

from __future__ import annotations

from typing import Any

import pytest

from agent_platform import taskviews, viewcheck
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import uuid7
from tests.platform.contracts.harness import Contracts

A, B, F1, O1 = (uuid7() for _ in range(4))
FILTERS: dict[str, Any] = {
    "orgs": [A],
    "workgroups": [B],
    "state": "idle",
    "overview": "no_agent",
    "status": "todo",
    "urgency": "high",
    "assignee": "none",
    "topic": A,
    "github_org": "example-org",
    "github_repo": "example-org/app",
    "labels": [A],
    "fields": {
        F1: {"min": 1, "max": 3},
        A: {"from": "2026-01-01", "to": "2026-12-31"},
        B: {"options": [O1]},
        O1: {"bool": "empty", "text": "x"},
    },
    "mine": True,
    "search": "keys",
    "title": "rotate",
    "not_unique": True,
    "number": {"min": 1},
    "created": {"from": "2026-01-01"},
    "activity": {"to": "2026-12-31"},
}
BODY: dict[str, Any] = {
    "name": "Security",
    "shared": True,
    "mode": "table",
    "filters": FILTERS,
    "columns": ["number", f"field:{F1}"],
    "sort": {"column": "number", "direction": "asc"},
    "widths": {"number": 20},
    "titles": {"number": "Nr."},
    "deleted": False,
    "group_by": f"field:{F1}",
    "collapsed": ["todo", "none", O1],
}


@pytest.fixture(scope="module")
def contracts() -> Contracts:
    return Contracts.load()


BAD_FILTERS: list[tuple[str, object]] = [
    ("orgs", [A] * 101),
    ("orgs", ["x"]),
    ("workgroups", A),
    ("labels", [A] * 21),
    ("state", "open"),
    ("overview", "no-agent"),
    ("status", "done"),
    ("urgency", "huge"),
    ("assignee", "me"),
    ("topic", "x"),
    ("github_org", "-bad"),
    ("github_repo", "no-slash"),
    ("fields", {uuid7(): {"min": 1} for _ in range(viewcheck.FIELDS_MAX + 1)}),
    ("fields", {"x": {"min": 1}}),
    ("fields", {F1: {}}),
    ("fields", {F1: {"min": 1.5}}),
    ("fields", {F1: {"max": 2**53}}),
    ("fields", {F1: {"options": []}}),
    ("fields", {F1: {"options": [O1] * 51}}),
    ("fields", {F1: {"bool": "maybe"}}),
    ("fields", {F1: {"text": "a\nb"}}),
    ("fields", {F1: {"text": "x" * 201}}),
    ("fields", {F1: {"other": 1}}),
    ("fields", []),
    ("mine", "yes"),
    ("search", ""),
    ("title", "x" * 201),
    ("not_unique", False),
    ("number", {"min": 0}),
    ("number", {"min": True}),
    ("number", {}),
    ("number", {"from": 1}),
    ("created", {"from": "2026-13-01"}),
    ("activity", {"to": 3}),
]


def test_the_filters_of_the_contract(contracts: Contracts) -> None:
    assert viewcheck.filters_fit(FILTERS, strict=True)
    contracts.validate("events/view.profile.json", BODY)
    for key, value in BAD_FILTERS:
        filters = {**FILTERS, key: value}
        assert viewcheck.filter_problem(filters, strict=True) == f"filters.{key}", (key, value)
        assert not viewcheck.filters_fit(filters), (key, value)
        with pytest.raises(Exception):  # noqa: B017, PT011 - the schema's own refusal
            contracts.validate("events/view.profile.json", {**BODY, "filters": filters})
    # a day that does not exist: a rule of the clients beyond the schema's pattern
    assert viewcheck.filter_problem({"fields": {F1: {"from": "2026-02-30"}}}, strict=True) == "filters.fields"
    # a key of a newer client: refused when this tool writes, left to the caller when it reads
    assert viewcheck.filter_problem({"later": 1}, strict=True) == "filters.later"
    assert viewcheck.filters_fit({"later": 1})
    assert viewcheck.filter_problem([], strict=False) == "filters"


BAD_BODIES: list[tuple[str, object]] = [
    ("name", ""),
    ("shared", "yes"),
    ("mode", "kanban"),
    ("columns", ["title", "title"]),
    ("columns", ["nope"]),
    ("columns", ["title"] * 101),
    ("sort", {"column": "title"}),
    ("sort", {"column": "nope", "direction": "asc"}),
    ("sort", {"column": "title", "direction": "up"}),
    ("widths", {"title": 19}),
    ("widths", {"title": True}),
    ("widths", {"nope": 100}),
    ("titles", {"title": ""}),
    ("deleted", 1),
    ("group_by", "workgroup"),
    ("collapsed", ["open"]),
    ("collapsed", ["none"] * 201),
    ("later", 1),
]


def test_the_body_a_view_is_written_with(contracts: Contracts) -> None:
    assert viewcheck.body_problem(BODY) is None
    assert viewcheck.body_problem({**BODY, "mode": "board"}) is None
    assert viewcheck.body_problem({**BODY, "mode": "kanban"}) == "mode"
    for key, value in BAD_BODIES:
        assert viewcheck.body_problem({**BODY, key: value}) == key, key
        if value == ["title", "title"]:
            continue  # unique columns are a rule of the clients (the schema's description), not of the schema
        with pytest.raises(Exception):  # noqa: B017, PT011 - the schema's own refusal
            contracts.validate("events/view.profile.json", {**BODY, key: value})
    for key in ("name", "shared", "mode", "filters", "columns", "sort"):
        assert viewcheck.body_problem({name: value for name, value in BODY.items() if name != key}) == key
    assert viewcheck.body_problem({**BODY, "filters": {"labels": [A] * 21}}) == "filters.labels"


def test_a_view_the_contract_refuses_is_never_posted(monkeypatch: pytest.MonkeyPatch) -> None:
    posted: list[object] = []
    monkeypatch.setattr(taskviews, "posted", lambda _account, event: posted.append(event))
    monkeypatch.setattr(taskviews, "seal", lambda *args, **_kwargs: args[4])
    with pytest.raises(PlatformError) as error:
        taskviews._write(None, A, B, {**BODY, "filters": {"labels": [A] * 21}})  # type: ignore[arg-type]
    assert error.value.fields == {"reason": "view_invalid", "key": "filters.labels"}
    assert posted == []
    assert taskviews._write(None, A, B, dict(BODY))["view_id"] == B  # type: ignore[arg-type]
    assert posted == [BODY]
    # a stored view whose filters do not fit is not used (its owner's newest is then locked)
    assert taskviews.stored_view({**BODY, "filters": {"labels": "x"}}) is None
    assert taskviews.stored_view({**BODY, "filters": {"later": 1}}) is not None
    # a width of digits that are not ASCII
    with pytest.raises(PlatformError) as error:
        taskviews.parse_widths(["title=" + chr(0x0663) * 3])
    assert error.value.fields["reason"] == "width_invalid"
