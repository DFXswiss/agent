"""The Telegram forms both sides share (ADR-706), each defined once: the hash of a link code (section 3: the agent
tool sends it in the device request `telegram.link`, `agent_platform.telegrambot`; the runner compares a `/start` code
with it, `agent_runner.telegram.linking`), the token pattern (`TOKEN_PATTERN`: the runner's client, the tool's body
check) and the prompt channel's name (`CHANNEL`: the tool that writes it, the runner that reads it). Only the standard
library and `agent_runner.crypto.encoding`, so the tool imports it without the runner's database modules."""

from __future__ import annotations

import hashlib

from agent_runner.crypto.encoding import b64u_encode

CHANNEL = "telegram"
"""The `channel` of a prompt body that came over Telegram (`contracts/events/prompt.json`)."""
TOKEN_PATTERN = r"([0-9]{5,20}):[A-Za-z0-9_-]{30,64}"
"""A bot token (`contracts/credentials/telegram_bot.json`): the bot's numeric ID (group 1), a colon, the secret part;
unanchored (the users add `^...$` or use `fullmatch`)."""
LABEL = b"telegram-link\x00"
"""The domain label in front of the code."""


def code_hash(code: str) -> str:
    """`b64u(SHA-256("telegram-link\\0" || code))`, the code UTF-8 encoded (a code is ASCII; any text a `/start` carries
    hashes without an error)."""
    return b64u_encode(hashlib.sha256(LABEL + code.encode()).digest())
