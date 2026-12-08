"""ADR-706 I11, inbound: every update kind, who may write, the hand-over to the orchestrator and its outcomes.

The poller runs for real (`bridge.poll_once`) against the Bot API double through the runner's own Telegram client, the
owner's record is sealed under the owner's `CK` and read from the credential hub, the store is a real PostgreSQL; the
guest is the delivery's double (`support.guest`), as the modes suites have it.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.sync.backoff import Backoff
from agent_runner.telegram import bridge, inbound, store, texts
from agent_runner.telegram.bot import Account, Bot

from ..credentials.kit import ALICE
from .support import (
    CHAT,
    EVENT,
    MAIN,
    TOKEN,
    USER,
    Rig,
    bot_body,
    guest,
    message,
    refusal,
    run,
)


async def poll(rig: Rig, checked: dict[str, int] | None = None) -> float:
    return await bridge.poll_once(rig.context, ALICE, Backoff(random=lambda: 0.5), {} if checked is None else checked)


async def ready(rig: Rig, **session: Any) -> None:
    """The owner's record, the hosted orchestrator's session and the bridge's row of the owner."""
    await rig.record()
    await rig.session(**session)
    assert await bridge.targets(rig.context) == [ALICE]


async def row(rig: Rig) -> store.Poll:
    async with rig.env.pool.connection() as conn:
        found = await store.poll(conn, ALICE)
    assert found is not None
    return found


async def updates(rig: Rig) -> dict[int, tuple[str, int, str | None]]:
    rows = await rig.rows("SELECT update_id, state, attempts, event_id::text FROM runner.telegram_update")
    return {int(r[0]): (str(r[1]), int(r[2]), r[3]) for r in rows}


def media(update_id: int, field: str) -> dict[str, Any]:
    return message(update_id, None, extra={field: {"file_id": "fake-file", "file_unique_id": "fake"}})


def test_every_update_kind(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a linked account's own text in its private chat reaches the orchestrator; an authorized message of another
    kind - a forwarded one too (`forward_origin`: another person wrote it) - gets the fixed text-only answer; everybody
    and everything else gets no answer and is counted `refused`."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [
            media(1, "voice"),
            media(2, "audio"),
            media(3, "photo"),
            media(4, "document"),
            media(5, "sticker"),
            media(6, "video"),
            message(7, "changed", kind="edited_message"),
            message(8, " \n "),
            message(9, "news", user=None, chat=-100, chat_type="channel", kind="channel_post"),
            message(10, "hi all", chat=-200, chat_type="group"),
            message(11, "hi all", chat=-300, chat_type="supergroup"),
            message(12, "no sender", user=None),
            message(13, "a bot", is_bot=True),
            message(14, "who knows", is_bot=None),
            message(15, "a stranger", user=9999, chat=9999),
            message(16, "changed", user=9999, chat=9999, kind="edited_message"),
            message(17, "linked, other chat", chat=7777),
            message(18, "odd sender", extra={"from": {"id": "5001", "is_bot": False}}),
            {"update_id": 19, "callback_query": {"id": "1", "from": {"id": USER, "is_bot": False}}},
            message(20, "hello orchestrator"),
            message(21, "a text of someone else", extra={"forward_origin": {"type": "hidden_user", "date": 1}}),
        ]
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(CHAT, texts.TEXT_ONLY)] * 9
        assert delivery.env.handed == [(MAIN, "hello orchestrator")]
        found = await updates(rig)
        assert {u for u, (state, _a, _e) in found.items() if state == store.ANSWERED} == {*range(1, 9), 21}
        assert {u for u, (state, _a, _e) in found.items() if state == store.REFUSED} == set(range(9, 20))
        assert found[20] == (store.ACCEPTED, 0, EVENT)
        current = await row(rig)
        assert (current.update_offset, current.state, current.refused, current.blocked) == (22, "ok", 11, 0)
        # right after the batch `getUpdates(22, 0)` confirmed the offset at Telegram, which forgets every update below
        # it; the next long poll asks from there, and the store forgets the settled rows
        assert rig.bot.offsets == [0, 22]
        assert rig.bot.updates == []
        assert await poll(rig) == 0.0
        assert rig.bot.offsets == [0, 22, 22]
        assert await updates(rig) == {}
        assert delivery.env.handed == [(MAIN, "hello orchestrator")]

    run(store_dsn, monkeypatch, body)


