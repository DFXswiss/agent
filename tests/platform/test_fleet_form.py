"""The stored fleet answer names the form of its fields (`fleet_store.FORM`, contracts/changes/VM-SLOTS.md): a hub
serves only an answer of its own form. This test holds the number to the contract, so a change of the fields is never
forgotten there."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from agent_hub.platform import fleet_store

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "api" / "platform-fleet.response.json"
TEXTS = frozenset({"description", "$comment", "title", "examples"})
FORMS = {1: "e3b80ed96fcde8c8068037c002d1c4bda2f19c429e2dab71326a9911db16cb5d"}
"""The form -> the digest of the contract's fields without its texts."""


def fields(schema: Any, *, names: bool = False) -> Any:
    """`schema` without its texts; `names`: its keys are the names of fields, which are never a text."""
    if isinstance(schema, dict):
        kept = {key: value for key, value in schema.items() if names or key not in TEXTS}
        return {key: fields(value, names=not names and key in ("properties", "$defs")) for key, value in kept.items()}
    if isinstance(schema, list):
        return [fields(item) for item in schema]
    return schema


def test_a_change_of_the_fleet_contract_decides_about_the_form_of_the_stored_answer() -> None:
    found = json.dumps(fields(json.loads(CONTRACT.read_text(encoding="utf-8"))), sort_keys=True).encode("utf-8")
    digest = hashlib.sha256(found).hexdigest()
    assert FORMS.get(fleet_store.FORM) == digest, (
        "the fields of the fleet answer changed: raise fleet_store.FORM when an answer stored before no longer fits the"
        f" contract, and enter {fleet_store.FORM} or the new number here with {digest}"
    )
