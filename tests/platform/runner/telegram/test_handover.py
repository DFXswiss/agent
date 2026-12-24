"""ADR-706 sections 4 and 10: the channel moving between devices and sessions.

- One Telegram message never becomes two prompts after the bot moved to another device: the settled offset reaches
  Telegram right after the batch (`getUpdates(offset, 0)`), so the second device never gets what the first handled;
  and should it still get it (the confirmation failed), the prompt carries the same event ID (`inbound.prompt_id`),
  which the hub refuses (`id_conflict` / `prompt_taken`): the second device records it as delivered, sends no prompt
  and no fixed text.
- The runner serves only the session the hub names (the newest main session of the user's hosted orchestrator,
  ADR-763): the status names the session, and with two hosted orchestrator main sessions of the owner on this device (an
  older main session, or one of a row only the table of `0053_hosted_orchestrator` names, ADR-763 §4) a `403` moves
  the row to the next one (`bridge.candidates`,
  `bridge.following`).
- A retired owner keeps asking the hub every `IDLE_S` without opening the record, and serves again once the hub takes
  its status (the session the hub names comes back to this device).

"Another device" is a second store of the same bot: the bridge's tables emptied, as a device that never saw the bot.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from agent_runner.crypto.ids import is_uuid7, uuid7_ms
from agent_runner.guestlink.errors import GuestRefused
from agent_runner.sync.backoff import Backoff
from agent_runner.telegram import bridge, inbound, mirror, store, texts

from ..credentials.kit import ALICE, BOB
from .support import (
    BOB_MAIN,
    BOB_ORG,
    BOB_TASK,
    BOB_WG,
    BOT_ID,
    CHAT,
    MAIN,
    NEWER,
    OTHER_BOT_ID,
    OTHER_TOKEN,
    Guest,
    Rig,
    bot_of,
    guest,
    message,
    page,
    run,
)

DEVICE_B_SESSION = "0193000c-0000-7000-8000-0000000000d1"
"""The session the hub names on another device (the newest main session of the user's hosted orchestrator)."""
FORBIDDEN = (403, {"error": "device_not_assigned"})


def backoff() -> Backoff:
    return Backoff(random=lambda: 0.5)


async def poll(rig: Rig) -> float:
    return await bridge.poll_once(rig.context, ALICE, backoff(), {})


async def row(rig: Rig) -> store.Poll:
    async with rig.env.pool.connection() as conn:
        found = await store.poll(conn, ALICE)
    assert found is not None
    return found


async def ready(rig: Rig) -> None:
    await rig.record()
    await rig.session()
    await bridge.targets(rig.context)


async def another_device(rig: Rig) -> None:
    """This store as the one of a device that never served the bot."""
    async with rig.env.pool.connection() as conn:
        for table in ("telegram_update", "telegram_poll", "telegram_out", "telegram_notice"):
            await conn.execute(f"DELETE FROM runner.{table}")
    await bridge.targets(rig.context)


def test_the_prompt_id_is_the_same_on_every_device() -> None:
    """A UUIDv7 whose millisecond part is the message's date and whose rest comes from the bot and the update ID."""
    update = message(41, "hello")
    first = inbound.prompt_id(bot_of(), update)
    assert first == inbound.prompt_id(bot_of(), message(41, "another text, the same update"))
    assert is_uuid7(first)
    assert uuid7_ms(first) == update["message"]["date"] * 1000
    assert first != inbound.prompt_id(bot_of(), message(42, "hello"))
    assert first != inbound.prompt_id(bot_of(OTHER_BOT_ID, OTHER_TOKEN), update)
    # the random part is keyed by the token: another token of the same bot ID gives another ID (nobody without the
    # token can derive it)
    assert first != inbound.prompt_id(bot_of(BOT_ID, OTHER_TOKEN), update)
    # an update without a message or without a date takes the millisecond 0
    assert uuid7_ms(inbound.prompt_id(bot_of(), {"update_id": 41, "callback_query": {"id": "1"}})) == 0
    assert uuid7_ms(inbound.prompt_id(bot_of(), message(41, extra={"date": None}))) == 0


def test_a_settled_update_reaches_no_second_device(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Device A hands the text over and confirms its offset at Telegram before it asks the hub again; the hub then
    names device B (A's status is refused): B's first long poll gets nothing of what A handled."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [message(1, "for the orchestrator")]
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, "for the orchestrator")]
        assert rig.bot.offsets == [0, 2]  # the long poll, then the confirmation right after the batch
        assert rig.bot.updates == []  # Telegram forgot the update
        # the hub names another device now: A asks before its next poll and stops
        rig.hub.status_refusals = [FORBIDDEN]
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.offsets == [0, 2]
        # device B starts with its own offset 0 and gets nothing A handled
        await another_device(rig)
        assert await poll(rig) == 0.0
        assert rig.bot.offsets == [0, 2, 0]
        assert delivery.env.handed == [(MAIN, "for the orchestrator")]
        assert rig.bot.sent == []

    run(store_dsn, monkeypatch, body)


def test_a_kept_message_moves_to_the_device_that_serves_next(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Device A keeps a message and loses the channel: it confirmed nothing, so Telegram gives the message to device B,
    which hands it over once; A stops asking Telegram and hands nothing over."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        await rig.state(MAIN, "failed")
        rig.bot.updates = [message(1, "for the next device")]
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.sent == [(CHAT, page(texts.NOT_RUNNING))]
        rig.hub.status_refusals = [FORBIDDEN]
        assert await poll(rig) == bridge.IDLE_S
        assert (rig.bot.offsets, delivery.env.handed) == ([0], [])
        await another_device(rig)
        await rig.state(MAIN, "idle")  # the session that runs on device B
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, "for the next device")]
        assert rig.bot.updates == []
        assert rig.bot.sent == [(CHAT, page(texts.NOT_RUNNING))]

    run(store_dsn, monkeypatch, body)