def test_a_guest_without_the_telegram_route_gets_no_text(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A running orchestrator on a golden from before the guest change `ADR-706` (the real check: a VM the store does
    not know counts as an older guest) gets no Telegram text: the update is kept, nothing is handed over."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch, current=None)
        rig.bot.updates = [message(1, "for an older guest")]
        assert await poll(rig) == bridge.HOLD_S
        assert delivery.env.handed == []
        assert (await updates(rig))[1][:2] == (store.HELD, 1)
        assert rig.bot.sent == []

    run(store_dsn, monkeypatch, body)


def test_a_removed_account_gets_nothing(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A record version without the account: its texts are refused like a stranger's and nothing is answered."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        await rig.record(bot_body(accounts=[]), version=2)
        rig.bot.updates = [message(1, "still there?"), media(2, "voice")]
        assert await poll(rig) == 0.0
        assert rig.bot.sent == []
        assert delivery.env.handed == []
        assert (await row(rig)).refused == 2

    run(store_dsn, monkeypatch, body)


def test_duplicates_create_one_prompt(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The same update delivered twice - in one answer, or again after the daemon stopped before it confirmed the
    offset - becomes one prompt."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [message(1, "once"), message(1, "once")]
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, "once")]
        # accepted, but the offset was not stored before the daemon stopped: Telegram delivers it again
        async with rig.env.pool.connection() as conn:
            await store.mark(conn, ALICE, 2, store.ACCEPTED, event_id=EVENT)
        rig.bot.updates = [message(2, "twice?")]
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, "once")]
        assert (await row(rig)).update_offset == 3

    run(store_dsn, monkeypatch, body)


def test_the_offset_is_confirmed_only_after_acceptance(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """`state_conflict` or `not_found` keep the update and stop the batch: its offset and the later ones wait; it is
    offered again until the orchestrator takes it, at most `MAX_HOLDS` passes, then the fixed "not delivered" text."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        delivery.env.failures = [
            GuestRefused("orchestrator", 409, "state_conflict"),
            GuestRefused("orchestrator", 404, "not_found"),
        ]
        rig.bot.updates = [message(1, "first"), message(2, "second")]
        assert await poll(rig) == bridge.HOLD_S
        assert (await row(rig)).update_offset == 0
        assert (await updates(rig))[1] == (store.HELD, 1, None)
        assert await poll(rig) == bridge.HOLD_S
        assert (await updates(rig))[1] == (store.HELD, 2, None)
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, "first")] * 3 + [(MAIN, "second")]
        assert (await row(rig)).update_offset == 3
        assert rig.bot.sent == []
        # the bound: the last pass of a kept update answers "not delivered" and moves on
        delivery.env.failures = [GuestRefused("orchestrator", 409, "state_conflict")]
        rig.bot.updates = [message(3, "late")]
        async with rig.env.pool.connection() as conn:
            for _ in range(inbound.MAX_HOLDS - 1):
                await store.mark(conn, ALICE, 3, store.HELD)
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(CHAT, texts.NOT_DELIVERED)]
        assert (await updates(rig))[3][0] == store.ANSWERED

    run(store_dsn, monkeypatch, body)


def test_not_orchestrator_gets_the_not_running_text_at_once(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """`409 state_conflict` with the cause `not_orchestrator` (the hub names no running hosted orchestrator for the
    session) settles the update with the fixed "not running" text at once and the batch goes on; a `state_conflict`
    with another cause is still kept."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        delivery.env.failures = [
            GuestRefused("orchestrator", 409, "state_conflict", cause="not_orchestrator"),
            GuestRefused("orchestrator", 409, "state_conflict", cause="other_cause"),
        ]
        rig.bot.updates = [message(1, "first"), message(2, "second")]
        assert await poll(rig) == bridge.HOLD_S
        assert rig.bot.sent == [(CHAT, texts.NOT_RUNNING)]
        found = await updates(rig)
        assert found[1][0] == store.ANSWERED
        assert found[2] == (store.HELD, 1, None)
        assert (await row(rig)).update_offset == 2
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, "first"), (MAIN, "second"), (MAIN, "second")]
        assert (await updates(rig))[2] == (store.ACCEPTED, 1, EVENT)
        assert (await row(rig)).update_offset == 3
        assert rig.bot.sent == [(CHAT, texts.NOT_RUNNING)]

    run(store_dsn, monkeypatch, body)


