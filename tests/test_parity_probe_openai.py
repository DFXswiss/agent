"""Self-contained unit tests for the platform parity probe."""

import pytest

pytestmark = pytest.mark.no_pg


def _normalize_label(label: str) -> str:
    return " ".join(label.split())


def test_normalize_label_collapses_whitespace() -> None:
    assert _normalize_label("  draft\t pull\nrequest  ") == "draft pull request"


def test_normalize_label_returns_empty_for_blank_input() -> None:
    assert _normalize_label(" \t\n") == ""
