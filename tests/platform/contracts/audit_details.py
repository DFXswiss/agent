"""The audit detail schemas of `contracts/audit/` in the resolved form of `agent_hub.audit.detail_schemas`.

The hub enforces the detail schema of every action when it appends a row (`agent_hub.audit.details`), but the
contracts directory is not installed with the package, so the schemas are kept as code. `resolved()` builds that
form from the contracts: `$ref`s are inlined, `anyOf` becomes the list of alternatives of a property, a top-level
`anyOf` the list of shapes the detail must fit one of (only in the schemas that have one), annotations are dropped.
It refuses anything the hub's small checker does not implement, so a new keyword in an audit schema
fails the contract test instead of being ignored. `test_audit_details.py` compares the module with `resolved()`.

Regenerate the module after a contract change:

    .venv/bin/python -m tests.platform.contracts.audit_details && .venv/bin/ruff format src/agent_hub/audit
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from tests.platform.contracts.harness import CONTRACTS, REPO_ROOT

MODULE = REPO_ROOT / "src" / "agent_hub" / "audit" / "detail_schemas.py"
LEAF_KEYWORDS = frozenset({"type", "enum", "pattern", "minLength", "maxLength", "minimum", "maximum", "not"})
LEAF_TYPES = frozenset({"string", "integer", "boolean", "null"})
ANNOTATIONS = frozenset({"$schema", "$id", "title", "description", "$comment"})


def _load(path: Path) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return document


def _deref(schema: dict[str, Any]) -> dict[str, Any]:
    """`schema` with a `$ref` into `common.json#/$defs` replaced by its target (siblings are not used)."""
    if "$ref" not in schema:
        return schema
    reference = schema["$ref"]
    prefix = "../common.json#/$defs/"
    if not reference.startswith(prefix) or set(schema) - ANNOTATIONS != {"$ref"}:
        raise ValueError(f"unsupported reference {reference}")
    return _deref(_load(CONTRACTS / "common.json")["$defs"][reference.removeprefix(prefix)])


def _leaf(schema: dict[str, Any], where: str) -> dict[str, Any]:
    """One alternative of a property. A string may exclude the strings of one pattern (`not` with exactly `type`
    `string` and `pattern`); any other `not` is refused, as the hub's checker reads no other."""
    leaf = {key: value for key, value in _deref(schema).items() if key not in ANNOTATIONS}
    if not set(leaf) <= LEAF_KEYWORDS or leaf.get("type") not in LEAF_TYPES:
        raise ValueError(f"unsupported keyword or type at {where}")
    if "$" in leaf.get("pattern", "").replace("\\$", "")[:-1]:
        raise ValueError(f"a pattern may end with $ only (ECMA-262 anchoring) at {where}")
    if "not" in leaf:
        leaf["not"] = _leaf(leaf["not"], f"{where}/not")
        if leaf["type"] != "string" or leaf["not"]["type"] != "string" or set(leaf["not"]) != {"type", "pattern"}:
            raise ValueError(f"not excludes the strings of one pattern only at {where}")
    return leaf


def _alternatives(schema: dict[str, Any], where: str) -> list[dict[str, Any]]:
    schema = _deref(schema)
    if "anyOf" in schema:
        if set(schema) - ANNOTATIONS != {"anyOf"}:
            raise ValueError(f"anyOf with siblings at {where}")
        return [_leaf(option, f"{where}/anyOf/{index}") for index, option in enumerate(schema["anyOf"])]
    return [_leaf(schema, where)]


def resolved() -> dict[str, dict[str, Any]]:
    """`{action: {"properties": {name: [leaf, ...]}, "required": [name, ...]}}` of every `contracts/audit/*.json`,
    with `"anyOf": [{"required": [...], "closed": [...]}, ...]` where the detail has a top-level `anyOf` (`_shape`)."""
    schemas: dict[str, dict[str, Any]] = {}
    for path in sorted((CONTRACTS / "audit").glob("*.json")):
        schema = _deref({key: value for key, value in _load(path).items() if key not in ANNOTATIONS})
        if schema.get("type") != "object" or schema.get("additionalProperties") is not False:
            raise ValueError(f"{path.name}: the detail must be a closed object")
        if not set(schema) <= {"type", "properties", "required", "additionalProperties", "anyOf"} | ANNOTATIONS:
            raise ValueError(f"{path.name}: unsupported keyword")
        properties = schema.get("properties", {})
        schemas[path.stem] = {
            "properties": {
                name: _alternatives(sub, f"{path.name}#/properties/{name}") for name, sub in properties.items()
            },
            "required": list(schema.get("required", [])),
        }
        if "anyOf" in schema:
            where = f"{path.name}#/anyOf"
            schemas[path.stem]["anyOf"] = [_shape(shape, set(properties), where) for shape in schema["anyOf"]]
    return schemas


SHAPE_KEYWORDS = frozenset({"type", "properties", "required", "additionalProperties"})


def _shape(shape: dict[str, Any], names: set[str], where: str) -> dict[str, list[str]]:
    """One alternative of a detail's top-level `anyOf`: an object that names properties of the detail only, each with
    the empty schema (their values are the detail's own), and may require some (`required`) and close the object to
    the ones it lists (`additionalProperties: false`, resolved as `closed`)."""
    listed = shape.get("properties", {})
    if (
        not set(shape) - ANNOTATIONS <= SHAPE_KEYWORDS
        or shape.get("type", "object") != "object"
        or shape.get("additionalProperties", False) is not False
        or any(value != {} for value in listed.values())
        or not set(listed) | set(shape.get("required", [])) <= names
    ):
        raise ValueError(f"{where}: an alternative names properties of the detail only, with empty schemas")
    found: dict[str, list[str]] = {"required": list(shape.get("required", []))}
    if "additionalProperties" in shape:
        found["closed"] = list(listed)
    return found


HEADER = '''"""The detail schemas of `contracts/audit/<action>.json`, resolved (generated, do not edit).

Generated by `tests/platform/contracts/audit_details.py` (see there); `test_audit_details.py` fails when this module
and the contracts differ. Each action maps to the alternatives of every property (`$ref` inlined, `anyOf` expanded)
and the required property names; every detail is a closed object (`additionalProperties: false`).
"""

from __future__ import annotations

from typing import Any

DETAIL_SCHEMAS: dict[str, dict[str, Any]] = '''


def valid_detail(action: str) -> dict[str, Any]:
    """The detail of the contract fixture `fixtures/audit/<action>/valid/basic.json` (a detail that fits)."""
    return _load(CONTRACTS / "fixtures" / "audit" / action / "valid" / "basic.json")


STRING_PART = 80
"""The longest part of a string literal in the module: a longer string (a pattern of a nullable property, inlined
several levels deep) is written as parts the parser joins again, so every line stays within the line length."""


def _source(value: Any) -> str:
    """`repr` of a resolved schema, with every string longer than `STRING_PART` as implicitly joined parts."""
    if isinstance(value, dict):
        return "{" + ", ".join(f"{_source(key)}: {_source(item)}" for key, item in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(_source(item) for item in value) + "]"
    if isinstance(value, str) and len(value) > STRING_PART:
        parts = [value[start : start + STRING_PART] for start in range(0, len(value), STRING_PART)]
        return "(" + " ".join(repr(part) for part in parts) + ")"
    return repr(value)


def render() -> str:
    """The source text of the module (before `ruff format`)."""
    return HEADER + _source(resolved()) + "\n"


if __name__ == "__main__":
    MODULE.write_text(render(), encoding="utf-8")
