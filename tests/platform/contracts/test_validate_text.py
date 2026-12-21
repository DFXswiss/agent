"""`Contracts.validate_text` (ADR-1191): the check of a JSON text against its schema, once per distinct text - as
strict as `validate`, which it calls for every text it has not found valid yet."""

from __future__ import annotations

from typing import Any

import pytest
from jsonschema import ValidationError

from tests.platform.contracts import harness
from tests.platform.contracts.harness import Contracts

REL = "api/error.response.json"
VALID = b'{"error": "request_invalid", "detail": {"pointers": ["/a"]}}'


def _counted(contracts: Contracts, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Every full check `validate_text` makes (`validate_decoded`, the check of the decoded text)."""
    checked: list[Any] = []
    original = contracts.validate_decoded

    def counted(rel: str, instance: Any) -> None:
        checked.append(instance)
        original(rel, instance)

    monkeypatch.setattr(contracts, "validate_decoded", counted)
    return checked


def test_a_text_is_checked_once_and_a_failure_every_time(monkeypatch: pytest.MonkeyPatch) -> None:
    contracts = Contracts.load()
    checked = _counted(contracts, monkeypatch)
    contracts.validate_text(REL, VALID)
    contracts.validate_text(REL, VALID)
    assert len(checked) == 1
    invalid = b'{"error": "request_invalid", "detail": {"pointers": []}}'
    for _ in range(2):
        with pytest.raises(ValidationError):
            contracts.validate_text(REL, invalid)
    assert len(checked) == 3  # a failure is never kept
    assert contracts.passed == {(REL, VALID)}


def test_the_kept_texts_start_again_at_their_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(harness, "PASSED_MAX", 2)
    contracts = Contracts.load()
    texts = [VALID.replace(b'"/a"', f'"/{n}"'.encode()) for n in range(3)]
    for text in texts:
        contracts.validate_text(REL, text)
    assert contracts.passed == {(REL, texts[2])}
