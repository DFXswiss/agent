"""CON-01 for the App form of the credential body `github` (ADR-681): every valid case fits the schema, every invalid
case is refused for its one reason (`app_form.py`; the cases are built, see there)."""

from __future__ import annotations

from typing import Any

import pytest

from tests.platform.contracts.app_form import INVALID, VALID
from tests.platform.contracts.harness import Contracts

SCHEMA = "credentials/github.json"


@pytest.mark.parametrize("name", sorted(VALID))
def test_a_valid_app_form_fits(contracts: Contracts, name: str) -> None:
    assert contracts.errors(SCHEMA, VALID[name]) == []


@pytest.mark.parametrize("name", sorted(INVALID))
def test_an_invalid_app_form_is_refused(contracts: Contracts, name: str) -> None:
    assert contracts.errors(SCHEMA, INVALID[name]), name


def test_each_invalid_case_differs_from_a_valid_body_in_one_place() -> None:
    """Each invalid case is the basic body with one change, so it is refused for that change alone."""
    basic = VALID["basic"]

    def changes(body: dict[str, Any]) -> int:
        top = {key for key in basic.keys() | body.keys() if key != "app" and basic.get(key) != body.get(key)}
        old, new = basic["app"], body["app"]
        inner = {key for key in old.keys() | new.keys() if old.get(key) != new.get(key)}
        return len(top) + len(inner)

    assert {name: changes(body) for name, body in INVALID.items()} == dict.fromkeys(INVALID, 1)
