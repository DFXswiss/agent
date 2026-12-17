"""U-RUN-notices telegram: a monitor's message of the kind `telegram` is sent as a fixed text to every linked chat of
the owner's bot and its outcome reported with its code (ADR-1495 section 3, `agent_runner.notices.telegram`); the
requests and answers of the hub's routes are checked against their contracts."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from agent_runner.credentials import cache
from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.modes import drivers
from agent_runner.notices import delivery, telegram
from agent_runner.telegram import bot, inbound, store
from agent_runner.telegram.bot import Account, Bot, Revoked
from tests.platform.runner.notices.test_delivery import KEY, PROMPT, SESSION, Hub, context

OWNER = "0193000c-0000-7000-8000-0000000000c1"
TEXT = "Monitor #1635 läuft seit 01:15 nicht mehr: die Sitzung hängt. Neustart läuft."
LINE = "a monitor message of the platform for the owner's Telegram chats."
NOTICE = {
    "id": KEY,
    "kind": "telegram",
    "session_id": SESSION,
    "prompt_id": PROMPT,
    "text": TEXT,
    "line": LINE,
    "covers": [KEY],
}
POLL = store.Poll(
    owner_id=OWNER,
    session_id=SESSION,
    session_created_at=datetime(2026, 12, 17, tzinfo=UTC),
    record_version=2,
    bot_id=42,
    update_offset=0,
    state="ok",
    refused=0,
    blocked=0,
    reported=("ok", 0, 0),
    retired=False,
    served=True,
    confirmed_version=2,
    record_id="rec",
)
BOT = Bot(version=2, bot_id=42, accounts=(Account(1, 501, "t"), Account(2, 502, "t")), record_id="rec")


class Client:
    def __init__(self, paused: float = 0.0) -> None:
        self.pause = paused

    def paused(self) -> float:
        return self.pause


class World:
    """The bridge's row, the cached record, the opened bot and Telegram's answer per chat."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.polls = [POLL]
        self.record = True
        self.bot: Bot | Exception = BOT
        self.client = Client()
        self.answers: dict[int, str | Exception] = {}
        self.sent: list[tuple[str, int, str]] = []
        self.states: list[tuple[str, str, Any]] = []

        @asynccontextmanager
        async def session(_pool: Any) -> AsyncIterator[None]:
            yield None

        async def polls(_conn: Any) -> list[store.Poll]:
            return list(self.polls)

        async def cached(_conn: Any, _owner: str, _kind: str) -> Any:
            return (2, {"header": {"id": "rec"}}) if self.record else None

        @asynccontextmanager
        async def opened(_context: Any, owner: str) -> AsyncIterator[tuple[Bot, Client]]:
            assert owner == OWNER
            if isinstance(self.bot, Exception):
                raise self.bot
            yield self.bot, self.client

        async def send_fixed(_context: Any, owner: str, _client: Any, chat_id: int, text: str) -> str:
            answer = self.answers.get(chat_id, inbound.SENT)
            if isinstance(answer, Exception):
                raise answer
            if answer == inbound.SENT:
                self.sent.append((owner, chat_id, text))
            return answer

        async def set_state(_conn: Any, owner: str, state: str, record: Any = None) -> None:
            self.states.append((owner, state, record))

        monkeypatch.setattr(telegram, "session", session)
        monkeypatch.setattr(store, "polls", polls)
        monkeypatch.setattr(store, "set_state", set_state)
        monkeypatch.setattr(cache, "cached", cached)
        monkeypatch.setattr(bot, "opened", opened)
        monkeypatch.setattr(inbound, "send_fixed", send_fixed)

    def send(self) -> tuple[str, str | None]:
        ctx = context()
        ctx.pool = None  # the store's functions are the world's
        return asyncio.run(telegram.send(ctx, SESSION, TEXT))


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    return World(monkeypatch)


def test_the_text_goes_to_every_linked_chat(world: World) -> None:
    assert world.send() == ("delivered", None)
    assert world.sent == [(OWNER, 501, TEXT), (OWNER, 502, TEXT)]


