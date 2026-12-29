"""The stored fleet answer names the form of its fields (`fleet_store.FORM`, contracts/changes/VM-SLOTS.md): a hub
serves only an answer of its own form. This test holds the number to the contract, so a change of the fields is never
forgotten there."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from agent_hub.platform import fleet_store

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "api" / "platform-fleet.response.json"
REFERENCE = "$ref"
TEXTS = frozenset({"description", "$comment", "title", "examples"})
FORMS = {
    1: "e57c2a1678aab01824513f225e06b6641b22fb0966a00dff962fb7c5eab2b393",
    2: "2e8ffd9c28d502a56b932b44f2d1b22c549844f189528efd84fa01a8804f5d68",
    3: "4ecebffa833dd091affa23f63c5a4135afab5e47d0cc5b80c748076dfdf5b9d1",
    4: "4ecebffa833dd091affa23f63c5a4135afab5e47d0cc5b80c748076dfdf5b9d1",
    5: "4ecebffa833dd091affa23f63c5a4135afab5e47d0cc5b80c748076dfdf5b9d1",
}
"""The form -> the digest of the contract's fields and of every definition they name, without the texts; two forms may
have the same fields and differ in the index stored beside them (`fleet_store.FORM`)."""


def fields(schema: Any, *, names: bool = False) -> Any:
    """`schema` without its texts; `names`: its keys are the names of fields, which are never a text."""
    if isinstance(schema, dict):
        kept = {key: value for key, value in schema.items() if names or key not in TEXTS}
        return {key: fields(value, names=not names and key in ("properties", "$defs")) for key, value in kept.items()}
    if isinstance(schema, list):
        return [fields(item) for item in schema]
    return schema


def references(schema: Any) -> Iterator[str]:
    """Every `$ref` below `schema`."""
    if isinstance(schema, dict):
        for key, value in schema.items():
            if key == REFERENCE and isinstance(value, str):
                yield value
            else:
                yield from references(value)
    elif isinstance(schema, list):
        for item in schema:
            yield from references(item)


def with_definitions(path: Path) -> dict[str, Any]:
    """The fields of the contract at `path` and, by file and name, of every definition of another contract they name,
    directly or through another definition."""
    found = {path.name: fields(json.loads(path.read_text(encoding="utf-8")))}
    open_ = [(path, reference) for reference in references(found[path.name])]
    while open_:
        source, reference = open_.pop()
        name, _, pointer = reference.partition("#")
        target = (source.parent / name).resolve() if name else source
        key = f"{target.name}#{pointer}"
        if target == path or key in found:
            continue
        definition: Any = json.loads(target.read_text(encoding="utf-8"))
        for part in pointer.strip("/").split("/") if pointer else ():
            definition = definition[part]
        found[key] = fields(definition)
        open_ += [(target, further) for further in references(found[key])]
    return found


def test_a_change_of_the_fleet_contract_decides_about_the_form_of_the_stored_answer() -> None:
    found = json.dumps(with_definitions(CONTRACT), sort_keys=True).encode("utf-8")
    digest = hashlib.sha256(found).hexdigest()
    assert FORMS.get(fleet_store.FORM) == digest, (
        "the fields of the fleet answer changed: raise fleet_store.FORM when an answer stored before no longer fits the"
        f" contract, and enter {fleet_store.FORM} or the new number here with {digest}"
    )


def test_the_digest_covers_the_definitions_of_the_other_contracts() -> None:
    found = with_definitions(CONTRACT)
    assert {"common.json#/$defs/capacity_served", "common.json#/$defs/device_feature_difference"} <= found.keys()
    assert "objects.json#/$defs/memory_use" in found
