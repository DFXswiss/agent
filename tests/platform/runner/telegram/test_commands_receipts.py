"""ADR-706 section 12 (2026-12-10): the bot's command menu, `/help` and `/status` of a linked account, the receipt
reaction on a prompt the orchestrator took (taken off when the next answer reached the chat), and the message a prompt
replies to, passed on with it - as OpenClaw and nanobot do.

Real PostgreSQL, the Bot API double through the runner's own Telegram client, the guest's doubles for the hand-over.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.guestlink.errors import GuestRefused
from agent_runner.sync.backoff import Backoff
from agent_runner.telegram import bot, bridge, inbound, mirror, receipts, store, texts
from agent_runner.telegram.bot import Revoked

from ..credentials.kit import ALICE, BOB
from .support import (
    BOT_ID,
    CHAT,
    MAIN,
    NORMAL,
    OTHER_BOT_ID,
    STANDARD_REACTIONS,
    TOKEN,
    USER,
    Guest,
    Rig,
    bot_body,
    connection,
    guest,
    message,
    page,
    refusal,
    run,
)

USERNAME = "fake_test_bot"
LINKED = page(texts.NOT_CONNECTED)


def backoff() -> Backoff:
    return Backoff(random=lambda: 0.5)


async def poll(rig: Rig) -> float:
    return await bridge.poll_once(rig.context, ALICE, backoff(), {})


async def mirror_once(rig: Rig) -> float:
    return await mirror.mirror_once(rig.context, ALICE, 30.0, 2.0)


async def ready(rig: Rig, state: str = "idle") -> None:
    await rig.record(bot_body())
    await rig.session(state=state)
    await bridge.targets(rig.context)


async def states(rig: Rig) -> dict[int, str]:
    rows = await rig.rows("SELECT update_id, state FROM runner.telegram_update")
    return {int(r[0]): str(r[1]) for r in rows}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("/help", inbound.HELP),
        ("/status", inbound.STATUS),
        ("/status  ", inbound.STATUS),
        (f"/help@{USERNAME}", inbound.HELP),
        (f"/status@{USERNAME.upper()}", inbound.STATUS),  # the username without case, as for `/start`
        ("/help@another_bot", None),
        ("/status please", None),
        ("/Help", None),
        ("help", None),
        ("/helpme", None),
        ("/start", None),
        (None, None),
    ],
)
def test_only_the_bridges_commands_alone_are_commands(text: str | None, expected: str | None) -> None:
    assert inbound.command(text, USERNAME) == expected


def test_a_command_for_a_bot_without_a_username_in_the_record() -> None:
    assert inbound.command("/help", None) == inbound.HELP
    assert inbound.command(f"/help@{USERNAME}", None) is None


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ({}, "Weiter so"),
        (
            {"reply_to_message": {"message_id": 3, "text": "Soll ich mergen?", "from": {"id": BOT_ID, "is_bot": True}}},
            "[Reply to the orchestrator: Soll ich mergen?]\n\nWeiter so",
        ),
        (
            {"reply_to_message": {"message_id": 3, "text": "mein Text", "from": {"id": USER, "is_bot": False}}},
            "[Reply to: mein Text]\n\nWeiter so",
        ),
        (
            {
                "reply_to_message": {"message_id": 3, "text": "eins zwei drei", "from": {"id": BOT_ID, "is_bot": True}},
                "quote": {"text": "zwei", "position": 5},
            },
            "[Reply to the orchestrator: zwei]\n\nWeiter so",
        ),
        ({"reply_to_message": {"message_id": 3, "caption": "Bild <x>"}}, "[Reply to: Bild <x>]\n\nWeiter so"),
        ({"reply_to_message": {"message_id": 3, "sticker": {}}}, "Weiter so"),
        ({"reply_to_message": {"message_id": 3, "text": "  "}, "quote": {"text": " "}}, "Weiter so"),
        ({"reply_to_message": "not an object"}, "Weiter so"),
        ({"reply_to_message": {"message_id": 3, "text": "q" * 5000}}, "[Reply to: " + "q" * 4096 + "…]\n\nWeiter so"),
        ({"reply_to_message": {"message_id": 3, "text": "q" * 4096}}, "[Reply to: " + "q" * 4096 + "]\n\nWeiter so"),
        ({"quote": {"text": "without a reply"}}, "Weiter so"),
        (  # a forwarded message another person wrote: never passed on (ADR-706 section 1)
            {"reply_to_message": {"message_id": 3, "text": "fremd", "forward_origin": {"type": "user"}}},
            "Weiter so",
        ),
        (
            {
                "reply_to_message": {
                    "message_id": 3,
                    "text": "eins\n\nzwei  ]drei",
                    "from": {"id": USER, "is_bot": False},
                }
            },
            "[Reply to: eins zwei ]drei]\n\nWeiter so",
        ),
        (
            {"reply_to_message": {"message_id": 3, "text": texts.HELP, "from": {"id": BOT_ID, "is_bot": True}}},
            "[Reply to the bridge: " + " ".join(texts.HELP.split()) + "]\n\nWeiter so",
        ),
        (  # a fixed text sent with the page's link is the bridge's as well
            {"reply_to_message": {"message_id": 3, "text": LINKED, "from": {"id": BOT_ID, "is_bot": True}}},
            "[Reply to the bridge: " + " ".join(LINKED.split()) + "]\n\nWeiter so",
        ),
    ],
)
def test_the_message_a_prompt_replies_to_goes_with_it(extra: dict[str, Any], expected: str) -> None:
    update = message(9, "Weiter so", extra=extra)
    assert inbound.with_reply(update["message"], "Weiter so") == expected
    verdict = inbound.classify(update, bot.Bot(1, BOT_ID, (bot.Account(USER, CHAT, "2026-11-25T10:00:00.000Z"),)))
    assert verdict.action == inbound.PROMPT
    assert verdict.text == expected
    assert verdict.message_id == 9


def test_the_help_text_and_the_status_of_every_state(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """`/help` and `/status` are answered with a fixed text, settled `answered`, never handed over; `/status` names the
    session's state as this device holds it."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        cases = [
            ("idle", texts.STATUS_WAITING),
            ("working", texts.STATUS_WORKING),
            ("prompt_delivering", texts.STATUS_WORKING),
            ("suspended", texts.STATUS_PAUSED),
            ("stopping", texts.NOT_RUNNING),
        ]
        rig.bot.updates = [message(1, "/help")]
        await poll(rig)
        for index, (state, _text) in enumerate(cases, start=2):
            await rig.state(MAIN, state)
            rig.bot.updates = [message(index, f"/status@{USERNAME}")]
            await poll(rig)
        assert rig.bot.sent == [(CHAT, texts.HELP), *((CHAT, page(text)) for _state, text in cases)]
        assert delivery.env.handed == []
        # its orchestrator has a row here: `/status` never asks the hub about the connection
        assert ("GET", f"/v1/device/sessions/{MAIN}/orchestrator") not in rig.hub.routed
        assert set((await states(rig)).values()) == {store.ANSWERED}

    run(store_dsn, monkeypatch, body)


