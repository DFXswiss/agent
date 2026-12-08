"""The Telegram forms both sides share (ADR-706), each defined once: the hash of a link code (section 3: the agent tool
sends it in the device request `telegram.link`, `agent_platform.telegrambot`; the runner compares a `/start` code with
it, `agent_runner.telegram.linking`), the credential kind of the bot record (`BOT_KIND`), the kind of that request
(`LINK_KIND`: the tool, the runner's handler and its expiry), the token pattern and the largest bot ID
(`TOKEN_PATTERN`, `MAX_BOT_ID`: the runner's client and record check, the tool's body check), the prompt channel's
name (`CHANNEL`: the tool that writes it, the runner that reads it), the bot's states (`STATES`: the tool's status
check) and the limit of linked accounts (`MAX_ACCOUNTS`: the runner's record check and link, the tool's body check).
Copies a module cannot import are compared with them by
`tests/platform/runner/telegram/test_bot.py`: the hub's `State` (`agent_hub.telegram.store`; the hub imports no runner
code), the state CHECKs of the migrations `0076_telegram` (runner) and `0097_telegram_bot` (hub), the contracts and the
web client's copies. Only the standard library and `agent_runner.crypto.encoding`, so the tool imports it without the
runner's database modules."""

from __future__ import annotations

import hashlib

from agent_runner.crypto.encoding import b64u_encode

BOT_KIND = "telegram_bot"
"""The credential kind of the bot record (`contracts/credentials/telegram_bot.json`): the runner's bridge, the tool."""
CHANNEL = "telegram"
"""The `channel` of a prompt body that came over Telegram (`contracts/events/prompt.json`)."""
CHANNELS = frozenset({CHANNEL})
"""The values of a prompt body's optional `channel` (`events/objects.json#/$defs/body_prompt`): the tool that writes
one (`agent_platform.tasks`), the runner that reads it (`prompts.verify`)."""
LINK_KIND = "telegram.link"
"""The device request that links a Telegram account (`contracts/requests/telegram.link.request.json`): the runner's
handler and its expiry, the tool that sends it."""
MAX_BOT_ID = 2**53 - 1
"""The largest bot ID (`bot_id`): the contracts' `positive` and the hub's `BotId` (JSON's largest safe integer, 16
digits)."""
TOKEN_PATTERN = r"([0-9]{5,16}):[A-Za-z0-9_-]{30,64}"
"""A bot token (`contracts/credentials/telegram_bot.json`): the bot's numeric ID (group 1, at most the 16 digits of
`MAX_BOT_ID`; a 16-digit number above it is refused by the value check of each user, `MAX_BOT_ID`), a colon, the
secret part; unanchored (the users add `^...$` or use `fullmatch`)."""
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
