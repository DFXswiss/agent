"""ADR-706 section 4, inbound: every update kind, who may write, the hand-over to the orchestrator and its outcomes.

The poller runs for real (`bridge.poll_once`) against the Bot API double through the runner's own Telegram client, the
owner's record is sealed under the owner's `CK` and read from the credential hub, the store is a real PostgreSQL; the
guest is the delivery's double (`support.guest`), as the modes suites have it.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest

from agent_runner.billing import pause
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.orchestrator import store as orchestrator_store
from agent_runner.sessions import records
from agent_runner.sync.backoff import Backoff
from agent_runner.telegram import bot, bridge, inbound, store, texts
from agent_runner.telegram.bot import Account, Bot

from ..credentials.kit import ALICE
from .support import (
    BOT_ID,
    CHAT,
    EVENT,
    MAIN,
    NEWER,
    TOKEN,
    USER,
    Rig,
    age,
    bot_body,
    bot_of,
    connection,
    guest,
    message,
    page,
    pairing_of,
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
    """An update with a message of the linked account that carries `field` as Telegram sends it (a photo as the list of
    its sizes)."""
    found: Any = {"file_id": "fake-file", "file_unique_id": "fake"}
    return message(update_id, None, extra={field: [found] if field == "photo" else found})


def test_every_update_kind(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a linked account's own text in its private chat reaches the orchestrator (its voice messages too, ADR-835,
    `test_voice`; a voice of another form - no `duration` - is no voice message); a document, a photo or an audio file
    gets, from a guest without the change `ADR-908`, the fixed text that files are not accepted yet (a guest with it
    gets the file, `test_files`); an authorized message of another kind gets the fixed text-only answer; everybody and
    everything else gets no answer and is counted `refused`. (A forwarded message is a prompt of its own kind since
    ADR-911: `test_forwarded`.)"""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch, files=False)
        # a server that sends what it was not asked for (more than `limit`, a kind outside `allowed_updates`): the
        # bridge's own checks
        rig.bot.strict = False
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
        ]
        assert await poll(rig) == 0.0
        files = [(CHAT, texts.FILES_NOT_YET)] * 3  # the audio, the photo and the document
        assert rig.bot.sent == [(CHAT, texts.TEXT_ONLY), *files] + [(CHAT, texts.TEXT_ONLY)] * 4
        assert delivery.env.handed == [(MAIN, "hello orchestrator")]
        assert delivery.env.voices == []
        found = await updates(rig)
        assert {u for u, (state, _a, _e) in found.items() if state == store.ANSWERED} == set(range(1, 9))
        assert {u for u, (state, _a, _e) in found.items() if state == store.REFUSED} == set(range(9, 20))
        assert found[20] == (store.ACCEPTED, 0, EVENT)
        current = await row(rig)
        assert (current.update_offset, current.state, current.refused, current.blocked) == (21, "ok", 11, 0)
        # right after the batch `getUpdates(21, 0)` confirmed the offset at Telegram, which forgets every update below
        # it; the next long poll asks from there, and the store forgets the settled rows
        assert rig.bot.offsets == [0, 21]
        assert rig.bot.updates == []
        assert await poll(rig) == 0.0
        assert rig.bot.offsets == [0, 21, 21]
        assert await updates(rig) == {}
        assert delivery.env.handed == [(MAIN, "hello orchestrator")]

    run(store_dsn, monkeypatch, body)