def test_status_of_a_session_starting_unknown_or_revoked(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig, state="agent_starting")
        guest(rig, monkeypatch)
        rig.bot.updates = [message(1, "/status")]
        await poll(rig)
        await rig.state(MAIN, "idle")
        await rig.rows("UPDATE runner.orchestrator SET state = 'ended' WHERE session_id = %s RETURNING 1", MAIN)
        rig.bot.updates = [message(2, "/status")]
        await poll(rig)  # its orchestrator revoked while the session goes on: not connected
        await rig.rows("DELETE FROM runner.orchestrator RETURNING 1")
        rig.hub.orchestrator_views[MAIN] = connection(requested=True)
        rig.bot.updates = [message(3, "/status")]
        await poll(rig)  # running, its orchestrator's keys not registered yet but on their way: starting
        unknown = "0193000c-0000-7000-8000-00000000ffff"
        await rig.rows("UPDATE runner.telegram_poll SET session_id = %s RETURNING 1", unknown)
        rig.bot.updates = [message(4, "/status")]
        await poll(rig)  # a session this device does not know
        assert [text for _chat, text in rig.bot.sent] == [
            texts.STATUS_STARTING,
            page(texts.NOT_CONNECTED),
            texts.STATUS_STARTING,
            page(texts.NOT_RUNNING),
        ]

    run(store_dsn, monkeypatch, body)


