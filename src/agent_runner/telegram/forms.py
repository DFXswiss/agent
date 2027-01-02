"""The Telegram forms both sides share (ADR-706), each defined once: the hash of a link code (section 3: the agent tool
sends it in the device request `telegram.link`, `agent_platform.telegrambot`; the runner compares a `/start` code with
it, `agent_runner.telegram.linking`), the credential kind of the bot record (`BOT_KIND`), the kind of that request
(`LINK_KIND`: the tool, the runner's handler and its expiry), the token pattern and the largest bot ID
(`TOKEN_PATTERN`, `MAX_BOT_ID`: the runner's client and record check, the tool's body check), the prompt channel's
name (`CHANNEL`: the tool that writes it, the runner that reads it), the bot's states (`STATES`: the tool's status
check), the limit of linked accounts (`MAX_ACCOUNTS`: the runner's record check and link, the tool's body check) and
the window of the counters (`COUNTER_WINDOW_S`: the runner's bridge holds higher counters alone that long, the hub's
audit of every counter change relies on it). Copies a module cannot import are compared with them by
`tests/platform/runner/telegram/test_bot.py`: the hub's `State` (`agent_hub.telegram.store`; the hub imports no runner
code), the state CHECKs of the migrations `0077_telegram` (runner) and `0099_telegram_bot` (hub), the contracts (also
the window the status request's description names) and the web client's copies. Only the standard library and
`agent_runner.crypto.encoding`, so the tool imports it without the runner's database modules."""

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
MESSAGE_KIND = "telegram.message"
"""The device request that sends one text to the linked chats (`contracts/requests/telegram.message.request.json`,
ADR-5556): the runner's handler, the tool that sends it."""
MESSAGE_MAX_TEXT = 16000
"""The longest text of a `telegram.message` (its contract's `maxLength`)."""
INBOX_KIND = "telegram.inbox"
"""The kind in the header of an inbox envelope (`contracts/common.json` `telegram_inbox_envelope`, ADR-5556): the
runner that seals one, the tool that opens it."""
INBOX_ENTRY_KINDS = ("text", "voice", "file")
"""The kinds of an inbox entry (`contracts/requests/telegram.inbox.message.json`)."""
INBOX_MAX_TEXT = 32000
"""The longest text of an inbox entry (its contract's `maxLength`)."""
MAX_BOT_ID = 2**53 - 1
"""The largest value of a body's `bot_id` field (the contracts' `positive` and the hub's `BotId`, JSON's largest safe
integer): the bound of the field's own value check; a `bot_id` equal to its token's prefix is below it anyway
(`TOKEN_PATTERN`)."""
TOKEN_PATTERN = r"([0-9]{5,15}):[A-Za-z0-9_-]{30,64}"
"""A bot token (`contracts/credentials/telegram_bot.json`): the bot's numeric ID (group 1, at most 15 digits, so always
below `MAX_BOT_ID`: the pattern alone bounds it), a colon, the secret part; unanchored (the users add `^...$` or use
`fullmatch`)."""
COUNTER_WINDOW_S = 300
"""The window of the counters `refused` and `blocked` (ADR-706 section 6): the bridge sends higher counters alone at
most once per window to the hub and holds them in between (`agent_runner.telegram.bridge.outgoing`), so a stranger who
writes to the bot adds at most one `telegram.status` row per window to the hub's audit, which records every counter
change (`agent_hub.telegram.store.report`; the hub names this constant, `contracts/api/device-telegram-put.request.json`
its value). Its length is that of the hub's audit window of repeats (`agent_hub.http.readlog.READ_WINDOW_SECONDS`,
ADR-063 section 3), which has another job - the hub folds repeated audit rows of one key into one `audit.repeat` per
window - and which the runner cannot import; `test_bot.py` keeps the two equal."""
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
