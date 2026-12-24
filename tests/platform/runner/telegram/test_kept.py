"""ADR-706 section 4, amendment of 2026-12-24: a message the orchestrator cannot take is kept, told once, and handed
over once and in order as soon as the orchestrator - also a new session of it - can take it.

The poller runs for real against the Bot API double, which keeps every update whose offset is not confirmed, as Telegram
does; the store is a real PostgreSQL, the guest the delivery's double.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.orchestrator import store as orchestrator_store
from agent_runner.sync.backoff import Backoff
from agent_runner.telegram import bridge, inbound, store, texts
from agent_runner.telegram.client import UPDATE_LIMIT

from ..credentials.kit import ALICE
from .support import (
    CHAT,
    LINKED_AT,
    MAIN,
    NEWER,
    ORG,
    USER,
    Rig,
    age,
    bot_body,
    connection,
    guest,
    message,
    page,
    pairing_of,
    refusal,
    run,
)

LATER = datetime(2026, 11, 26, tzinfo=UTC)
SECOND = 6001
"""A second linked account (its chat has the same ID)."""
TAKEN = GuestRefused("orchestrator", 409, "id_conflict", cause="prompt_taken")


async def poll(rig: Rig) -> float:
    return await bridge.poll_once(rig.context, ALICE, Backoff(random=lambda: 0.5), {})


async def ready(rig: Rig) -> None:
    await rig.record()
    await rig.session()
    assert await bridge.targets(rig.context) == [ALICE]


async def connect(rig: Rig, sid: str) -> None:
    """The owner connected the session's orchestrator (its keys registered, its pairing handed over)."""
    async with rig.env.pool.connection() as conn:
        await orchestrator_store.register(conn, sid, pairing_of(sid), LATER)
        await orchestrator_store.handed_over(conn, sid, LATER)


async def states(rig: Rig) -> dict[int, str]:
    rows = await rig.rows("SELECT update_id, state FROM runner.telegram_update")
    return {int(row[0]): str(row[1]) for row in rows}


async def told(rig: Rig, update_id: int) -> set[str]:
    ((words,),) = await rig.rows("SELECT told FROM runner.telegram_update WHERE update_id = %s", update_id)
    return set(words)


