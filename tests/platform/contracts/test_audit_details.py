"""The hub enforces exactly the audit detail schemas of `contracts/audit/` (02-data-model.md section 2.9; KOR-07).

`agent_hub.audit.detail_schemas` must equal the resolved contracts, and `agent_hub.audit.details.detail_violation`
must accept exactly the details the JSON Schema validator of the contract harness accepts: the valid and invalid
fixtures of every action and, per property, boundary values of each of its alternatives.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from agent_hub.audit import details
from agent_hub.audit.actions import AUDIT_ACTIONS
from agent_hub.audit.detail_schemas import DETAIL_SCHEMAS
from agent_hub.audit.details import detail_violation
from agent_hub.outbox.bodies import AUDIT_DETAILS
from tests.platform.contracts import audit_details
from tests.platform.contracts.audit_details import render, resolved, valid_detail
from tests.platform.contracts.harness import CONTRACTS, Contracts, load_json


def test_the_hub_module_equals_the_contracts() -> None:
    assert resolved() == DETAIL_SCHEMAS
    assert set(DETAIL_SCHEMAS) == AUDIT_ACTIONS
    assert render().startswith('"""The detail schemas of `contracts/audit/<action>.json`')


def _samples(rule: dict[str, Any], fitting: object) -> Iterator[object]:
    """Values at and beyond the bounds of one leaf alternative, and values of the other types."""
    yield from rule.get("enum", ())
    if rule["type"] == "string":
        low, high = rule.get("minLength", 0), rule.get("maxLength", 300)
        yield from ("a" * low, "a" * max(low - 1, 0), "a" * high, "a" * (high + 1), "A b", "a\n", "a:b", "x")
        if isinstance(fitting, str):
            yield from (fitting, fitting + "\n", fitting[:-1], fitting.upper())
    if rule["type"] == "integer":
        low, high = rule.get("minimum", -5), rule.get("maximum", 2**53)
        yield from (low, low - 1, high, high + 1, 0)
    yield from (None, True, False, 1.0, [], {}, "", 7)


def _candidates(action: str) -> Iterator[dict[str, Any]]:
    folder = CONTRACTS / "fixtures" / "audit" / action
    for path in sorted(folder.rglob("*.json")):
        detail = load_json(path)
        if isinstance(detail, dict):  # a non-object detail is refused by the generic form (`validate_row`)
            yield detail
    base = valid_detail(action)
    for name, alternatives in DETAIL_SCHEMAS[action]["properties"].items():
        for rule in alternatives:
            for value in _samples(rule, base.get(name)):
                yield {**base, name: value}
        yield {key: value for key, value in base.items() if key != name}
    yield {**base, "unlisted": 1}


@pytest.mark.parametrize("action", sorted(AUDIT_ACTIONS))
def test_the_checker_agrees_with_the_contract_schema(contracts: Contracts, action: str) -> None:
    for detail in _candidates(action):
        expected = contracts.errors(f"audit/{action}.json", detail) == []
        assert (detail_violation(action, detail) is None) is expected, (action, detail)


@pytest.mark.parametrize("action", sorted(AUDIT_DETAILS))
def test_the_outbox_models_agree_with_the_checker(action: str) -> None:
    """A runner's audit item is checked by the outbox models first; they must accept what `append_audit` accepts."""
    for detail in _candidates(action):
        try:
            AUDIT_DETAILS[action].model_validate(detail)
        except ValidationError:
            assert detail_violation(action, detail) is not None, (action, detail)
        else:
            assert detail_violation(action, detail) is None, (action, detail)


def test_the_violation_names_the_first_offending_property() -> None:
    assert detail_violation("invite.use", {}) == "invite_id"
    assert detail_violation("invite.use", {"invite_id": "A" * 21 + "B", "kind": "user"}) == "invite_id"
    assert detail_violation("invite.use", {"kind": "robot", "invite_id": "A" * 21 + "A"}) == "kind"
    assert detail_violation("invite.use", {"invite_id": "A" * 21 + "A", "kind": "user", "x": 1}) == "x"
    assert detail_violation("invite.use", {"invite_id": "A" * 21 + "A", "kind": "device"}) is None


