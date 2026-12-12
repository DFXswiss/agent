"""Copied from src/agent_hub/crypto/text.py.

The text rule of a message body (14-community.md section 3), shared by the community messages
(`agent_hub.community.crypto`) and the direct messages (`agent_hub.crypto.directmessage`, 04-crypto.md section 4.19).

It lives in this package because the runner keeps a copy of it (`agent_runner.crypto`, ADR-027 section 2) that the
agent tool's community formats and direct messages use without importing the hub (00-overview.md section 5).
"""

from __future__ import annotations

import unicodedata

from agent_runner.crypto.errors import fail

MAX_TEXT_CHARS = 2000
TEXT_FORBIDDEN = frozenset(
    [*range(0x202A, 0x202F), *range(0x2066, 0x206A), *range(0x200B, 0x2010), 0x2028, 0x2029, 0xFEFF]
)
"""Bidi controls, zero-width characters, line/paragraph separators and the BOM, refused in a text."""
TEXT_CONTROLS_ALLOWED = frozenset({0x0A, 0x09})


def check_text(value: object) -> str:
    """A message text: 1-2000 code points, trimmed, no control but line feed and tab, none of `TEXT_FORBIDDEN`
    (`header_invalid`)."""
    if not isinstance(value, str) or value != value.strip() or not 1 <= len(value) <= MAX_TEXT_CHARS:
        fail("header_invalid")
    for char in value:
        point = ord(char)
        if point in TEXT_FORBIDDEN or (unicodedata.category(char) == "Cc" and point not in TEXT_CONTROLS_ALLOWED):
            fail("header_invalid")
    return value