def test_an_uncertain_outcome_is_never_sent_again(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A timeout, an unreachable guest, `unavailable` or any error nobody can tell: stored `uncertain`, the fixed "may
    not have arrived" text, the offset confirmed; the text is not handed over a second time. `request_invalid`: nothing
    was sent and never will be - "not delivered"."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        delivery.env.failures = [
            GuestUnreachable("orchestrator"),
            GuestRefused("orchestrator", 503, "unavailable"),
            RunnerError("guest_protocol", "orchestrator"),
            ValueError("odd"),
            GuestRefused("orchestrator", 400, "request_invalid"),
        ]
        rig.bot.updates = [message(n, f"text {n}") for n in range(1, 6)]
        assert await poll(rig) == 0.0
        assert [text for _sid, text in delivery.env.handed] == [f"text {n}" for n in range(1, 6)]
        assert rig.bot.sent == [(CHAT, texts.MAY_NOT_HAVE_ARRIVED)] * 4 + [(CHAT, texts.NOT_DELIVERED)]
        found = await updates(rig)
        assert [found[n][0] for n in range(1, 6)] == [store.UNCERTAIN] * 4 + [store.ANSWERED]
        assert "deliver_error owner=" in rig.env.log()
        assert "error=ValueError" in rig.env.log()
        assert (await row(rig)).update_offset == 6

    run(store_dsn, monkeypatch, body)


def test_a_hand_over_cut_by_a_stop_is_uncertain(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """An update found `delivering` was handed to the guest before the daemon stopped: `uncertain`, the fixed text, no
    second hand-over; an account removed meanwhile gets no text."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        async with rig.env.pool.connection() as conn:
            await store.mark(conn, ALICE, 1, store.DELIVERING)
            await store.mark(conn, ALICE, 2, store.DELIVERING)
        rig.bot.updates = [message(1, "cut"), message(2, "cut", user=9999, chat=9999)]
        assert await poll(rig) == 0.0
        assert delivery.env.handed == []
        assert rig.bot.sent == [(CHAT, texts.MAY_NOT_HAVE_ARRIVED)]
        found = await updates(rig)
        assert (found[1][0], found[2][0]) == (store.UNCERTAIN, store.UNCERTAIN)
        assert "uncertain owner=" in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_a_paused_orchestrator_is_resumed_and_a_starting_one_awaited(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Paused: resumed by the existing path and the update kept until it runs. Starting, resuming, without a running
    VM or before the delivery exists: kept."""

    async def body(rig: Rig) -> None:
        await ready(rig, state="suspended")
        delivery = guest(rig, monkeypatch, resumed_state="resuming")
        rig.bot.updates = [message(1, "wake up")]
        assert await poll(rig) == bridge.HOLD_S
        assert delivery.resumed == [MAIN]
        assert "resume owner=" in rig.env.log()
        assert "outcome=resumed" in rig.env.log()
        assert await poll(rig) == bridge.HOLD_S  # resuming: kept, not resumed twice
        assert delivery.resumed == [MAIN]
        await rig.state(MAIN, "idle")
        guest(rig, monkeypatch, vm=False)
        assert await poll(rig) == bridge.HOLD_S
        monkeypatch.setattr(inbound, "deliverer_for", lambda _context: None)
        assert await poll(rig) == bridge.HOLD_S
        delivery = guest(rig, monkeypatch)
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, "wake up")]
        assert (await updates(rig))[1][:2] == (store.ACCEPTED, 4)

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize("ended", ["stopped", "failed", "stopping", "unclaimed", "unknown"])
def test_an_ended_orchestrator_gets_the_fixed_text_and_nothing_starts(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, ended: str
) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig, claimed=ended != "unclaimed")
        delivery = guest(rig, monkeypatch)
        if ended == "unknown":
            await rig.rows("DELETE FROM runner.session WHERE id = %s RETURNING id", MAIN)
        elif ended != "unclaimed":
            await rig.state(MAIN, ended)
        rig.bot.updates = [message(1, "are you there?")]
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(CHAT, texts.NOT_RUNNING)]
        assert delivery.env.handed == []
        assert delivery.resumed == []
        assert (await updates(rig))[1][0] == store.ANSWERED

    run(store_dsn, monkeypatch, body)


