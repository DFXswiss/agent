"""The hash of a Telegram link code (ADR-706 section 3), the one definition for both sides: the agent tool sends it in
the device request `telegram.link` (`agent_platform.telegrambot`), the runner compares a `/start` code with it
(`agent_runner.telegram.linking`). Only the standard library and `agent_runner.crypto.encoding`, so the tool imports it
without the runner's database modules."""

from __future__ import annotations

import hashlib

from agent_runner.crypto.encoding import b64u_encode

LABEL = b"telegram-link\x00"
"""The domain label in front of the code."""


def code_hash(code: str) -> str:
    """`b64u(SHA-256("telegram-link\\0" || code))`, the code UTF-8 encoded (a code is ASCII; any text a `/start` carries
    hashes without an error)."""
    return b64u_encode(hashlib.sha256(LABEL + code.encode()).digest())