def test_only_a_prompt_derives_its_event_id(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The HMAC of `prompt_id` is derived only for an update handed over as a prompt, never for a text-only answer or a
    stranger's update."""
    derived: list[int] = []
    real = inbound.prompt_id

    def counting(found: Any, update: Any, date: int | None = None) -> str:
        derived.append(int(update["update_id"]))
        return real(found, update, date)

    monkeypatch.setattr(inbound, "prompt_id", counting)

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [media(1, "voice"), message(2, "a stranger", user=9999, chat=9999), message(3, "hello")]
        assert await poll(rig) == 0.0
        assert derived == [3]
        assert delivery.env.handed == [(MAIN, "hello")]

    run(store_dsn, monkeypatch, body)


def test_a_revoked_token_on_a_fixed_text_keeps_the_update(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Telegram refuses the token (`401`) for the fixed text of an update: nothing was delivered, so the update is kept
    (`held`, its offset not confirmed) instead of settled without its text, and the owner is `token_revoked`."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        rig.bot.updates = [media(1, "voice")]
        rig.bot.scripted["sendMessage"] = [refusal(401, "Unauthorized")]
        assert await poll(rig) == bridge.IDLE_S
        current = await row(rig)
        assert (current.state, current.update_offset) == ("token_revoked", 0)
        assert (await updates(rig))[1][:2] == (store.HELD, 1)
        assert rig.bot.sent == []

    run(store_dsn, monkeypatch, body)


def test_a_service_message_in_a_linked_chat_gets_no_answer(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A service message in a linked account's private chat (a message pinned, the auto-delete timer changed): nobody
    wrote it, so it is settled without an answer and not counted `refused` - no text-only reply; a stranger's is still
    refused."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        pinned = {"message_id": 1, "date": 1795000000, "chat": {"id": CHAT, "type": "private"}, "text": "pinned"}
        rig.bot.updates = [
            message(1, None, extra={"pinned_message": pinned}),
            message(2, None, extra={"message_auto_delete_timer_changed": {"message_auto_delete_time": 86400}}),
            message(3, None, user=9999, chat=9999, extra={"pinned_message": pinned}),
        ]
        assert await poll(rig) == 0.0
        assert rig.bot.sent == []
        assert delivery.env.handed == []
        found = await updates(rig)
        assert {u: state for u, (state, _a, _e) in found.items()} == {
            1: store.ANSWERED,
            2: store.ANSWERED,
            3: store.REFUSED,
        }
        assert (await row(rig)).refused == 1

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
        rig.bot.updates = [message(1, "still there?"), media(2, "sticker")]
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
    offered again until the orchestrator takes it; after `MAX_HOLDS` silent passes its chat is told that it is kept."""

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
        assert (await updates(rig))[1] == (store.HELD, 1, inbound.prompt_id(bot_of(), message(1, "x")))
        assert await poll(rig) == bridge.HOLD_S
        assert (await updates(rig))[1] == (store.HELD, 2, inbound.prompt_id(bot_of(), message(1, "x")))
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, "first")] * 3 + [(MAIN, "second")]
        assert (await row(rig)).update_offset == 3
        assert rig.bot.sent == []
        # the last silent pass tells the chat once that the message is kept; the next one hands it over
        delivery.env.failures = [GuestRefused("orchestrator", 409, "state_conflict")]
        rig.bot.updates = [message(3, "late")]
        async with rig.env.pool.connection() as conn:
            for _ in range(inbound.MAX_HOLDS - 1):
                await store.mark(conn, ALICE, 3, store.HELD)
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.sent == [(CHAT, texts.KEPT)]
        assert (await updates(rig))[3][0] == store.HELD
        assert await poll(rig) == 0.0
        assert delivery.env.handed[-2:] == [(MAIN, "late")] * 2
        assert (await updates(rig))[3][0] == store.ACCEPTED
        assert rig.bot.sent == [(CHAT, texts.KEPT)]

    run(store_dsn, monkeypatch, body)


def test_not_orchestrator_gets_the_not_running_text_at_once(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """`409 state_conflict` with the cause `not_orchestrator` (the hub names no running hosted orchestrator for the
    session) keeps the update with the fixed "not running" text at once, and the message behind it with it, told with
    the same text only once; both are handed over in order once the hub names one."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        delivery.env.failures = [GuestRefused("orchestrator", 409, "state_conflict", cause="not_orchestrator")]
        rig.bot.updates = [message(1, "first"), message(2, "second")]
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.sent == [(CHAT, page(texts.NOT_RUNNING)), (CHAT, texts.KEPT)]
        assert rig.bot.replies[0] == {"message_id": 1, "allow_sending_without_reply": True}
        kept = f"kept owner={ALICE} update_id=1 session_id={MAIN}"
        assert f"{kept} reason=guest_state_conflict_not_orchestrator" in rig.env.log()
        found = await updates(rig)
        assert (found[1][0], found[2]) == (store.HELD, (store.HELD, 0, None))
        assert (await row(rig)).update_offset == 0
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, "first"), (MAIN, "first"), (MAIN, "second")]
        assert (await updates(rig))[2] == (store.ACCEPTED, 0, EVENT)
        assert (await row(rig)).update_offset == 3
        assert len(rig.bot.sent) == 2

    run(store_dsn, monkeypatch, body)


def test_an_unknown_outcome_is_handed_over_again_with_the_same_id(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A timeout, an unreachable guest, `unavailable` or any error nobody can tell: the update is kept and handed over
    again at the next pass with the same event ID - a repeat the hub already holds is `prompt_taken` and settles it
    `accepted` with no text, so nothing arrives twice. After `MAX_HOLDS` passes of unknown outcomes: kept on, its chat
    told once. `request_invalid`: nothing was sent and never will be - "not delivered"."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [message(1, "text 1")]
        for failure in (
            GuestUnreachable("orchestrator"),
            GuestRefused("orchestrator", 503, "unavailable"),
            RunnerError("guest_protocol", "orchestrator"),
            ValueError("odd"),
        ):
            delivery.env.failures = [failure]
            assert await poll(rig) == bridge.HOLD_S
            assert (await updates(rig))[1][0] == store.HELD
        assert rig.bot.sent == []
        # the hub got the first hand-over after all: the repeat is `prompt_taken` - accepted, nothing sent
        delivery.env.failures = [GuestRefused("orchestrator", 409, "id_conflict", cause="prompt_taken")]
        assert await poll(rig) == 0.0
        found = await updates(rig)
        assert found[1] == (store.ACCEPTED, found[1][1], inbound.prompt_id(bot_of(), message(1, "x")))
        assert len(set(delivery.env.prompt_ids)) == 1  # every hand-over of the update carried the same ID
        assert rig.bot.sent == []
        assert "deliver_unknown owner=" in rig.env.log()
        held = f"held owner={ALICE} update_id=1 session_id={MAIN} attempt="
        for attempt, reason in ((1, "deliver_unknown"), (2, "guest_unavailable"), (3, "deliver_unknown")):
            assert f"{held}{attempt} reason={reason}\n" in rig.env.log()
        assert f"{held}4 reason=deliver_error\n" in rig.env.log()
        # unknown outcomes until `MAX_HOLDS`: kept, with `unknown` on its row
        monkeypatch.setattr(inbound, "MAX_HOLDS", 2)
        rig.bot.updates = [message(2, "text 2")]
        delivery.env.failures = [ValueError("odd"), GuestRefused("orchestrator", 503, "unavailable")]
        assert await poll(rig) == bridge.HOLD_S
        assert await poll(rig) == bridge.IDLE_S
        assert await rig.rows("SELECT state, unknown FROM runner.telegram_update WHERE update_id = 2") == [
            (store.HELD, True)
        ]
        assert rig.bot.sent == [(CHAT, texts.KEPT)]
        assert "error=ValueError" in rig.env.log()
        assert f"kept owner={ALICE} update_id=2 session_id={MAIN} reason=guest_unavailable" in rig.env.log()
        assert await poll(rig) == 0.0
        assert (await updates(rig))[2][0] == store.ACCEPTED
        # `request_invalid`: "not delivered" at once
        rig.bot.updates = [message(3, "text 3")]
        delivery.env.failures = [GuestRefused("orchestrator", 400, "request_invalid")]
        assert await poll(rig) == 0.0
        assert rig.bot.sent[-1] == (CHAT, texts.NOT_DELIVERED)
        assert (await row(rig)).update_offset == 4

    run(store_dsn, monkeypatch, body)


def test_an_unknown_outcome_never_ends_not_kept(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-706 section 4: once a hand-over had an unknown outcome, the update keeps it on its row (`unknown`), and
    holds for any other reason afterwards keep it so; once its age ends it, it is `uncertain` with "may not have
    arrived" - never "not passed on" for a text that may have arrived. The same for an update found `delivering`."""
    monkeypatch.setattr(inbound, "MAX_HOLDS", 3)

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [message(1, "maybe arrived")]
        delivery.env.failures = [
            GuestUnreachable("orchestrator"),
            GuestRefused("orchestrator", 409, "state_conflict"),
            GuestRefused("orchestrator", 409, "state_conflict"),
        ]
        assert await poll(rig) == bridge.HOLD_S
        assert await poll(rig) == bridge.HOLD_S
        assert await rig.rows("SELECT unknown FROM runner.telegram_update WHERE update_id = 1") == [(True,)]
        age(rig, inbound.KEPT_MAX_S)
        assert await poll(rig) == 0.0
        assert (await updates(rig))[1][0] == store.UNCERTAIN
        assert rig.bot.sent == [(CHAT, texts.MAY_NOT_HAVE_ARRIVED)]
        # found `delivering` after a stop, then kept until its age ends it: "may not have arrived" as well
        async with rig.env.pool.connection() as conn:
            await store.mark(conn, ALICE, 2, store.DELIVERING)
            await store.mark(conn, ALICE, 2, store.HELD)
            await store.mark(conn, ALICE, 2, store.HELD)
            await store.mark(conn, ALICE, 2, store.DELIVERING)
        rig.bot.updates = [message(2, "cut")]
        delivery.env.failures = [GuestRefused("orchestrator", 409, "state_conflict")]
        assert await poll(rig) == 0.0
        assert rig.bot.sent[-1] == (CHAT, texts.MAY_NOT_HAVE_ARRIVED)
        assert (await updates(rig))[2][0] == store.UNCERTAIN

    run(store_dsn, monkeypatch, body)


def test_a_new_token_of_the_same_bot_keeps_the_event_id(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-706 section 4: the event ID is stored with the first hand-over and reused. A hand-over with an unknown
    outcome, then a new token of the same bot (another HMAC key): the update is handed over again with the stored ID,
    so the hub's repeat check holds and no second prompt arrives."""
    new_token = f"{BOT_ID}:FAKE-new-token-not-real-0000000000000"

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [message(1, "maybe arrived")]
        delivery.env.failures = [GuestUnreachable("orchestrator")]
        assert await poll(rig) == bridge.HOLD_S
        first = inbound.prompt_id(bot_of(), message(1, "x"))
        assert await rig.rows("SELECT event_id::text FROM runner.telegram_update WHERE update_id = 1") == [(first,)]
        rig.telegram.bots[new_token] = rig.bot
        await rig.record(bot_body(token=new_token), version=2)
        assert inbound.prompt_id(bot_of(token=new_token), message(1, "x")) != first
        delivery.env.failures = [GuestRefused("orchestrator", 409, "id_conflict", cause="prompt_taken")]
        await poll(rig)
        assert delivery.env.prompt_ids == [first, first]
        assert (await updates(rig))[1] == (store.ACCEPTED, 1, first)

    run(store_dsn, monkeypatch, body)


def test_a_hand_over_cut_by_a_stop_is_handed_over_again(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """An update found `delivering` was handed to the guest before the daemon stopped: handed over again with the same
    event ID (the hub refuses a repeat as `prompt_taken`, so it arrives once); an account removed meanwhile settles it
    `uncertain` with no text."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        async with rig.env.pool.connection() as conn:
            await store.mark(conn, ALICE, 1, store.DELIVERING)
            await store.mark(conn, ALICE, 2, store.DELIVERING)
        rig.bot.updates = [message(1, "cut"), message(2, "cut", user=9999, chat=9999)]
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, "cut")]
        assert delivery.env.prompt_ids == [inbound.prompt_id(bot_of(), message(1, "cut"))]
        assert rig.bot.sent == []
        found = await updates(rig)
        assert (found[1][0], found[2][0]) == (store.ACCEPTED, store.UNCERTAIN)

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
        # resuming after a resume that went through (its agent is starting): kept, not resumed twice
        assert await poll(rig) == bridge.HOLD_S
        assert delivery.resumed == [MAIN]
        assert delivery.reasons == [records.TELEGRAM_WAKE]
        assert delivery.backoffs == []
        # its resumed agent is ready: the real journal rule makes the session `idle` (no prompt of the runner's queue
        # follows a resume for a Telegram text), so the text is handed over
        assert await rig.agent_ready(MAIN) == [("idle", None)]
        async with rig.env.pool.connection() as conn:
            now = await records.get(conn, MAIN)
        assert now is not None
        assert (now.state, now.resume_reason) == ("idle", records.TELEGRAM_WAKE)
        guest(rig, monkeypatch, vm=False)
        assert await poll(rig) == bridge.HOLD_S
        monkeypatch.setattr(inbound, "deliverer_for", lambda _context: None)
        assert await poll(rig) == bridge.HOLD_S
        delivery = guest(rig, monkeypatch)
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, "wake up")]
        assert (await updates(rig))[1][:2] == (store.ACCEPTED, 4)

    run(store_dsn, monkeypatch, body)


def test_a_resume_that_answers_retry_is_tried_again_after_its_backoff(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`prompts.resume` answers `retry` after the guest call (an unreachable guest) and leaves the session `resuming`
    with a failed attempt counted (`Resumer.attempts`): the bridge backs off as `prompts.deliver` does
    (`Deliverer.backoff`), resumes nothing while the backoff runs, and a later pass resumes the `resuming` session
    again; once a resume went through - also one of another path, which clears the count - it is not resumed again."""

    async def body(rig: Rig) -> None:
        await ready(rig, state="suspended")
        delivery = guest(rig, monkeypatch, outcome="retry", resumed_state="resuming")
        rig.bot.updates = [message(1, "wake up")]
        assert await poll(rig) == bridge.HOLD_S
        assert (delivery.resumed, delivery.backoffs) == ([MAIN], [MAIN])
        assert "outcome=retry" in rig.env.log()
        assert await poll(rig) == bridge.HOLD_S  # the backoff runs: nothing is resumed
        assert delivery.resumed == [MAIN]
        delivery.waiting.clear()  # the backoff ran out
        delivery.outcome = "resumed"
        assert await poll(rig) == bridge.HOLD_S  # `resuming`, left so by the bridge's own `retry`: resumed again
        assert (delivery.resumed, delivery.backoffs) == ([MAIN, MAIN], [MAIN])
        assert await poll(rig) == bridge.HOLD_S  # still `resuming`, but that resume went through
        assert delivery.resumed == [MAIN, MAIN]
        # a retry again, then a delivery of the hub resumes the session (its resume clears the count): not resumed twice
        delivery.outcome = "retry"
        await rig.state(MAIN, "suspended")
        assert await poll(rig) == bridge.HOLD_S
        assert delivery.attempts == {MAIN: 1}
        delivery.waiting.clear()
        delivery.attempts.clear()  # another path's resume went through: `resuming` while its agent starts
        assert await poll(rig) == bridge.HOLD_S
        assert delivery.resumed == [MAIN, MAIN, MAIN]
        assert (await updates(rig))[1][:2] == (store.HELD, 6)

    run(store_dsn, monkeypatch, body)


def test_a_paused_orchestrator_without_credit_stays_paused(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its organization's credit is used up (`pause.deferred`, as `prompts.deliver` resumes and wakes): no resume, the
    update is kept; once the pause no longer holds, the session read under the lock is resumed."""
    deferred: list[tuple[Any, str, str]] = []
    holds = [True]

    def paused(env: Any, session: Any) -> bool:
        deferred.append((env, session.id, session.state))
        return holds[0]

    monkeypatch.setattr(pause, "deferred", paused)

    async def body(rig: Rig) -> None:
        await ready(rig, state="suspended")
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [message(1, "wake up")]
        assert await poll(rig) == bridge.HOLD_S
        assert delivery.resumed == []
        assert deferred == [(delivery.env, MAIN, "suspended")]
        assert "resume owner=" not in rig.env.log()
        assert (await updates(rig))[1][:2] == (store.HELD, 1)
        holds[0] = False
        assert await poll(rig) == bridge.HOLD_S
        assert delivery.resumed == [MAIN]
        assert "outcome=resumed" in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_a_session_resumed_before_the_lock_is_not_resumed_again(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The session read `suspended`, but a delivery or a wake resumed it while this pass waited for the delivery's lock:
    the session is read again under the lock and not resumed a second time; the update is kept. While it waits, the
    bridge counts in the delivery's `wanted` like a prompt delivery, so a holder of the lock (the branch keeper) gives
    way."""

    async def body(rig: Rig) -> None:
        await ready(rig, state="suspended")
        delivery = guest(rig, monkeypatch)
        held = delivery.lock(MAIN)
        await held.acquire()  # another path (a delivery, a wake, the branch keeper) holds the session's lock
        rig.bot.updates = [message(1, "wake up")]
        waiting = asyncio.create_task(poll(rig))
        for _ in range(200):
            if MAIN in delivery.wanted:
                break
            await asyncio.sleep(0.01)
        assert delivery.wanted == {MAIN: 1}
        await rig.state(MAIN, "resuming")  # the other path resumed it before this one got the lock
        held.release()
        assert await waiting == bridge.HOLD_S
        assert delivery.wanted == {}
        assert delivery.resumed == []
        assert "resume owner=" not in rig.env.log()
        assert (await updates(rig))[1][:2] == (store.HELD, 1)

    run(store_dsn, monkeypatch, body)


async def revoke(rig: Rig) -> None:
    """The hub revoked the orchestrator of the running session (`runner.orchestrator` `ended`)."""
    await rig.rows("UPDATE runner.orchestrator SET state = 'ended' WHERE session_id = %s RETURNING session_id", MAIN)


@pytest.mark.parametrize("ended", ["stopped", "failed", "stopping", "revoked", "unknown"])
def test_an_ended_orchestrator_keeps_the_text_and_nothing_starts(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, ended: str
) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        if ended == "unknown":
            await rig.rows("DELETE FROM runner.session WHERE id = %s RETURNING id", MAIN)
        elif ended == "revoked":
            await revoke(rig)
        else:
            await rig.state(MAIN, ended)
        rig.bot.updates = [message(1, "are you there?")]
        assert await poll(rig) == bridge.IDLE_S
        # a revoked one goes on running: only its owner connects it again
        text = texts.NOT_CONNECTED if ended == "revoked" else texts.NOT_RUNNING
        assert rig.bot.sent == [(CHAT, page(text))]
        assert await poll(rig) == bridge.IDLE_S  # offered again, told once
        assert rig.bot.sent == [(CHAT, page(text))]
        assert delivery.env.handed == []
        assert delivery.resumed == []
        assert (await updates(rig))[1][0] == store.HELD
        if ended == "unknown":  # the session row is gone: the line names it
            line = f"kept owner={ALICE} update_id=1 session_id={MAIN} reason=session_unknown"
            assert rig.env.log().count(line) == 1

    run(store_dsn, monkeypatch, body)


def test_the_updates_go_to_the_session_the_second_status_was_sent_for(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub is asked again after the long poll; the updates are handled with the row that status was sent for, not
    the one read before it: a newer main session of the orchestrator `store.serve` put into the row in between gets
    the text."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [message(1, "hello")]
        original = bridge.serving

        async def serving(context: Any, owner: str, wait: Backoff, *, sent: list[store.Poll] | None = None) -> Any:
            if sent is not None:  # the status after the long poll: a newer session enters the row just before it
                await rig.session(NEWER, created=datetime(2026, 11, 26, tzinfo=UTC))
                await bridge.targets(rig.context)
            return await original(context, owner, wait, sent=sent)

        monkeypatch.setattr(bridge, "serving", serving)
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(NEWER, "hello")]
        assert rig.hub.sessions[-1] == NEWER

    run(store_dsn, monkeypatch, body)


def test_an_orchestrator_that_ended_before_the_record_came_answers(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-706 section 10: the session ran without a bot, ended, and the hub's profiles no longer list it; the record
    the user connects afterwards still reaches it - the bridge remembered the session while it ran - so a text gets
    the fixed "not running" text and the hub a status of that session."""

    async def body(rig: Rig) -> None:
        await rig.session()
        assert await bridge.targets(rig.context) == []  # no record yet: no task, but the session is remembered
        await rig.state(MAIN, "stopped")
        await rig.rows("UPDATE runner.profile_state SET section = jsonb_set(section, '{sessions}', '{}') RETURNING 1")
        await rig.record()
        assert await bridge.targets(rig.context) == [ALICE]
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [message(1, "are you there?")]
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.sent == [(CHAT, page(texts.NOT_RUNNING))]
        assert delivery.env.handed == []
        assert (await updates(rig))[1][0] == store.HELD
        found = await row(rig)
        assert (found.session_id, found.served) == (MAIN, True)

    run(store_dsn, monkeypatch, body)


def test_a_hub_that_still_sees_the_orchestrator_starting_keeps_the_text(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The runner sees the session running and its orchestrator registered, but the hub's phase is still `starting`
    (or `waiting`): the tool refuses with `orchestrator_starting` (`409 state_conflict` with that cause), and the text
    is kept - never "not running" - and handed over again at the next pass with the same event ID."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        delivery.env.failures = [GuestRefused("orchestrator", 409, "state_conflict", cause="orchestrator_starting")]
        rig.bot.updates = [message(1, "are you there?")]
        assert await poll(rig) == bridge.HOLD_S
        assert rig.bot.sent == []
        assert (await updates(rig))[1] == (store.HELD, 1, inbound.prompt_id(bot_of(), message(1, "x")))
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, "are you there?"), (MAIN, "are you there?")]
        assert (await updates(rig))[1][0] == store.ACCEPTED
        assert rig.bot.sent == []

    run(store_dsn, monkeypatch, body)


def test_a_connecting_orchestrator_keeps_the_text(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The session runs, its orchestrator's keys are not registered here yet (no `runner.orchestrator` row) and the hub
    names a request of the owner's browser that waits for keys: the text is kept with its reason in the log - never
    answered "not running" or "not connected" - and handed over once the keys are registered here and the hub names
    their pairing `active` (claimed), which is logged with its event ID."""

    async def body(rig: Rig) -> None:
        await ready(rig, claimed=False)
        delivery = guest(rig, monkeypatch)
        rig.hub.orchestrator_views[MAIN] = connection(requested=True)
        rig.bot.updates = [message(1, "are you there?")]
        assert await poll(rig) == bridge.HOLD_S
        assert rig.bot.sent == []
        assert (await updates(rig))[1][0] == store.HELD
        held = f"held owner={ALICE} update_id=1 session_id={MAIN} attempt=1 reason={inbound.CONNECTING}"
        assert held in rig.env.log()
        async with rig.env.pool.connection() as conn:
            await orchestrator_store.register(conn, MAIN, pairing_of(MAIN), datetime(2026, 11, 25, tzinfo=UTC))
        rig.hub.orchestrator_views[MAIN] = connection(pairing=pairing_of(MAIN), state="active")
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, "are you there?")]
        assert rig.bot.sent == []
        assert f"handed_over owner={ALICE} update_id=1 session_id={MAIN} attempt=2 event_id={EVENT}" in rig.env.log()

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize("state", ["idle", "working", "suspended", "resuming"])
def test_an_orchestrator_nobody_connected_answers_at_once(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """Production 2026-12-11: a main session of the hosted orchestrator that started without the page "Orchestrator" has
    no connected orchestrator - no request, no pairing at the hub, no `runner.orchestrator` row here - and only the
    owner's browser connects one. Every text woke the session and waited `MAX_HOLDS` silent passes for keys that never
    came, then ended "not delivered". Now the hub's answer that nothing is on its way keeps it at once with the text
    that the orchestrator is not connected and what to do, logged, without a hand-over and without waking the
    session; `/status` says the same."""

    async def body(rig: Rig) -> None:
        await ready(rig, claimed=False, state=state)
        delivery = guest(rig, monkeypatch)
        rig.hub.orchestrator_views[MAIN] = connection()
        rig.bot.updates = [message(1, "are you there?"), message(2, "/status")]
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.sent == [(CHAT, page(texts.NOT_CONNECTED))] * 2
        assert delivery.env.handed == []
        assert delivery.resumed == []
        found = await updates(rig)
        assert (found[1][0], found[2][0]) == (store.HELD, store.ANSWERED)  # `/status` does not wait behind the text
        line = f"kept owner={ALICE} update_id=1 session_id={MAIN} reason={inbound.NOT_CONNECTED}"
        assert rig.env.log().count(line) == 1
        assert ("GET", f"/v1/device/sessions/{MAIN}/orchestrator") in rig.hub.routed

    run(store_dsn, monkeypatch, body)


def test_a_not_connected_orchestrator_after_an_unknown_hand_over_keeps_the_text(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An update whose hand-over had an unknown outcome (found `delivering`) whose orchestrator is now not connected is
    kept with its event ID and `unknown` on its row: its repeat cannot become a second prompt."""

    async def body(rig: Rig) -> None:
        await ready(rig, claimed=False)
        guest(rig, monkeypatch)
        rig.hub.orchestrator_views[MAIN] = connection()
        async with rig.env.pool.connection() as conn:
            await store.mark(conn, ALICE, 1, store.DELIVERING, event_id=EVENT)
        rig.bot.updates = [message(1, "are you there?")]
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.sent == [(CHAT, page(texts.NOT_CONNECTED))]
        assert await rig.rows("SELECT state, unknown, event_id::text FROM runner.telegram_update") == [
            (store.HELD, True, EVENT)
        ]

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize(
    ("answer", "reason"), [((0, {}), "hub_unreachable"), ((403, {"error": "forbidden"}), "hub_forbidden")]
)
def test_a_hub_that_cannot_tell_the_connection_keeps_the_text(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, answer: tuple[int, dict[str, Any]], reason: str
) -> None:
    """The hub's answer on the connection does not come (unreachable, a refusal): a running session keeps the text with
    that reason - nothing is answered on a guess - and the next pass asks again; `/status` keeps its former word."""

    async def body(rig: Rig) -> None:
        await ready(rig, claimed=False)
        delivery = guest(rig, monkeypatch)
        rig.hub.view_refusals = [answer, answer]
        rig.bot.updates = [message(1, "/status")]
        await poll(rig)
        assert rig.bot.sent == [(CHAT, texts.STATUS_STARTING)]
        rig.bot.updates = [message(2, "are you there?")]
        assert await poll(rig) == bridge.HOLD_S
        assert delivery.env.handed == []
        assert f"held owner={ALICE} update_id=2 session_id={MAIN} attempt=1 reason={reason}" in rig.env.log()
        rig.hub.orchestrator_views[MAIN] = connection()
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.sent[-1] == (CHAT, page(texts.NOT_CONNECTED))

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize(
    "answer",
    [
        {},
        {**connection(), "session_id": NEWER},
        {**connection(), "requested": "no"},
        {key: value for key, value in connection().items() if key != "pairing"},
    ],
)
def test_an_answer_that_is_no_view_of_the_session_keeps_the_text(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any]
) -> None:
    """A `2xx` that is no view of this session - empty, another session, `requested` no boolean, no `pairing` - is no
    word of the hub that nothing is on its way: the text is kept with `hub_response_invalid`, never answered "not
    connected" (ADR-820: no default of the device where the hub's value is missing), and `/status` says starting."""

    async def body(rig: Rig) -> None:
        await ready(rig, claimed=False)
        delivery = guest(rig, monkeypatch)
        rig.hub.view_refusals = [(200, answer), (200, answer)]
        rig.bot.updates = [message(1, "/status")]
        await poll(rig)
        assert rig.bot.sent == [(CHAT, texts.STATUS_STARTING)]
        rig.bot.updates = [message(2, "are you there?")]
        assert await poll(rig) == bridge.HOLD_S
        assert delivery.env.handed == []
        assert rig.bot.sent == [(CHAT, texts.STATUS_STARTING)]
        line = f"held owner={ALICE} update_id=2 session_id={MAIN} attempt=1 reason=hub_response_invalid"
        assert line in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_a_starting_session_keeps_the_text_without_asking_the_hub(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A session on its way (`agent_starting`) without a row is kept as before: its orchestrator cannot be connected
    before it runs, so the hub is not asked about it."""

    async def body(rig: Rig) -> None:
        await ready(rig, claimed=False, state="agent_starting")
        delivery = guest(rig, monkeypatch)
        rig.hub.orchestrator_views[MAIN] = connection()
        rig.bot.updates = [message(1, "are you there?")]
        assert await poll(rig) == bridge.HOLD_S
        assert (await updates(rig))[1][0] == store.HELD
        assert delivery.env.handed == []
        assert rig.bot.sent == []
        assert ("GET", f"/v1/device/sessions/{MAIN}/orchestrator") not in rig.hub.routed

    run(store_dsn, monkeypatch, body)


def test_a_device_without_its_sync_runtime_keeps_the_text(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without the device's sync runtime the hub cannot be asked: the text is kept with the reason `no_runtime`."""

    async def body(rig: Rig) -> None:
        await ready(rig, claimed=False)
        guest(rig, monkeypatch)
        monkeypatch.setattr(inbound, "runtime", lambda _context: None)
        rig.bot.updates = [message(1, "are you there?")]
        assert await poll(rig) == bridge.HOLD_S
        assert f"held owner={ALICE} update_id=1 session_id={MAIN} attempt=1 reason=no_runtime" in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_a_suspended_session_whose_connection_runs_is_woken(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A paused session whose keys are registered here and whose pairing the hub names `confirmed` (the owner approved
    it; the hub keeps a hosted orchestrator's pairing across a pause) is resumed as before and the text kept."""

    async def body(rig: Rig) -> None:
        await ready(rig, claimed=False, state="suspended")
        async with rig.env.pool.connection() as conn:
            await orchestrator_store.register(conn, MAIN, pairing_of(MAIN), datetime(2026, 11, 25, tzinfo=UTC))
        delivery = guest(rig, monkeypatch)
        rig.hub.orchestrator_views[MAIN] = connection(pairing=pairing_of(MAIN), state="confirmed")
        rig.bot.updates = [message(1, "are you there?")]
        assert await poll(rig) == bridge.HOLD_S
        assert delivery.resumed == [MAIN]
        assert rig.bot.sent == []

    run(store_dsn, monkeypatch, body)


def test_every_hand_over_refusal_is_logged_with_its_codes(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A refusal of the guest is logged with its checked error and cause (none without one), never with the text."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        delivery.env.failures = [
            GuestRefused("orchestrator", 409, "state_conflict", cause="orchestrator_starting"),
            GuestRefused("orchestrator", 404, "not_found"),
        ]
        rig.bot.updates = [message(1, "secret words")]
        assert await poll(rig) == bridge.HOLD_S
        assert await poll(rig) == bridge.HOLD_S
        log = rig.env.log()
        ids = f"owner={ALICE} update_id=1 session_id={MAIN}"
        assert f"handover_refused {ids} attempt=1 error=state_conflict cause=orchestrator_starting" in log
        assert f"handover_refused {ids} attempt=2 error=not_found\n" in log
        assert "secret words" not in log

    run(store_dsn, monkeypatch, body)


async def kept_unknown(rig: Rig, update_id: int) -> None:
    """The update was kept after a hand-over whose outcome nobody can tell (`unknown` on its row)."""
    async with rig.env.pool.connection() as conn:
        await store.mark(conn, ALICE, update_id, store.HELD, unknown=True)


@pytest.mark.parametrize("path", ["ended", "not_relaying", "not_orchestrator", "request_invalid"])
def test_a_text_that_may_have_arrived_is_never_answered_otherwise(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """ADR-706 section 4: once a hand-over of an update had an unknown outcome, every path that would end it with "not
    passed on" - its age while the session ended, does not relay or is `not_orchestrator`, and `request_invalid` -
    settles it `uncertain` with "may not have arrived" and nothing else; nothing is counted `refused`."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        if path == "ended":
            await rig.state(MAIN, "stopped")
        elif path == "not_relaying":
            await revoke(rig)
        elif path == "not_orchestrator":
            delivery.env.failures = [GuestRefused("orchestrator", 409, "state_conflict", cause="not_orchestrator")]
        elif path == "request_invalid":
            delivery.env.failures = [GuestRefused("orchestrator", 400, "request_invalid")]
        await kept_unknown(rig, 1)
        if path != "request_invalid":
            age(rig, inbound.KEPT_MAX_S)
        rig.bot.updates = [message(1, "maybe arrived")]
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(CHAT, texts.MAY_NOT_HAVE_ARRIVED)]
        assert (await updates(rig))[1][0] == store.UNCERTAIN
        assert (await row(rig)).refused == 0

    run(store_dsn, monkeypatch, body)


def test_an_account_unlinked_while_its_text_may_have_arrived(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-706 section 4: an update kept after an unknown outcome whose account is unlinked meanwhile settles
    `uncertain`, not counted `refused`, with no text to the chat that is no longer linked (as one found
    `delivering`)."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        await kept_unknown(rig, 1)
        await rig.record(bot_body(accounts=[]), version=2)
        rig.bot.updates = [message(1, "maybe arrived")]
        assert await poll(rig) == 0.0
        assert rig.bot.sent == []
        assert delivery.env.handed == []
        assert (await updates(rig))[1][0] == store.UNCERTAIN
        assert (await row(rig)).refused == 0

    run(store_dsn, monkeypatch, body)


def test_fixed_texts_to_a_blocked_chat_and_a_revoked_token(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A fixed text goes at most once: a `403` counts a blocked chat and is not tried again; a `429` was not delivered,
    so the update is kept (`held`, its offset not confirmed) and gets its text once after the pause; a `401` stops the
    bridge (`token_revoked`) until the record changes."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch, files=False)
        rig.bot.scripted["sendMessage"] = [refusal(403, "Forbidden: bot was blocked"), refusal(429, retry_after=3)]
        rig.bot.updates = [media(1, "sticker"), media(2, "photo")]
        assert await poll(rig) == bridge.HOLD_S
        assert (await row(rig)).blocked == 1
        assert "fixed_text_failed owner=" in rig.env.log()
        assert "kind=rate_limited" in rig.env.log()
        assert rig.bot.sent == []
        assert {u: state for u, (state, _a, _e) in (await updates(rig)).items()} == {
            1: store.ANSWERED,
            2: store.HELD,
        }
        assert (await row(rig)).update_offset == 2
        rig.env.clock.now += 3  # the bot's pause after the `429` is over
        assert await poll(rig) == 0.0
        # the text of update 2, once; update 1's is not tried again
        assert rig.bot.sent == [(CHAT, texts.FILES_NOT_YET)]
        assert (await row(rig)).update_offset == 3
        rig.bot.scripted["sendMessage"] = [refusal(401, "Unauthorized")]
        rig.bot.updates = [media(3, "sticker")]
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


def test_a_pause_set_between_the_check_and_the_send_keeps_the_text(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-706 section 6: the mirror's `429` lands after the fixed text checked the pause and stored the update
    `answered`: the client refuses the text before any request (nothing was delivered), the update goes back to `held`,
    and after the pause its text goes once."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        original = inbound._mark

        async def mark(context: Any, owner: str, update_id: int, state: str, event_id: str | None = None) -> None:
            await original(context, owner, update_id, state, event_id)
            if state == store.ANSWERED:
                bot.pause_of(context, owner, BOT_ID).hold(4)  # the mirror's `429` meanwhile

        monkeypatch.setattr(inbound, "_mark", mark)
        rig.bot.updates = [media(1, "sticker")]
        assert await poll(rig) == bridge.HOLD_S
        assert "sendMessage" not in rig.bot.calls
        assert (await updates(rig))[1] == (store.HELD, 1, None)
        assert (await row(rig)).update_offset == 0
        monkeypatch.setattr(inbound, "_mark", original)
        rig.env.clock.now += 4
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(CHAT, texts.TEXT_ONLY)]
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(CHAT, texts.TEXT_ONLY)]  # once

    run(store_dsn, monkeypatch, body)


def test_a_fixed_text_is_not_tried_while_the_bot_is_paused(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """While the bot's pause holds when a fixed text is due, it is not tried: the update is kept (`held`, nothing
    settled) and gets its text once after the pause."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        current = await row(rig)
        async with bot.opened(rig.context, ALICE) as (found, client):
            bot.pause_of(rig.context, ALICE, BOT_ID).hold(5)
            assert await inbound.handle(rig.context, current, found, client, media(1, "sticker")) == inbound.WAIT
            assert (await updates(rig))[1] == (store.HELD, 1, None)
            assert "sendMessage" not in rig.bot.calls
            rig.env.clock.now += 5
            assert await inbound.handle(rig.context, current, found, client, media(1, "sticker")) == inbound.SETTLED
            assert await inbound.handle(rig.context, current, found, client, media(1, "sticker")) == inbound.SETTLED
        assert rig.bot.sent == [(CHAT, texts.TEXT_ONLY)]
        assert (await updates(rig))[1][0] == store.ANSWERED
        assert "held owner=" not in rig.env.log()  # a text-only answer is no held message of the person

    run(store_dsn, monkeypatch, body)


def test_may_not_have_arrived_waits_for_the_pause_and_keeps_unknown(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A `429` on "may not have arrived": the update is kept with `unknown` on its row (never logged `uncertain`
    before it is), and after the pause it gets that text once - never another one."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        await rig.state(MAIN, "stopped")
        await kept_unknown(rig, 1)
        age(rig, inbound.KEPT_MAX_S)
        rig.bot.scripted["sendMessage"] = [refusal(429, retry_after=3)]
        rig.bot.updates = [message(1, "maybe arrived")]
        assert await poll(rig) == bridge.HOLD_S
        found = await rig.rows("SELECT state, unknown FROM runner.telegram_update WHERE update_id = 1")
        assert found == [(store.HELD, True)]
        assert "uncertain owner=" not in rig.env.log()
        rig.env.clock.now += 3
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(CHAT, texts.MAY_NOT_HAVE_ARRIVED)]
        assert (await updates(rig))[1][0] == store.UNCERTAIN
        assert "uncertain owner=" in rig.env.log()

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize("unknown", [False, True])
def test_orchestrator_starting_until_the_bound_is_kept_whatever_the_hand_over_outcome(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, unknown: bool
) -> None:
    """ADR-706 section 4: an update held for `orchestrator_starting` until `MAX_HOLDS` is kept on and its chat told,
    also when an earlier hand-over of it had an unknown outcome (`unknown` stays on its row), and handed over once the
    orchestrator started."""
    monkeypatch.setattr(inbound, "MAX_HOLDS", 2)

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        starting = GuestRefused("orchestrator", 409, "state_conflict", cause="orchestrator_starting")
        rig.bot.updates = [message(1, "are you there?")]
        if unknown:
            await kept_unknown(rig, 1)  # one pass kept already
            delivery.env.failures = [starting]
        else:
            delivery.env.failures = [starting, starting]
            assert await poll(rig) == bridge.HOLD_S
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.sent == [(CHAT, texts.KEPT)]
        assert await rig.rows("SELECT state, unknown FROM runner.telegram_update") == [(store.HELD, unknown)]
        assert await poll(rig) == 0.0
        assert (await updates(rig))[1][0] == store.ACCEPTED
        assert rig.bot.sent == [(CHAT, texts.KEPT)]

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


def test_a_text_held_behind_a_resume_is_logged_and_its_answer_replies_to_it(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Production 2026-12-11 (main a117d8b4): a text woke the paused orchestrator (15:28:33, resumed 15:29:35), was held
    on every pass while the session was not ready and ended "not delivered" after `MAX_HOLDS` passes (15:35) - without
    one log line on any device - and the person took that answer for the one to the next text (15:34:21), which waited
    behind it. Every hold is logged with its reason and pass, the text says that the message is kept and replies to the
    message it concerns, and both are handed over in order once the orchestrator takes them (here after its guest still
    had no orchestrator: `not_found`)."""
    monkeypatch.setattr(inbound, "MAX_HOLDS", 4)

    async def body(rig: Rig) -> None:
        await ready(rig, state="suspended")
        delivery = guest(rig, monkeypatch, resumed_state="resuming")
        rig.bot.updates = [message(1, "wake up"), message(2, "behind")]
        assert await poll(rig) == bridge.HOLD_S
        assert delivery.resumed == [MAIN]
        log = rig.env.log()
        assert f"held owner={ALICE} update_id=1 session_id={MAIN} attempt=1 reason=session_suspended" in log
        # the session stays `resuming` (its agent is not ready): held, pass by pass, each one logged
        assert await poll(rig) == bridge.HOLD_S
        assert await poll(rig) == bridge.HOLD_S
        assert "update_id=1 session_id=" + MAIN + " attempt=3 reason=session_resuming" in rig.env.log()
        assert rig.bot.sent == []
        # the last silent pass: each is told that it is kept, as a reply to the text it concerns, and it is logged
        assert await poll(rig) == bridge.IDLE_S
        told = [(CHAT, texts.KEPT), (CHAT, texts.KEPT)]
        assert rig.bot.sent == told
        assert rig.bot.replies == [{"message_id": n, "allow_sending_without_reply": True} for n in (1, 2)]
        log = rig.env.log()
        assert f"kept owner={ALICE} update_id=1 session_id={MAIN} reason=session_resuming" in log
        assert f"kept owner={ALICE} update_id=2 session_id={MAIN} reason=behind_kept" in log
        # ready, but the guest has no orchestrator yet (a moved VM before the state was restored): kept and logged
        assert await rig.agent_ready(MAIN) == [("idle", None)]
        delivery.env.failures = [GuestRefused("orchestrator", 404, "not_found")]
        assert await poll(rig) == bridge.IDLE_S
        assert f"kept owner={ALICE} update_id=1 session_id={MAIN} reason=guest_not_found" in rig.env.log()
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, "wake up"), (MAIN, "wake up"), (MAIN, "behind")]
        found = await updates(rig)
        assert (found[1][0], found[2][0]) == (store.ACCEPTED, store.ACCEPTED)
        assert rig.bot.sent == told

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize(
    ("session", "options", "reason"),
    [
        ({"state": "agent_starting"}, {}, "session_agent_starting"),
        ({}, {"vm": False}, "vm_not_running"),
        ({}, {"current": False}, "older_guest"),
        ({}, None, "no_deliverer"),
    ],
)
def test_every_hold_before_the_hand_over_names_its_reason(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, session: dict[str, Any], options: Any, reason: str
) -> None:
    """Each hold of `_prompt` and `_not_ready` before a hand-over is logged with its own reason, nothing is handed over
    and nothing is sent."""

    async def body(rig: Rig) -> None:
        await ready(rig, **session)
        if options is None:
            monkeypatch.setattr(inbound, "deliverer_for", lambda _context: None)
            handed: list[Any] = []
        else:
            handed = guest(rig, monkeypatch, **options).env.handed
        rig.bot.updates = [message(1, "wait")]
        assert await poll(rig) == bridge.HOLD_S
        assert f"held owner={ALICE} update_id=1 session_id={MAIN} attempt=1 reason={reason}\n" in rig.env.log()
        assert (handed, rig.bot.sent) == ([], [])

    run(store_dsn, monkeypatch, body)


def test_a_settle_is_logged_only_once_it_is_sent_and_never_as_not_delivered_after_an_unknown_outcome(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The end of a message by its age is logged once its text went, not while the bot's pause keeps it; a
    `request_invalid` after an unknown outcome settles "may not have arrived" and logs `uncertain`, never
    `not_delivered`; one without logs `not_delivered` with the guest's code."""
    monkeypatch.setattr(inbound, "MAX_HOLDS", 2)

    async def body(rig: Rig) -> None:
        await ready(rig)
        age(rig, inbound.KEPT_MAX_S)
        delivery = guest(rig, monkeypatch)
        delivery.env.failures = [GuestRefused("orchestrator", 409, "state_conflict")] * 2
        async with rig.env.pool.connection() as conn:
            await store.mark(conn, ALICE, 1, store.HELD)  # one pass so far: the next one is the last
        current = await row(rig)
        async with bot.opened(rig.context, ALICE) as (found, client):
            # the bot's pause holds when the last pass's text is due: kept, nothing sent, nothing logged as settled
            bot.pause_of(rig.context, ALICE, BOT_ID).hold(5)
            assert await inbound.handle(rig.context, current, found, client, message(1, "late")) == inbound.WAIT
            assert "not_kept" not in rig.env.log()
            assert f"held owner={ALICE} update_id=1 session_id={MAIN} attempt=2 reason=bot_paused" in rig.env.log()
            assert rig.bot.sent == []
            rig.env.clock.now += 5
            assert await inbound.handle(rig.context, current, found, client, message(1, "late")) == inbound.SETTLED
        assert rig.bot.sent == [(CHAT, page(texts.NOT_KEPT))]
        assert rig.env.log().count("not_kept owner=") == 1
        assert "update_id=1 session_id=" + MAIN + " attempts=" in rig.env.log()
        age(rig, 0)
        # an unknown outcome, then `request_invalid`: "may not have arrived", logged `uncertain` only
        rig.bot.updates = [message(2, "maybe")]
        delivery.env.failures = [GuestUnreachable("orchestrator"), GuestRefused("orchestrator", 400, "request_invalid")]
        assert await poll(rig) == bridge.HOLD_S
        assert await poll(rig) == 0.0
        assert rig.bot.sent[-1] == (CHAT, texts.MAY_NOT_HAVE_ARRIVED)
        assert "not_delivered owner=" not in rig.env.log()
        assert f"uncertain owner={ALICE} update_id=2 session_id={MAIN} attempts=2 reason=guest_request_invalid" in (
            rig.env.log()
        )
        # `request_invalid` alone: "not delivered", logged with the guest's code
        rig.bot.updates = [message(3, "refused")]
        delivery.env.failures = [GuestRefused("orchestrator", 400, "request_invalid")]
        assert await poll(rig) == 0.0
        assert f"not_delivered owner={ALICE} update_id=3 session_id={MAIN} attempts=1 reason=guest_request_invalid" in (
            rig.env.log()
        )
        assert rig.bot.replies[-1] == {"message_id": 3, "allow_sending_without_reply": True}

    run(store_dsn, monkeypatch, body)


def test_a_text_to_an_ended_session_logs_why_it_is_kept(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The orchestrator's session ended after the bridge took its owner: "not running" at once, as a reply to the
    text, and logged with the state."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        await poll(rig)  # the poller takes the owner's row with the running session
        async with rig.env.pool.connection() as conn:
            await records.update(conn, MAIN, state="stopped")
        guest(rig, monkeypatch)
        rig.bot.updates = [message(1, "still there?")]
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.sent == [(CHAT, page(texts.NOT_RUNNING))]
        assert rig.bot.replies == [{"message_id": 1, "allow_sending_without_reply": True}]
        line = f"kept owner={ALICE} update_id=1 session_id={MAIN} reason=session_stopped"
        assert line in rig.env.log()
        # the bot's pause holds when the text is due: kept all the same, its text goes after the pause
        current = await row(rig)
        async with bot.opened(rig.context, ALICE) as (found, client):
            bot.pause_of(rig.context, ALICE, BOT_ID).hold(5)
            assert await inbound.handle(rig.context, current, found, client, message(2, "and now?")) == inbound.WAIT
            assert len(rig.bot.sent) == 1
            rig.env.clock.now += 5
            for _ in range(2):
                again = await inbound.handle(rig.context, current, found, client, message(2, "and now?"))
                assert again == inbound.WAIT
        assert rig.env.log().count(f"kept owner={ALICE} update_id=2 ") == 1
        assert rig.bot.sent == [(CHAT, page(texts.NOT_RUNNING))] * 2

    run(store_dsn, monkeypatch, body)


def test_a_text_after_the_pairing_was_revoked_logs_why_it_is_kept(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The orchestrator's pairing ended while its session goes on: "not connected", kept with `pairing_revoked`."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        async with rig.env.pool.connection() as conn:
            assert await orchestrator_store.ended(conn, MAIN, pairing_of(MAIN))
        guest(rig, monkeypatch)
        rig.bot.updates = [message(1, "anyone?")]
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.sent == [(CHAT, page(texts.NOT_CONNECTED))]
        line = f"kept owner={ALICE} update_id=1 session_id={MAIN} reason=pairing_revoked"
        assert line in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_a_refusal_code_goes_into_the_log_only_as_a_word() -> None:
    """A guest's code that is no plain word never reaches the log line as it is."""
    assert inbound._refusal_reason(GuestRefused("orchestrator", 409, "state_conflict", cause="x y\nz")) == (
        "guest_state_conflict"
    )
    assert inbound._refusal_reason(GuestRefused("orchestrator", 409, "Bad Code\nx")) == "guest_unknown"
    # the word of a settle line, never the text: a file that could not be fetched reads as a voice message does
    assert [inbound._outcome(text) for text in (texts.NOT_FETCHED, texts.ATTACHMENT_NOT_FETCHED)] == ["not_fetched"] * 2
    assert inbound._outcome(texts.NOT_DELIVERED) == "not_delivered"
    assert inbound._outcome(texts.UNTRANSCRIBABLE) == "answered"
    assert inbound._refusal_reason(GuestRefused("orchestrator", 409, "state_conflict", cause="other_cause")) == (
        "guest_state_conflict_other_cause"
    )