def test_fixed_texts_to_a_blocked_chat_and_a_revoked_token(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A fixed text is best effort: a `403` counts a blocked chat, a `429` is logged; a `401` stops the bridge
    (`token_revoked`) until the record changes."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        rig.bot.scripted["sendMessage"] = [refusal(403, "Forbidden: bot was blocked"), refusal(429, retry_after=3)]
        rig.bot.updates = [media(1, "voice"), media(2, "photo")]
        assert await poll(rig) == 0.0
        assert (await row(rig)).blocked == 1
        assert "fixed_text_failed owner=" in rig.env.log()
        assert "kind=rate_limited" in rig.env.log()
        rig.bot.scripted["sendMessage"] = [refusal(401, "Unauthorized")]
        rig.bot.updates = [media(3, "voice")]
        assert await poll(rig) == bridge.IDLE_S
        assert (await row(rig)).state == "token_revoked"
        calls = len(rig.bot.calls)
        assert await poll(rig) == bridge.IDLE_S  # nothing is polled until the record changes
        assert len(rig.bot.calls) == calls
        await rig.record(version=2)
        assert await poll(rig) == 0.0
        assert (await row(rig)).state == "ok"
        assert TOKEN not in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_an_answer_without_an_event_id_is_accepted_without_one() -> None:
    assert inbound._event_id({"event_id": "not-a-uuid"}) is None
    assert inbound._event_id({"event_id": 7}) is None
    assert inbound._event_id(None) is None
    assert inbound._event_id({"event_id": EVENT.upper()}) == EVENT


def test_classify_reads_only_the_documented_fields() -> None:
    accounts = (Account(USER, CHAT, "2026-11-21T12:00:00.000Z"),)
    linked = Bot(version=1, bot_id=1, accounts=accounts, username="fake_test_bot")
    assert inbound.classify({"update_id": 1}, linked).action == inbound.REFUSE
    assert inbound.classify(message(1, "/start"), linked).action == inbound.START
    assert inbound.classify(message(1, "/start@fake_test_bot ABCD2345"), linked).action == inbound.START
    assert inbound.classify(message(1, "/start@FAKE_Test_Bot ABCD2345"), linked).action == inbound.START
    # addressed to another bot, or to any bot while the record names no username: text like any other
    assert inbound.classify(message(1, "/start@other_test_bot ABCD2345"), linked).action == inbound.PROMPT
    nameless = Bot(version=1, bot_id=1, accounts=accounts)
    assert inbound.classify(message(1, "/start@fake_test_bot ABCD2345"), nameless).action == inbound.PROMPT
    assert inbound.classify(message(1, "/start ABCD2345"), nameless).action == inbound.START
    stranger = message(1, "/start@other_test_bot ABCD2345", user=9999, chat=9999)
    assert inbound.classify(stranger, linked).action == inbound.REFUSE
    assert inbound.classify(message(1, "   "), linked).action == inbound.TEXT_ONLY
    assert inbound.classify(message(1, "/started"), linked).action == inbound.PROMPT
    assert inbound.classify(message(1, "/start", kind="edited_message"), linked).action == inbound.TEXT_ONLY
    assert inbound.classify(message(1, "x", extra={"chat": "private"}), linked).action == inbound.REFUSE
    assert inbound.classify(message(1, "hi", user=9999, chat=9999), linked).action == inbound.REFUSE
