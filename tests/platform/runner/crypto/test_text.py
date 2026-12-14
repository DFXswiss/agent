"""Copied from tests/platform/hub/crypto/test_text.py.

The text rule of a message body (14-community.md section 3), shared by community and direct messages."""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.crypto import text
from agent_runner.crypto.errors import CryptoError


@pytest.mark.parametrize(
    "value",
    ["", " padded", "x" * 2001, "a" + chr(0x202E) + "b", "a\x00b", "a" + chr(0x200B) + "b", "a" + chr(0xFEFF) + "b", 5],
)
def test_text_refusals(value: Any) -> None:
    with pytest.raises(CryptoError) as caught:
        text.check_text(value)
    assert caught.value.code == "header_invalid"


def test_a_text_up_to_the_bound_with_line_feeds_and_tabs_passes() -> None:
    assert text.check_text("x" * text.MAX_TEXT_CHARS) == "x" * 2000
    assert text.check_text("eins\n\tzwei") == "eins\n\tzwei"