def test_a_command_of_a_stranger_is_refused_silently(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        rig.bot.updates = [message(1, "/status", user=9999, chat=9999)]
        await poll(rig)
        assert rig.bot.sent == []
        assert await states(rig) == {1: store.REFUSED}

    run(store_dsn, monkeypatch, body)


def test_a_command_waits_for_the_bots_pause(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        rig.bot.updates = [message(1, "/help")]
        rig.bot.scripted["sendMessage"] = [refusal(429, retry_after=3)]
        await poll(rig)
        assert rig.bot.sent == []
        rig.env.clock.now += 3
        await poll(rig)
        assert rig.bot.sent == [(CHAT, texts.HELP)]

    run(store_dsn, monkeypatch, body)


def test_a_prompt_the_orchestrator_took_gets_the_receipt_until_the_answer(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reaction goes on the message once the guest took the prompt, and comes off when the next answer reached the
    chat; the reply's quoted text goes to the orchestrator with the prompt."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        quoted = {"reply_to_message": {"message_id": 4, "text": "Frage?", "from": {"id": BOT_ID, "is_bot": True}}}
        rig.bot.updates = [message(7, "Ja", extra=quoted)]
        await poll(rig)
        assert delivery.env.handed == [(MAIN, "[Reply to the orchestrator: Frage?]\n\nJa")]
        assert rig.bot.reactions == [(CHAT, 7, receipts.EMOJI)]
        await rig.served()
        await rig.output("Erledigt.", "m1", ts="2026-11-25T12:00:00.000Z")
        assert await mirror_once(rig) == 2.0
        assert rig.bot.sent[-1] == (CHAT, "Erledigt.")
        assert rig.bot.reactions == [(CHAT, 7, receipts.EMOJI), (CHAT, 7, None)]
        assert rig.bot.calls[-2:] == ["sendMessage", "setMessageReaction"]
        assert await mirror_once(rig) == 2.0  # taken off once
        assert len(rig.bot.reactions) == 2

    run(store_dsn, monkeypatch, body)


def test_a_receipt_that_fails_is_logged_and_the_prompt_stays_accepted(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        rig.bot.scripted["setMessageReaction"] = [refusal(400, "Bad Request: REACTION_INVALID")]
        rig.bot.updates = [message(1, "eins")]
        await poll(rig)
        assert await states(rig) == {1: store.ACCEPTED}
        assert rig.bot.reactions == []
        assert "runner.telegram receipt_failed owner=" in rig.env.log()
        assert "kind=bad_request" in rig.env.log()
        rig.bot.scripted["setMessageReaction"] = [refusal(401, "Unauthorized")]
        rig.bot.updates = [message(2, "zwei")]
        await poll(rig)  # the prompt is taken: a `401` of its reaction is only logged
        assert (await states(rig))[2] == store.ACCEPTED
        assert "kind=unauthorized" in rig.env.log()
        assert TOKEN not in rig.env.log()

    run(store_dsn, monkeypatch, body)


async def marked(rig: Rig, *message_ids: int) -> None:
    for message_id in message_ids:
        await receipts.mark(rig.context, ALICE, _client(rig), CHAT, message_id)


def _client(rig: Rig) -> Any:
    return bot.make_client(TOKEN, bot.pause_of(rig.context, ALICE, BOT_ID))


def test_what_an_answer_owes_comes_off_also_after_a_pause_and_a_revoked_token(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An answer owes the marks made until then; a 400 drops one, the pause and a 429 keep the rest owed, a 401 is
    `Revoked` with the mark still owed; a mark made after the answer stays until the next answer."""

    async def body(rig: Rig) -> None:
        client = _client(rig)
        state = receipts.of(rig.context, ALICE, BOT_ID)
        await receipts.mark(rig.context, ALICE, client, CHAT, 0)  # a message without an ID is not marked
        await marked(rig, 1, 2, 3)
        receipts.answered(rig.context, ALICE, BOT_ID, CHAT)
        receipts.answered(rig.context, ALICE, BOT_ID, 12345)  # a chat without marks owes nothing
        receipts.answered(rig.context, ALICE, OTHER_BOT_ID, CHAT)  # another bot's message IDs: nothing of this bot
        assert receipts.of(rig.context, ALICE, OTHER_BOT_ID).owed == {}
        await marked(rig, 4)  # after the answer: not owed by it
        assert (state.marked, state.owed) == ({CHAT: [1, 2, 3, 4]}, {CHAT: 3})
        rig.bot.scripted["setMessageReaction"] = [refusal(400), refusal(429, retry_after=3)]
        await receipts.clear_owed(rig.context, ALICE, client)
        assert (state.marked, state.owed) == ({CHAT: [2, 3, 4]}, {CHAT: 2})  # 1 dropped after its 400, 2 kept
        await receipts.clear_owed(rig.context, ALICE, client)  # the pause holds: nothing is tried
        assert rig.bot.calls.count("setMessageReaction") == 6
        assert rig.env.log().count("receipt_clear_failed") == 2  # the 400 and the 429, nothing in the pause
        rig.env.clock.now += 3
        rig.bot.scripted["setMessageReaction"] = [refusal(401, "Unauthorized")]
        with pytest.raises(Revoked):
            await receipts.clear_owed(rig.context, ALICE, client)
        assert (state.marked, state.owed) == ({CHAT: [2, 3, 4]}, {CHAT: 2})
        await receipts.clear_owed(rig.context, ALICE, client)
        assert (state.marked, state.owed) == ({CHAT: [4]}, {})
        assert rig.bot.reactions[-2:] == [(CHAT, 2, None), (CHAT, 3, None)]
        receipts.answered(rig.context, ALICE, BOT_ID, CHAT)
        await receipts.clear_owed(rig.context, ALICE, client)
        assert (state.marked, state.owed) == ({}, {})
        await marked(rig, 5)
        receipts.of(rig.context, BOB, BOT_ID).marked[CHAT] = [9]  # another owner's marks stay
        inbound.forget(rig.context, ALICE)  # the owner's bridge stopped
        assert receipts.of(rig.context, ALICE, BOT_ID).marked == {}
        assert receipts.of(rig.context, BOB, BOT_ID).marked == {CHAT: [9]}
        await client.aclose()

    run(store_dsn, monkeypatch, body)


def test_the_marks_of_a_chat_are_bounded(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Beyond `MARKED_MAX` the oldest mark is forgotten (it stays on its message) and is owed no more."""

    async def body(rig: Rig) -> None:
        monkeypatch.setattr(receipts, "MARKED_MAX", 2)
        client = _client(rig)
        state = receipts.of(rig.context, ALICE, BOT_ID)
        await marked(rig, 9, 1, 2)  # nothing owed yet: the oldest is only forgotten
        assert (state.marked, state.owed) == ({CHAT: [1, 2]}, {})
        receipts.answered(rig.context, ALICE, BOT_ID, CHAT)
        await marked(rig, 3)
        assert (state.marked, state.owed) == ({CHAT: [2, 3]}, {CHAT: 1})
        await marked(rig, 4)
        assert (state.marked, state.owed) == ({CHAT: [3, 4]}, {CHAT: 0})
        await receipts.clear_owed(rig.context, ALICE, client)
        assert (state.marked, state.owed) == ({CHAT: [3, 4]}, {})
        await client.aclose()

    run(store_dsn, monkeypatch, body)


def test_an_emoji_telegram_does_not_take_as_a_reaction_is_logged(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(rig: Rig) -> None:
        assert receipts.EMOJI in STANDARD_REACTIONS
        monkeypatch.setattr(receipts, "EMOJI", "🦖")
        await marked(rig, 1)
        assert rig.bot.reactions == []
        assert "kind=bad_request" in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_a_prompt_the_hub_holds_already_gets_its_receipt(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """`prompt_taken`: the update is stored `accepted` (the hub holds the prompt), and the message gets the receipt."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)

        async def taken(self: Guest, session_id: str, text: str, prompt_id: str) -> dict[str, Any]:
            raise GuestRefused("orchestrator", 409, "id_conflict", cause="prompt_taken")

        monkeypatch.setattr(Guest, "orchestrator_telegram", taken)
        rig.bot.updates = [message(3, "schon da")]
        await poll(rig)
        assert await states(rig) == {3: store.ACCEPTED}
        assert rig.bot.reactions == [(CHAT, 3, receipts.EMOJI)]

    run(store_dsn, monkeypatch, body)


def test_a_message_the_chat_blocked_owes_no_receipt(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """An answer that did not reach the chat (`403`, `400`) takes no receipt off and renews no typing."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        rig.bot.updates = [message(7, "Ja")]
        await poll(rig)
        await rig.served()
        await rig.output("eins", "m1", ts="2026-11-25T12:00:00.000Z")
        await rig.output("zwei", "m2", ts="2026-11-25T12:01:00.000Z")
        rig.bot.scripted["sendMessage"] = [refusal(403, "Forbidden: bot was blocked by the user"), refusal(400)]
        assert await mirror_once(rig) == 2.0
        assert rig.bot.reactions == [(CHAT, 7, receipts.EMOJI)]
        assert receipts.of(rig.context, ALICE, BOT_ID).owed == {}

    run(store_dsn, monkeypatch, body)


def test_a_receipt_an_answer_owes_comes_off_after_a_429_in_the_same_pass(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pass delivers the answer, then a later message of the pass gets a `429`: the receipt stays owed and comes
    off at the first pass after the pause, without a further answer."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        rig.bot.updates = [message(7, "Ja")]
        await poll(rig)
        await rig.served()
        await rig.output("eins", "m1", ts="2026-11-25T12:00:00.000Z")
        await rig.output("zwei", "m2", ts="2026-11-25T12:01:00.000Z")
        rig.bot.scripted["sendMessage"] = [NORMAL, refusal(429, retry_after=3)]
        assert await mirror_once(rig) == 3.0
        assert rig.bot.reactions == [(CHAT, 7, receipts.EMOJI)]
        rig.env.clock.now += 3
        await rig.rows("UPDATE runner.telegram_out SET next_at = now() - interval '1 second' RETURNING 1")
        rig.bot.scripted["sendMessage"] = [refusal(500, "Internal Server Error")]  # no further answer arrives
        assert await mirror_once(rig) == 2.0
        assert rig.bot.reactions == [(CHAT, 7, receipts.EMOJI), (CHAT, 7, None)]

    run(store_dsn, monkeypatch, body)


def test_the_command_menu_is_set_once_per_checked_record(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """After `getMe` confirmed a record version: the menu for every language and the German one; not again while the
    version stays; a failure is logged by its kind and the poll goes on."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        checked: dict[str, int] = {}
        await bridge.poll_once(rig.context, ALICE, backoff(), checked)
        assert rig.bot.menus == [
            (None, [{"command": c, "description": d} for c, d in texts.COMMANDS[None]]),
            ("de", [{"command": c, "description": d} for c, d in texts.COMMANDS["de"]]),
        ]
        await bridge.poll_once(rig.context, ALICE, backoff(), checked)
        assert len(rig.bot.menus) == 2
        await rig.record(bot_body(), version=2)
        rig.bot.scripted["setMyCommands"] = [refusal(400, "Bad Request: BOT_COMMAND_INVALID"), NORMAL]
        await bridge.poll_once(rig.context, ALICE, backoff(), checked)
        assert len(rig.bot.menus) == 3
        assert "runner.telegram commands_failed owner=" in rig.env.log()
        assert "getUpdates" in rig.bot.calls
        await rig.record(bot_body(), version=3)
        rig.bot.scripted["setMyCommands"] = [refusal(429, retry_after=2)]
        before, logged = rig.bot.calls.count("setMyCommands"), rig.env.log().count("commands_failed")
        await bridge.poll_once(rig.context, ALICE, backoff(), checked)
        assert rig.bot.calls.count("setMyCommands") == before + 1  # the pause holds: the German menu is not tried
        assert rig.env.log().count("commands_failed") == logged + 1
        assert "kind=rate_limited" in rig.env.log()
        assert len(rig.bot.menus) == 3
        before, logged = rig.bot.calls.count("setMyCommands"), rig.env.log().count("commands_failed")
        await bridge.poll_once(rig.context, ALICE, backoff(), checked)  # the pause holds: nothing tried
        assert rig.bot.calls.count("setMyCommands") == before
        assert rig.env.log().count("commands_failed") == logged  # not even a refusal of the paused client
        rig.env.clock.now += 2
        await bridge.poll_once(rig.context, ALICE, backoff(), checked)  # after the pause: the menu of version 3
        assert len(rig.bot.menus) == 5
        await bridge.poll_once(rig.context, ALICE, backoff(), checked)
        assert len(rig.bot.menus) == 5

    run(store_dsn, monkeypatch, body)


def test_the_menu_goes_only_from_the_serving_device_and_again_after_a_stop(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        rig.hub.status_refusals = [(403, {"error": "device_not_assigned"})]
        await poll(rig)
        assert rig.bot.menus == []  # the hub names another device: no menu from here
        await rig.served()
        await poll(rig)
        assert len(rig.bot.menus) == 2
        await bridge.Bridge(rig.context).stop(ALICE)  # the owner's bridge stopped: a new start sets it again
        await rig.served()
        await poll(rig)
        assert len(rig.bot.menus) == 4

    run(store_dsn, monkeypatch, body)


def test_a_revoked_token_on_the_menu_stops_the_bot(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig)
        rig.bot.scripted["setMyCommands"] = [refusal(401, "Unauthorized")]
        assert await poll(rig) == bridge.IDLE_S
        async with rig.env.pool.connection() as conn:
            found = await store.poll(conn, ALICE)
        assert found is not None
        assert found.state == "token_revoked"

    run(store_dsn, monkeypatch, body)
