"""ADR-706 I1 as the bridge reads it: a `telegram_bot` body of another form than the contract's is `invalid`, and the
token goes into the client only."""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.telegram import bot

from ..credentials.kit import ALICE
from .support import BOT_ID, CHAT, LINKED_AT, TOKEN, USER, Rig, bot_body, run

GOOD = {"user_id": USER, "chat_id": CHAT, "linked_at": LINKED_AT}


@pytest.mark.parametrize(
    "change",
    [
        {"token": "not a token"},
        {"token": 7},
        {"bot_id": 7},
        {"bot_id": True},
        {"bot_id": 0},
        {"accounts": "none"},
        {"accounts": [GOOD] * 11},
        {"accounts": ["x"]},
        {"accounts": [{**GOOD, "user_id": 0}]},
        {"accounts": [{**GOOD, "chat_id": True}]},
        {"accounts": [{**GOOD, "linked_at": 7}]},
        {"accounts": [{**GOOD, "linked_at": "yesterday"}]},
        {"accounts": [GOOD, {**GOOD, "chat_id": 9}]},
    ],
)
def test_a_body_of_another_form_is_invalid(change: dict[str, Any]) -> None:
    with pytest.raises(CredentialUnavailable) as raised:
        bot.checked({**bot_body(), **change})
    assert raised.value.reason == "invalid"
    assert TOKEN not in repr(raised.value)
    assert TOKEN not in str(raised.value.args)


def test_the_metadata_of_a_body() -> None:
    token, bot_id, accounts = bot.checked(bot_body())
    assert (token, bot_id) == (TOKEN, BOT_ID)
    found = bot.Bot(version=1, bot_id=bot_id, accounts=accounts)
    assert found.account(USER) == bot.Account(USER, CHAT, LINKED_AT)
    assert found.account(CHAT + 1) is None
    assert TOKEN not in repr(found)
    assert bot.username_of(bot_body()) == "fake_test_bot"
    assert bot.username_of({**bot_body(), "bot_username": None}) is None


def test_the_record_for_one_block(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        assert await bot.version(rig.context, ALICE) is None
        await rig.record(version=3)
        assert await bot.version(rig.context, ALICE) == 3
        async with bot.opened(rig.context, ALICE) as (found, client):
            assert (found.version, found.bot_id, found.username) == (3, BOT_ID, "fake_test_bot")
            assert client.bot_id == BOT_ID
            assert TOKEN not in repr(client)
        with pytest.raises(RuntimeError):  # closed after the block: the token is gone
            await client.get_me()

    run(store_dsn, monkeypatch, body)