def test_a_detail_fits_one_alternative_of_a_top_level_any_of() -> None:
    """A top-level `anyOf` (resolved as shapes with `required` and, when the alternative closes the object, `closed`):
    the detail fits one of them, else the violation is the first property the first alternative misses, or the first
    one it does not allow. `telegram.status` has four closed alternatives: the three `previous_*` and the two
    `reported_*` fields, the three `previous_*` alone, the two `reported_*` alone, or none of them; a schema without a
    top-level `anyOf` has no shapes."""
    assert "anyOf" not in DETAIL_SCHEMAS["invite.use"]
    base = {"state": "ok", "refused": 3, "blocked": 0, "claimed": True}
    previous = {"previous_device_id": "01930b6e-5f2a-7c3d-8e4f-0123456789ef", "previous_refused": 2}
    assert detail_violation("telegram.status", base) is None  # the fourth alternative: none of the five fields
    # the second alternative: the three `previous_*` fields
    assert detail_violation("telegram.status", {**base, **previous, "previous_blocked": 0}) is None
    # no alternative fits: the first property the first alternative (all five fields) misses
    assert detail_violation("telegram.status", {**base, **previous}) == "previous_blocked"
    assert detail_violation("telegram.status", {**base, "previous_blocked": 0}) == "previous_device_id"
    # the values are checked first: a fitting set of names with a wrong value names the value
    assert detail_violation("telegram.status", {**base, **previous, "previous_blocked": -1}) == "previous_blocked"
    # a closed first alternative names the property it does not allow
    listed = {"a": [{"type": "integer"}], "b": [{"type": "integer"}]}
    closed_first = {"properties": listed, "required": [], "anyOf": [{"required": [], "closed": ["a"]}]}
    with patch.dict(DETAIL_SCHEMAS, {"x.closed": closed_first}):
        assert detail_violation("x.closed", {"a": 1, "b": 2}) == "b"
        assert detail_violation("x.closed", {"a": 1}) is None
    # an open alternative (no `closed`: the contract's alternative does not close the object) only requires
    open_first = {"properties": listed, "required": [], "anyOf": [{"required": ["a"]}]}
    with patch.dict(DETAIL_SCHEMAS, {"x.open": open_first}):
        assert detail_violation("x.open", {"a": 1, "b": 2}) is None
        assert detail_violation("x.open", {"b": 2}) == "a"


def test_an_alternative_of_a_top_level_any_of_names_properties_of_the_detail_only() -> None:
    """The resolver takes an alternative that lists properties of the detail with the empty schema, requires some and
    may close the object; anything else is refused."""
    names = {"a", "b"}
    assert audit_details._shape({"type": "object", "required": ["a"]}, names, "x") == {"required": ["a"]}
    closed = {"properties": {"a": {}}, "additionalProperties": False, "description": "only a"}
    assert audit_details._shape(closed, names, "x") == {"required": [], "closed": ["a"]}
    wrongs: list[dict[str, Any]] = [
        {"required": ["c"]},
        {"properties": {"c": {}}},
        {"properties": {"a": {"type": "string"}}},
        {"type": "array"},
        {"additionalProperties": True},
        {"minProperties": 1},
    ]
    for wrong in wrongs:
        with pytest.raises(ValueError, match="an alternative names properties of the detail only"):
            audit_details._shape(wrong, names, "x")


def test_a_string_excludes_the_form_of_a_uuid() -> None:
    """`not` of a string (ADR-2813): the name fits its pattern and is no UUID; a UUID with one character more is a
    name."""
    uuid = "01234567-89ab-cdef-0123-456789abcdef"
    assert detail_violation("org.unique_name", {"before": None, "after": uuid}) == "after"
    assert detail_violation("org.unique_name", {"before": uuid, "after": None}) == "before"
    for name in (uuid + "0", uuid.replace("-", ""), "g" + uuid[1:]):
        assert detail_violation("org.unique_name", {"before": None, "after": name}) is None, name


def test_the_resolver_takes_only_the_exclusion_of_one_string_pattern() -> None:
    excluded = {"type": "string", "pattern": "^a$"}
    leaf = {"type": "string", "not": {**excluded, "description": "never a"}}
    assert audit_details._leaf(leaf, "x") == {"type": "string", "not": excluded}
    wrongs: list[dict[str, Any]] = [
        {"type": "integer", "not": excluded},
        {"type": "string", "not": {"type": "integer"}},
        {"type": "string", "not": {"type": "string"}},
        {"type": "string", "not": {**excluded, "maxLength": 1}},
        {"type": "string", "not": {**excluded, "not": excluded}},
    ]
    for wrong in wrongs:
        with pytest.raises(ValueError, match="not excludes the strings of one pattern only"):
            audit_details._leaf(wrong, "x")
    with pytest.raises(ValueError, match="unsupported keyword or type at x/not"):
        audit_details._leaf({"type": "string", "not": {"const": "a"}}, "x")


def test_every_contract_fixture_folder_has_a_valid_basic_detail() -> None:
    for action in AUDIT_ACTIONS:
        assert Path(CONTRACTS / "fixtures" / "audit" / action / "valid" / "basic.json").is_file(), action


def test_patterns_anchor_like_ecma_262() -> None:
    """A final `$` matches only at the very end; a pattern without one is a plain search."""
    assert details._pattern("^a$").search("a\n") is None
    assert details._pattern("^a$").search("a") is not None
    assert details._pattern("^a").search("ab") is not None
    assert details._pattern("^a\\$").search("a$") is not None
