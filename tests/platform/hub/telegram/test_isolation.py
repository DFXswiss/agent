"""ADR-706 sections 2 and 6 and its section Security, at the hub: a second user and a foreign device can neither read
nor write another user's `telegram_bot` record, its `telegram_bot_use` row, its `telegram.link` request or its
status; two users never use one bot; the hub stores and returns no token - canaries: a record whose sealed body holds
the fake token and the bot's name, written, linked, reported and refused, and no audit row, answer, error body, log
line or table row holds either of them in plaintext."""

from __future__ import annotations

import logging
from typing import Any, cast

import httpx
import pytest

from tests.platform.hub.agents.test_orchestrator import refused
from tests.platform.hub.credentials.support import database_dump
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import World
from tests.platform.hub.telegram.support import BOT_ID, BOT_NAME, CODE, FAKE_TOKEN, KIND, NO_CONTRACT, Bot, body

CANARIES = (FAKE_TOKEN, FAKE_TOKEN.split(":", 1)[1], BOT_NAME, CODE)


def test_a_second_user_and_a_foreign_device_reach_nothing_of_the_owner(world: World, fleet: Fleet, bot: Bot) -> None:
    record = bot.created()
    record_id = record["header"]["id"]
    request_id = bot.linked()
    assert bot.status("ok", 1, 0).status_code == 200
    before = (bot.stored(), bot.rows("SELECT state FROM hub.device_request WHERE id = %s", request_id))
    other = Bot.build(world, fleet)
    stranger, foreign = other.user, other.device
    # the second user: its own endpoints answer its own (absent) data, never the owner's
    refused(stranger.browser.get(f"/v1/me/credentials/{KIND}"), 404, "not_found")
    assert other.me() == {"telegram": None}
    refused(stranger.browser.delete(f"/v1/me/credentials/{KIND}"), 404, "not_found")
    refused(stranger.browser.get(f"/v1/device-requests/{request_id}"), 404, "not_found")
    # writing the owner's record under the owner's name is no write of the second user
    taken = stranger.browser.put(
        f"/v1/me/credentials/{KIND}",
        json={"record": record, "expected_version": 0, "bot_id": BOT_ID},
        extensions=NO_CONTRACT,
    )
    assert (taken.status_code, taken.json()["error"]) == (401, "signature_invalid"), taken.text
    # a foreign device: no read, no write of the record, no link, no status
    client = other.client()
    refused(client.get(f"/v1/device/credentials/{bot.user.id}/{KIND}"), 404, "not_found")
    written = bot.record(version=2, record_id=record_id, author=foreign)
    refused(bot.device_put(written, 1, request_id, device=foreign), 403, "forbidden")
    refused(client.get(f"/v1/device/requests/{request_id}"), 404, "not_found")
    refused(bot.status("mismatch", 9, 9, device=foreign), 403, "device_not_assigned")
    # the owner's own device of another user's request: its link is not the device's either
    other_request = other.linked()
    refused(bot.client().get(f"/v1/device/requests/{other_request}"), 404, "not_found")
    assert (bot.stored(), bot.rows("SELECT state FROM hub.device_request WHERE id = %s", request_id)) == before
    # two users never use one bot
    refused(other.put(other.record(), 0), 409, "id_conflict", "bot_in_use")


def test_the_hub_stores_and_returns_no_token(
    world: World, fleet: Fleet, bot: Bot, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    answers: list[httpx.Response] = []

    def kept(response: httpx.Response) -> httpx.Response:
        answers.append(response)
        return response

    record = bot.record(sealed=body())
    assert kept(bot.put(record, 0)).status_code == 200
    record_id = record["header"]["id"]
    request_id = bot.linked()
    linked = body(accounts=[{"user_id": 4242, "chat_id": 4242, "linked_at": "2026-11-21T12:00:00.000Z"}])
    written = bot.record(version=2, record_id=record_id, author=bot.device, sealed=linked)
    assert kept(bot.device_put(written, 1, request_id)).status_code == 200
    kept(bot.device_put(written, 1, request_id, bot_id=BOT_ID + 1, extensions=NO_CONTRACT))
    assert kept(bot.status("ok", 3, 2)).status_code == 200  # the device's `getMe` confirmed the token: the claim
    assert kept(bot.status("conflict", 3, 2)).status_code == 200
    kept(bot.status(owner="x", extensions=NO_CONTRACT))
    kept(bot.user.browser.get("/v1/me/telegram"))
    kept(bot.user.browser.get(f"/v1/device-requests/{request_id}"))
    other = Bot.build(world, fleet)
    kept(other.put(other.record(sealed=body()), 0))  # refused: bot_in_use
    kept(bot.put(bot.record(version=3, record_id=record_id), 2, bot_id=None, extensions=NO_CONTRACT))
    assert len(answers) == 10
    assert sorted({answer.status_code for answer in answers}) == [200, 400, 403, 409]
    texts = {
        "answers": "\n".join(answer.text for answer in answers),
        "audit": "\n".join(str(row) for row in bot.rows("SELECT t::text FROM hub.audit t")),
        "log": caplog.text,
        "database": "\n".join(database_dump(cast(Any, bot))),
    }
    for place, text in texts.items():
        for canary in CANARIES:
            assert canary not in text, (place, canary)
    # what the hub keeps of the bot is metadata: its ID, the state and the counters
    assert bot.stored()[0][1:5] == (BOT_ID, "conflict", 3, 2)
