"""The Telegram forms both sides share (ADR-706), each defined once: the hash of a link code (section 3: the agent
tool sends it in the device request `telegram.link`, `agent_platform.telegrambot`; the runner compares a `/start` code
with it, `agent_runner.telegram.linking`), the token pattern (`TOKEN_PATTERN`: the runner's client, the tool's body
check), the prompt channel's name (`CHANNEL`: the tool that writes it, the runner that reads it), the bridge's states
(`STATES`: the runner's store, the tool's status check) and the limit of linked accounts (`MAX_ACCOUNTS`: the runner's
record check and link, the tool's body check). The hub keeps its own list (`agent_hub.telegram.store.State`: the hub
imports no runner code); `tests/platform/runner/telegram/test_bot.py` compares them. Only the standard
library and `agent_runner.crypto.encoding`, so the tool imports it without the runner's database modules."""

from __future__ import annotations

import hashlib

from agent_runner.crypto.encoding import b64u_encode

CHANNEL = "telegram"
"""The `channel` of a prompt body that came over Telegram (`contracts/events/prompt.json`)."""
TOKEN_PATTERN = r"([0-9]{5,20}):[A-Za-z0-9_-]{30,64}"
"""A bot token (`contracts/credentials/telegram_bot.json`): the bot's numeric ID (group 1), a colon, the secret part;
unanchored (the users add `^...$` or use `fullmatch`)."""
STATES = ("unchecked", "ok", "token_revoked", "conflict", "unreachable", "mismatch")
"""The states of a bot (`contracts/api/me-telegram-get.response.json`); every one but `unchecked` is reported by the
device (`PUT /v1/device/telegram/{owner}`)."""
MAX_ACCOUNTS = 10
"""At most this many linked accounts in a `telegram_bot` record (`contracts/credentials/telegram_bot.json`)."""
LABEL = b"telegram-link\x00"
"""The domain label in front of the code."""


def code_hash(code: str) -> str:
    """`b64u(SHA-256("telegram-link\\0" || code))`, the code UTF-8 encoded (a code is ASCII; any text a `/start` carries
    hashes without an error)."""
    return b64u_encode(hashlib.sha256(LABEL + code.encode()).digest())
