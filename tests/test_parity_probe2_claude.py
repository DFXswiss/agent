"""A small pure helper and its tests: the change of a platform test pull request that is closed without merging."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.no_pg


def collapse_spaces(text: str) -> str:
    """`text` with every run of whitespace as one space and none at either end."""
    return " ".join(text.split())


def test_collapse_spaces_joins_words_with_one_space() -> None:
    assert collapse_spaces("  one \t two\n\nthree ") == "one two three"


def test_collapse_spaces_of_blank_text_is_empty() -> None:
    assert collapse_spaces("") == ""
    assert collapse_spaces(" \t\n") == ""