@pytest.mark.parametrize("passes", [1, 80], ids=["device_failed", "model_access_unavailable"])
def test_messages_around_a_replaced_session_arrive_once_and_in_order(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, passes: int
) -> None:
    """The main session fails with a message handed over whose answer was lost (before), a second one comes while there
    is none (during), a third once the new session runs but is not connected (after). `model_access_unavailable`: the
    new sessions fail before they reach a device, so this one goes on serving for many passes. Each message is told
    that it is kept, none is asked for again, and once the new session is connected all three are handed to it, in
    order, each with one event ID: the hub refuses the repeat of the first (`prompt_taken`)."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.hub.serving = MAIN
        delivery.env.failures = [GuestUnreachable("orchestrator")]
        rig.bot.updates = [message(1, "before")]
        assert await poll(rig) == bridge.HOLD_S
        await rig.state(MAIN, "failed")
        rig.bot.updates.append(message(2, "during"))
        for _ in range(passes):
            assert await poll(rig) == bridge.IDLE_S
        sent = [(CHAT, page(texts.NOT_RUNNING)), (CHAT, texts.KEPT)]
        assert rig.bot.sent == sent
        # the platform starts a new main session here; nobody connected its orchestrator yet
        await rig.session(NEWER, created=LATER, claimed=False)
        assert await bridge.targets(rig.context) == [ALICE]
        rig.hub.serving = NEWER
        rig.hub.orchestrator_views[NEWER] = connection(NEWER)
        rig.bot.updates.append(message(3, "after"))
        for _ in range(2):
            assert await poll(rig) == bridge.IDLE_S
        sent += [(CHAT, page(texts.NOT_CONNECTED)), (CHAT, texts.KEPT)]
        assert rig.bot.sent == sent
        assert [reply and reply["message_id"] for reply in rig.bot.replies] == [1, 2, 1, 3]
        assert delivery.env.handed == [(MAIN, "before")]
        assert await states(rig) == dict.fromkeys((1, 2, 3), store.HELD)
        # connected: handed over by itself, once each
        await connect(rig, NEWER)
        delivery.env.failures = [TAKEN]
        assert await poll(rig) == 0.0
        assert delivery.env.handed[1:] == [(NEWER, "before"), (NEWER, "during"), (NEWER, "after")]
        assert delivery.env.prompt_ids[0] == delivery.env.prompt_ids[1]
        assert len(set(delivery.env.prompt_ids)) == 3
        assert await states(rig) == dict.fromkeys((1, 2, 3), store.ACCEPTED)
        assert rig.bot.updates == []
        await poll(rig)
        assert len(delivery.env.handed) == 4
        assert rig.bot.sent == sent

    run(store_dsn, monkeypatch, body)


def test_a_revoked_orchestrator_does_not_connect_by_itself(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The owner revoked the orchestrator: a kept message neither hands anything over, nor wakes the session, nor
    changes the connection, however often it is offered; only the owner's new connection lets it through."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        await rig.rows("UPDATE runner.orchestrator SET state = 'ended' WHERE session_id = %s RETURNING state", MAIN)
        rig.bot.updates = [message(1, "still there?")]
        for _ in range(inbound.MAX_HOLDS + 5):
            assert await poll(rig) == bridge.IDLE_S
        assert (delivery.env.handed, delivery.resumed) == ([], [])
        assert await rig.rows("SELECT state FROM runner.orchestrator") == [("ended",)]
        assert rig.bot.sent == [(CHAT, page(texts.NOT_CONNECTED))]
        assert rig.env.log().count("kept owner=") == 1
        await rig.session(NEWER, created=LATER)
        assert await bridge.targets(rig.context) == [ALICE]
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(NEWER, "still there?")]
        assert rig.bot.sent == [(CHAT, page(texts.NOT_CONNECTED))]

    run(store_dsn, monkeypatch, body)


def test_the_last_message_of_a_full_answer_says_that_later_ones_get_no_word(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Telegram returns `UPDATE_LIMIT` updates at a time: the last of them is told that later ones are kept without an
    answer; those stay at Telegram and are handed over after the first ones, in order."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        await rig.state(MAIN, "stopped")
        count = UPDATE_LIMIT + 2
        rig.bot.updates = [message(n, f"text {n}") for n in range(1, count + 1)]
        for _ in range(2):
            assert await poll(rig) == bridge.IDLE_S
        kept = [(CHAT, texts.KEPT)] * (UPDATE_LIMIT - 2)
        expected = [(CHAT, page(texts.NOT_RUNNING)), *kept, (CHAT, texts.KEPT_LAST)]
        assert rig.bot.sent == expected
        await rig.state(MAIN, "idle")
        assert await poll(rig) == 0.0
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, f"text {n}") for n in range(1, count + 1)]
        assert rig.bot.sent == expected

    run(store_dsn, monkeypatch, body)


def test_every_linked_chat_gets_the_reason_with_its_link(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A message of a second linked account behind a kept one of the first: its chat gets each reason itself, once, and
    "kept" for its next message; a message that comes first later is not told the same reason again."""

    async def body(rig: Rig) -> None:
        accounts = [{"user_id": who, "chat_id": who, "linked_at": LINKED_AT} for who in (USER, SECOND)]
        await rig.record(bot_body(accounts=accounts))
        await rig.session()
        assert await bridge.targets(rig.context) == [ALICE]
        delivery = guest(rig, monkeypatch)
        await rig.state(MAIN, "stopped")
        rig.bot.updates = [message(1, "first", user=USER, chat=USER)]
        rig.bot.updates += [message(n, f"second {n}", user=SECOND, chat=SECOND) for n in (2, 3)]
        for _ in range(2):
            assert await poll(rig) == bridge.IDLE_S
        expected = [(USER, page(texts.NOT_RUNNING)), (SECOND, page(texts.NOT_RUNNING)), (SECOND, texts.KEPT)]
        assert rig.bot.sent == expected
        await rig.state(MAIN, "idle")
        await rig.rows("UPDATE runner.orchestrator SET state = 'ended' WHERE session_id = %s RETURNING state", MAIN)
        for _ in range(2):
            assert await poll(rig) == bridge.IDLE_S
        expected += [(chat, page(texts.NOT_CONNECTED)) for chat in (USER, SECOND)]
        assert rig.bot.sent == expected
        await rig.rows("DELETE FROM runner.telegram_update WHERE update_id = 1 RETURNING 1")
        rig.bot.updates = rig.bot.updates[1:]
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.sent == expected
        assert delivery.env.handed == []

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize("again", [False, True], ids=["resumed", "not_running_again"])
def test_another_chat_gets_only_the_reason_that_holds_now(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, again: bool
) -> None:
    """The first message was told an earlier reason. A second linked account that writes now gets the reason of this
    pass, or only "kept" when the message just waits for the session's resume."""

    async def body(rig: Rig) -> None:
        accounts = [{"user_id": who, "chat_id": who, "linked_at": LINKED_AT} for who in (USER, SECOND)]
        await rig.record(bot_body(accounts=accounts))
        await rig.session()
        assert await bridge.targets(rig.context) == [ALICE]
        delivery = guest(rig, monkeypatch)
        await rig.state(MAIN, "stopped")
        rig.bot.updates = [message(1, "first", user=USER, chat=USER)]
        assert await poll(rig) == bridge.IDLE_S
        expected = [(USER, page(texts.NOT_RUNNING))]
        if again:
            await rig.state(MAIN, "idle")
            await rig.rows("UPDATE runner.orchestrator SET state = 'ended' WHERE session_id = %s RETURNING state", MAIN)
            assert await poll(rig) == bridge.IDLE_S
            expected.append((USER, page(texts.NOT_CONNECTED)))
            await rig.state(MAIN, "stopped")
        else:
            await rig.state(MAIN, "suspended")
        assert rig.bot.sent == expected
        rig.bot.updates.append(message(2, "second", user=SECOND, chat=SECOND))
        for _ in range(2):
            await poll(rig)
        assert rig.bot.sent == [*expected, (SECOND, page(texts.NOT_RUNNING) if again else texts.KEPT)]
        assert delivery.env.handed == []

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize("code", [429, 401])
def test_another_chat_whose_reason_was_refused_is_told_later_that_its_message_is_kept(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    """Telegram refuses the reason for the second account, and at the next pass there is none any more: the chat still
    gets the "kept" text."""

    async def body(rig: Rig) -> None:
        accounts = [{"user_id": who, "chat_id": who, "linked_at": LINKED_AT} for who in (USER, SECOND)]
        await rig.record(bot_body(accounts=accounts))
        await rig.session()
        assert await bridge.targets(rig.context) == [ALICE]
        guest(rig, monkeypatch)
        await rig.state(MAIN, "stopped")
        rig.bot.updates = [message(1, "first", user=USER, chat=USER)]
        await poll(rig)
        rig.bot.updates.append(message(2, "second", user=SECOND, chat=SECOND))
        rig.bot.scripted["sendMessage"] = [refusal(code, retry_after=3 if code == 429 else None)]
        await poll(rig)
        assert rig.bot.sent == [(USER, page(texts.NOT_RUNNING))]
        assert await told(rig, 2) == set()
        if code == 401:  # the bot waits for a new token
            assert await rig.rows("SELECT state FROM runner.telegram_poll") == [("token_revoked",)]
            return
        rig.env.clock.now += bridge.IDLE_S
        await rig.state(MAIN, "suspended")
        await poll(rig)
        assert rig.bot.sent == [(USER, page(texts.NOT_RUNNING)), (SECOND, texts.KEPT)]

    run(store_dsn, monkeypatch, body)


def test_a_paused_session_is_not_woken_for_a_revoked_orchestrator(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        await rig.state(MAIN, "suspended")
        await rig.rows("UPDATE runner.orchestrator SET state = 'ended' WHERE session_id = %s RETURNING state", MAIN)
        rig.bot.updates = [message(1, "still there?")]
        for _ in range(3):
            assert await poll(rig) == bridge.IDLE_S
        assert (delivery.resumed, delivery.env.handed) == ([], [])
        assert rig.bot.sent == [(CHAT, page(texts.NOT_CONNECTED))]

    run(store_dsn, monkeypatch, body)


def test_a_pause_for_missing_credit_is_told_with_its_reason_and_link(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The organization's credit is used up: the reason at once, once, with the link of the page "Billing"; the session
    is not resumed, and the kept message wakes it once there is credit again."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        delivery.env.device_kind = "platform"
        credit = {"exhausted": True}
        delivery.env.desired = {"billing": {"api": 1, "active": True, "orgs": {ORG: credit}}}
        await rig.state(MAIN, "suspended")
        rig.bot.updates = [message(1, "still there?")]
        for _ in range(3):
            assert await poll(rig) == bridge.IDLE_S
        assert (delivery.resumed, delivery.env.handed) == ([], [])
        told = [(CHAT, page(texts.NO_CREDIT))]
        assert rig.bot.sent == told
        assert "reason=credit_exhausted" in rig.env.log()
        rig.bot.updates.append(message(2, "/status"))
        assert await poll(rig) == bridge.IDLE_S
        told.append((CHAT, page(texts.NO_CREDIT)))
        assert rig.bot.sent == told
        credit["exhausted"] = False
        await poll(rig)
        assert delivery.resumed == [MAIN]
        await rig.state(MAIN, "idle")
        await poll(rig)
        assert delivery.env.handed == [(MAIN, "still there?")]
        assert rig.bot.sent == told

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize("texts_first", [1, UPDATE_LIMIT - 1])
def test_the_last_kept_message_is_told_also_when_something_else_ends_a_full_answer(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, texts_first: int
) -> None:
    """The full answer ends with updates the bridge answers itself: the last message kept before them is told, once,
    that later ones get no word; after a `429` for that text it goes at a later pass."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        await rig.state(MAIN, "stopped")
        rig.bot.updates = [message(n, f"text {n}") for n in range(1, texts_first + 1)]
        assert await poll(rig) == bridge.IDLE_S  # not full yet: no word about later ones
        expected = [(CHAT, page(texts.NOT_RUNNING)), *[(CHAT, texts.KEPT)] * (texts_first - 1)]
        assert rig.bot.sent == expected
        stickers = range(texts_first + 1, UPDATE_LIMIT + 1)
        rig.bot.updates += [message(n, None, extra={"sticker": {"file_id": "s"}}) for n in stickers]
        rig.bot.updates.append(message(UPDATE_LIMIT + 1, "not seen yet"))
        assert await poll(rig) == bridge.IDLE_S
        expected += [*[(CHAT, texts.TEXT_ONLY)] * len(stickers), (CHAT, texts.KEPT_LAST)]
        assert rig.bot.sent == expected
        assert [reply and reply["message_id"] for reply in rig.bot.replies[-1:]] == [texts_first]
        assert "kept_last" in await told(rig, texts_first)
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.sent == expected
        if texts_first > 1:
            forget = "UPDATE runner.telegram_update SET told = '{kept}' WHERE update_id = %s RETURNING 1"
            await rig.rows(forget, texts_first)
            rig.bot.scripted["sendMessage"] = [refusal(429, retry_after=3)]
            await poll(rig)
            assert "kept_last" not in await told(rig, texts_first)
            assert rig.bot.sent == expected
            rig.env.clock.now += bridge.IDLE_S
            await poll(rig)
            assert rig.bot.sent == [*expected, (CHAT, texts.KEPT_LAST)]
        await rig.state(MAIN, "idle")
        for _ in range(2):
            assert await poll(rig) == 0.0
        assert delivery.env.handed[-1] == (MAIN, "not seen yet")
        assert len(delivery.env.handed) == texts_first + 1

    run(store_dsn, monkeypatch, body)


def test_a_message_too_old_for_telegram_is_given_up_with_a_text(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bound is the message's age: kept until `KEPT_MAX_S`, then told that it was not passed on, with the page's
    link; the messages behind it end by their own age. An update without a date ends by the time it was kept."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        await rig.state(MAIN, "failed")
        rig.bot.updates = [message(1, "old")]
        age(rig, inbound.KEPT_MAX_S - 1)
        assert await poll(rig) == bridge.IDLE_S
        assert await states(rig) == {1: store.HELD}
        young = message(2, "young")
        young["message"]["date"] += 3600
        rig.bot.updates.append(young)
        age(rig, inbound.KEPT_MAX_S)
        assert await poll(rig) == bridge.IDLE_S
        assert await states(rig) == {1: store.ANSWERED, 2: store.HELD}
        expected = [texts.NOT_RUNNING, texts.NOT_KEPT, texts.NOT_RUNNING]
        assert rig.bot.sent == [(CHAT, page(text)) for text in expected]
        assert delivery.env.handed == []
        await rig.state(MAIN, "idle")
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, "young")]
        for kept, old in ((None, False), (inbound.KEPT_MAX_S - 1, False), (inbound.KEPT_MAX_S, True)):
            item: object = SimpleNamespace(context=rig.context, date=None, kept=kept)
            assert inbound._too_old(item) is old  # type: ignore[arg-type]

    run(store_dsn, monkeypatch, body)


def test_what_the_bridge_answers_itself_does_not_wait_behind_a_kept_message(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`/help`, `/status`, a sticker and a stranger behind a kept message are settled at once and only once; the text
    between them is kept, and handed over after the first one."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        await rig.state(MAIN, "stopped")
        rig.bot.updates = [
            message(1, "first"),
            message(2, "/help"),
            message(3, "/status"),
            message(4, None, extra={"sticker": {"file_id": "s"}}),
            message(5, "a stranger", user=9999, chat=9999),
            message(6, "second"),
        ]
        for _ in range(2):
            assert await poll(rig) == bridge.IDLE_S
        not_running = page(texts.NOT_RUNNING)
        expected = [not_running, texts.HELP, not_running, texts.TEXT_ONLY, texts.KEPT]
        assert rig.bot.sent == [(CHAT, text) for text in expected]
        assert (await states(rig))[5] == store.REFUSED
        await rig.state(MAIN, "idle")
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, "first"), (MAIN, "second")]
        assert len(rig.bot.sent) == len(expected)

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize("refused", [429, 401])
def test_a_text_telegram_did_not_take_is_told_later(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, refused: int
) -> None:
    """A `429` or a refused token for the "kept" text: the message is kept all the same and its text is not recorded as
    told; after the pause it goes once."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        await rig.state(MAIN, "stopped")
        rig.bot.updates = [message(1, "hello?")]
        rig.bot.scripted["sendMessage"] = [refusal(refused, retry_after=3 if refused == 429 else None)]
        assert await poll(rig) == bridge.IDLE_S
        assert await states(rig) == {1: store.HELD}
        assert await told(rig, 1) == set()
        assert rig.bot.sent == []
        if refused == 401:
            assert await rig.rows("SELECT state FROM runner.telegram_poll") == [("token_revoked",)]
            return
        rig.env.clock.now += bridge.IDLE_S
        for _ in range(2):
            assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.sent == [(CHAT, page(texts.NOT_RUNNING))]
        assert await told(rig, 1) == {"not_running"}

    run(store_dsn, monkeypatch, body)


def test_a_kept_voice_message_is_downloaded_ever_more_rarely(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A voice message kept for ten minutes is not downloaded again before about as long; it is then handed over once
    the guest takes it."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        monkeypatch.setattr(inbound, "MAX_HOLDS", 1)
        busy = GuestRefused("orchestrator", 409, "state_conflict", cause="orchestrator_starting")
        delivery.env.failures = [busy, busy]
        rig.bot.files["v1"] = b"OggS"
        found = {"file_id": "v1", "file_unique_id": "u-v1", "duration": 3, "mime_type": "audio/ogg"}
        rig.bot.updates = [message(1, None, extra={"voice": found})]
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.sent == [(CHAT, texts.KEPT)]
        await rig.rows("UPDATE runner.telegram_update SET kept_at = kept_at - interval '10 minutes' RETURNING state")
        rig.env.clock.now += inbound.VOICE_HOLD_S
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.calls.count("download") == 2
        for _ in range(19):  # 570 seconds
            rig.env.clock.now += bridge.IDLE_S
            assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.calls.count("download") == 2
        rig.env.clock.now += inbound.VOICE_HOLD_MAX_S - 570
        assert await poll(rig) == 0.0
        assert rig.bot.calls.count("download") == len(delivery.env.voices) == 3
        assert await states(rig) == {1: store.ACCEPTED}
        assert rig.bot.sent == [(CHAT, texts.KEPT)]

    run(store_dsn, monkeypatch, body)