def test_a_device_that_does_not_serve_the_row_holds_it(world: World) -> None:
    world.polls = [replace(POLL, session_id=KEY)]  # the row names another session: not this notice's owner
    assert world.send() == ("held", None)
    for poll in (replace(POLL, served=False), replace(POLL, retired=True), replace(POLL, confirmed_version=1)):
        world.polls = [poll]
        assert world.send() == ("held", None)
    world.polls = [POLL]
    world.client.pause = 3.0  # the bot's pause after a 429
    assert world.send() == ("held", None)
    world.client.pause = 0.0
    world.bot = CredentialUnavailable("locked")
    assert world.send() == ("held", None)
    assert world.sent == []


def test_refusals_carry_their_code(world: World) -> None:
    world.record = False
    assert world.send() == ("refused", "no_bot")
    world.record = True
    world.polls = [replace(POLL, state="mismatch")]
    assert world.send() == ("refused", "no_bot")
    world.polls = [replace(POLL, state="token_revoked")]
    assert world.send() == ("refused", "token_revoked")
    world.polls = [POLL]
    world.bot = replace(BOT, accounts=())
    assert world.send() == ("refused", "no_linked_chat")
    world.bot = CredentialUnavailable("missing")
    assert world.send() == ("refused", "no_bot")
    world.bot = BOT
    world.answers = {501: inbound.DROPPED, 502: inbound.DROPPED}
    assert world.send() == ("refused", "send_failed")
    assert world.sent == []


def test_a_pause_or_a_revoked_token_during_the_send(world: World) -> None:
    world.answers = {501: inbound.LATER}
    assert world.send() == ("held", None)  # nothing was delivered: tried again after the pause
    world.answers = {502: inbound.LATER}
    assert world.send() == ("delivered", None)  # one chat took it
    world.answers = {501: Revoked()}
    assert world.send() == ("refused", "token_revoked")
    assert world.states == [(OWNER, "token_revoked", (2, "rec"))]
    world.answers = {502: Revoked()}
    assert world.send() == ("delivered", None)


def test_delivery_reports_the_kind_telegram_with_its_code(monkeypatch: pytest.MonkeyPatch) -> None:
    """The daemon's round: a notice of the kind `telegram` is read (an old runner without the kind leaves it out),
    sent through `telegram.send` - never handed to a session - and reported once with the refusal's code."""
    assert delivery.notice_of(NOTICE) == delivery.Notice(KEY, "telegram", SESSION, PROMPT, TEXT, LINE, (KEY,))
    hub = Hub()
    monkeypatch.setattr(delivery, "runtime", lambda _context: type("Sync", (), {"client": hub})())
    outcomes = [("refused", "no_linked_chat"), ("delivered", None)]
    sent: list[tuple[str, str]] = []

    async def send(_context: Any, session_id: str, text: str) -> tuple[str, str | None]:
        sent.append((session_id, text))
        return outcomes.pop(0)

    async def deliver(*_args: Any, **_kwargs: Any) -> bool:
        raise AssertionError("a Telegram message is no prompt")

    monkeypatch.setattr(telegram, "send", send)
    monkeypatch.setattr(drivers, "deliver", deliver)
    ctx = context()
    hub.listed += [{"notices": [NOTICE]}, {"notices": [NOTICE]}]
    hub.posted += [{"state": "refused"}, {"state": "delivered"}]
    assert asyncio.run(delivery.run_once(ctx)) == 1
    delivery.memory(ctx).reported.clear()
    assert asyncio.run(delivery.run_once(ctx)) == 1
    posts = [call[2] for call in hub.calls if call[0] == "POST"]
    base = {"kind": "telegram", "session_id": SESSION, "covers": [KEY]}
    assert posts == [{**base, "outcome": "refused", "code": "no_linked_chat"}, {**base, "outcome": "delivered"}]
    assert sent == [(SESSION, TEXT)] * 2
    assert ctx.log.lines == [
        f"runner.notices telegram id={KEY} outcome=refused code=no_linked_chat",
        f"runner.notices telegram id={KEY} outcome=delivered",
    ]