def test_a_repeat_on_a_second_device_is_refused_by_the_hub(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The confirmation after the batch fails (logged; the next long poll would confirm it), and device A loses the
    bot before that: device B gets the same update again. Its prompt carries the same event ID; the hub refuses it
    (`id_conflict` / `prompt_taken`), and B records the update as accepted with that ID - no second prompt, no text."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        taken: set[str] = set()
        original = Guest.orchestrator_telegram

        async def once(self: Guest, session_id: str, text: str, prompt_id: str) -> dict[str, Any]:
            """The hub's rule for event IDs: a second, different event with a known ID is refused."""
            if prompt_id in taken:
                self.env.prompt_ids.append(prompt_id)
                raise GuestRefused("orchestrator", 409, "id_conflict", cause="prompt_taken")
            taken.add(prompt_id)
            return await original(self, session_id, text, prompt_id)

        monkeypatch.setattr(Guest, "orchestrator_telegram", once)
        update = message(5, "only once")
        rig.bot.updates = [update]
        rig.bot.scripted["getUpdates"] = ["normal", "unreachable"]  # the long poll, then the confirmation fails
        assert await poll(rig) == 0.0
        assert "acknowledge_failed owner=" in rig.env.log()
        assert "kind=unreachable" in rig.env.log()
        assert rig.bot.updates == [update]  # Telegram still holds it
        assert (await row(rig)).update_offset == 6  # settled here
        # device B gets it again and hands it over with the same ID: the hub refuses the repeat
        await another_device(rig)
        assert await poll(rig) == 0.0
        expected = inbound.prompt_id(bot_of(), update)
        assert delivery.env.prompt_ids == [expected, expected]
        assert delivery.env.handed == [(MAIN, "only once")]  # one prompt
        assert await rig.rows("SELECT update_id, state, event_id::text FROM runner.telegram_update") == [
            (5, store.ACCEPTED, expected)
        ]
        assert rig.bot.sent == []  # no "may not have arrived", no other fixed text
        assert texts.MAY_NOT_HAVE_ARRIVED not in [text for _chat, text in rig.bot.sent]
        assert rig.bot.updates == []  # B confirmed it

    run(store_dsn, monkeypatch, body)


def test_two_hosted_orchestrator_sessions_on_one_device(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The newest local session is not the one the hub names (the hub names the older session as the newest main
    session of the user's hosted orchestrator): the hub refuses the status of the newer one, the row moves to the next
    candidate, the poller asks with it and serves it - polls, hands over and mirrors only that session; a refusal of
    every candidate cycles."""

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session(MAIN, created=datetime(2026, 11, 20, tzinfo=UTC))
        await rig.session(NEWER, task="0193000c-0000-7000-8000-0000000000a9")
        await rig.session(BOB_MAIN, owner=BOB, task=BOB_TASK, org=BOB_ORG, wg=BOB_WG)  # another owner: no candidate
        await bridge.targets(rig.context)
        assert (await row(rig)).session_id == NEWER
        delivery = guest(rig, monkeypatch)
        rig.hub.serving = MAIN
        rig.bot.updates = [message(1, "for the orchestrator the hub names")]
        await rig.output("from the newer session", "m-newer", sid=NEWER)
        await rig.output("from the session the hub names", "m-main")
        assert await poll(rig) == bridge.IDLE_S  # NEWER refused: retired, the next candidate in the row
        found = await row(rig)
        assert (found.retired, found.served, found.session_id) == (True, False, MAIN)
        assert rig.bot.calls == ["getMe"]  # the record's bot was checked, nothing polled
        assert await mirror.mirror_once(rig.context, ALICE, 30.0, 2.0) == 30.0  # not served: nothing mirrored
        assert await poll(rig) == 0.0  # asked with MAIN: taken, served, polled
        found = await row(rig)
        assert (found.retired, found.served, found.session_id) == (False, True, MAIN)
        assert rig.hub.sessions[:3] == [NEWER, MAIN, MAIN]
        assert delivery.env.handed == [(MAIN, "for the orchestrator the hub names")]
        assert await mirror.mirror_once(rig.context, ALICE, 30.0, 2.0) == 2.0
        assert rig.bot.sent == [(CHAT, "from the session the hub names")]
        # targets keeps the row (NEWER is not newer than every session seen)
        await bridge.targets(rig.context)
        assert (await row(rig)).session_id == MAIN
        # the hub names a session of another device: both candidates are refused in turn, cyclically
        rig.hub.serving = DEVICE_B_SESSION
        assert await poll(rig) == bridge.IDLE_S
        assert (await row(rig)).session_id == NEWER
        assert await poll(rig) == bridge.IDLE_S
        assert (await row(rig)).session_id == MAIN
        assert rig.hub.sessions[-2:] == [MAIN, NEWER]

    run(store_dsn, monkeypatch, body)


def test_the_channel_comes_back(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Device A serves the session the hub names; the hub then names a session on device B, so it refuses A, which
    stays retired and asks every `IDLE_S` without opening the record (no `getMe`, no `getUpdates`). The hub names A's
    session again: it takes A's status, and A serves - polls and mirrors. The session moves away again and comes back
    the same way; a newer local session clears the retirement at once."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        assert await poll(rig) == 0.0  # served
        rig.hub.serving = DEVICE_B_SESSION  # the hub names a session on device B
        assert await poll(rig) == bridge.IDLE_S  # refused before the poll: retired
        assert (await row(rig)).retired
        calls = len(rig.bot.calls)
        for _ in range(3):
            assert await poll(rig) == bridge.IDLE_S
        assert len(rig.bot.calls) == calls  # the record was never opened while retired
        assert (await row(rig)).retired
        assert rig.hub.sessions[-3:] == [MAIN] * 3  # asked every pass with the only candidate
        # the session on device B goes away: the hub names this device's session (MAIN) again (ADR-706 section 10)
        rig.hub.serving = MAIN
        rig.bot.updates = [message(1, "after the hand-back")]
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, "after the hand-back")]
        found = await row(rig)
        assert (found.retired, found.served) == (False, True)
        await rig.output("answer after the hand-back", "m1")
        assert await mirror.mirror_once(rig.context, ALICE, 30.0, 2.0) == 2.0
        assert rig.bot.sent == [(CHAT, "answer after the hand-back")]
        # away and back once more
        rig.hub.serving = DEVICE_B_SESSION
        assert await poll(rig) == bridge.IDLE_S
        rig.hub.serving = MAIN
        assert await poll(rig) == 0.0
        assert not (await row(rig)).retired
        # a newer local session clears a retirement at once (`store.serve`), without the hub's word yet
        rig.hub.serving = DEVICE_B_SESSION
        assert await poll(rig) == bridge.IDLE_S
        await rig.session(NEWER, created=datetime(2026, 11, 26, tzinfo=UTC))
        await bridge.targets(rig.context)
        found = await row(rig)
        assert (found.retired, found.served, found.session_id) == (False, False, NEWER)

    run(store_dsn, monkeypatch, body)


def test_ok_names_only_a_bot_get_me_confirmed(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-706 section 6: `ok` carries the `bot_id` that `getMe` confirmed, and only for the confirmed record version
    that is also the cached one (the hub claims the bot on it). Neither the forced report after a start nor a retired
    owner's question sends `ok` for a newer record this device has not checked: the retired owner opens the new record,
    checks it with `getMe` and only then asks the hub with it. An `ok` the hub refuses (the stored `bot_id` is not the
    confirmed bot: the owner's write named another bot than its token's) polls nothing."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        assert await poll(rig) == 0.0
        found = await row(rig)
        assert (found.state, found.confirmed_version, found.record_version) == ("ok", 1, 1)
        assert rig.hub.confirmed == [BOT_ID]
        # a newer record reaches the cache: the forced report after a start sends no `ok` for it
        await rig.record(version=2)
        asked = len(rig.hub.sessions)
        assert await bridge.report(rig.context, ALICE, force=True)
        assert len(rig.hub.sessions) == asked
        # retired with the former version: the owner opens the new record, checks it, then asks with it
        rig.hub.status_refusals = [FORBIDDEN]
        assert await bridge.serving(rig.context, ALICE, backoff()) == bridge.IDLE_S  # `ok` of version 1: not sent
        assert len(rig.hub.sessions) == asked
        async with rig.env.pool.connection() as conn:
            assert await store.retire(conn, await row(rig), MAIN)
        calls = len(rig.bot.calls)
        rig.hub.status_refusals = []
        assert await poll(rig) == 0.0
        assert rig.bot.calls[calls:][:1] == ["getMe"]  # checked before the hub was asked
        found = await row(rig)
        assert (found.retired, found.confirmed_version, found.record_version) == (False, 2, 2)
        assert rig.hub.confirmed[asked:][0] == BOT_ID
        # the stored `bot_id` names another bot than the confirmed one: the hub refuses `ok`, nothing is polled
        rig.hub.bot_ids[ALICE] = OTHER_BOT_ID
        polls = rig.bot.calls.count("getUpdates")
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.calls.count("getUpdates") == polls
        assert "code=request_invalid" in rig.env.log()
        # a refused status stops the mirror until the hub takes one again (05-runner.md section 17.8 item 1)
        assert not (await row(rig)).served

    run(store_dsn, monkeypatch, body)


def test_the_next_candidate() -> None:
    """`following`: the candidate after the current one, cyclically; the first when the current one is none of them;
    the current one without candidates."""
    assert bridge.following(["a", "b", "c"], "a") == "b"
    assert bridge.following(["a", "b", "c"], "c") == "a"
    assert bridge.following(["a", "b"], "x") == "a"
    assert bridge.following([], "x") == "x"
