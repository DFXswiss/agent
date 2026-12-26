"""ADR-706 section 5, outbound: every assistant text of the served session goes at least once to every linked chat, in
order, split at 4096 UTF-16 units, read from the session's sealed drafts at send time; tool output never; every answer
of Telegram.

Real PostgreSQL and real sealed outbox drafts (the session area's records), the Bot API double through the runner's own
Telegram client.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import Any

import httpx
import pytest

from agent_runner.credentials import cache
from agent_runner.store.pool import open_pool
from agent_runner.sync import outbox
from agent_runner.sync.runtime import runtime
from agent_runner.telegram import bot, bridge, inbound, mirror, store, texts
from agent_runner.telegram.bot import Revoked
from agent_runner.telegram.client import TelegramClient, split_text

from ..credentials.kit import ALICE
from .support import (
    BOT_ID,
    CHAT,
    LINKED_AT,
    MAIN,
    NORMAL,
    SECOND_CHAT,
    SECOND_USER,
    TOKEN,
    USER,
    Rig,
    bot_body,
    refusal,
    run,
)

LATE = "2026-11-25T11:00:00.000Z"
"""The second account was linked after the session's first messages."""
TWO = [
    {"user_id": USER, "chat_id": CHAT, "linked_at": LINKED_AT},
    {"user_id": SECOND_USER, "chat_id": SECOND_CHAT, "linked_at": LATE},
]


async def ready(rig: Rig, accounts: list[dict[str, Any]] | None = None) -> None:
    """The owner's record and session, served: the poller took the record, `getMe` confirmed it and the hub took a
    status of this device with the session."""
    await rig.record(bot_body(accounts=accounts))
    await rig.session()
    await bridge.targets(rig.context)
    await rig.served()


async def once(rig: Rig) -> float:
    return await mirror.mirror_once(rig.context, ALICE, 30.0, 2.0)


async def out(rig: Rig) -> dict[tuple[str, int], tuple[str, int, int]]:
    rows = await rig.rows("SELECT message_id, chat_id, state, parts_sent, attempts FROM runner.telegram_out")
    return {(str(r[0]), int(r[1])): (str(r[2]), int(r[3]), int(r[4])) for r in rows}


async def due_now(rig: Rig) -> None:
    await rig.rows("UPDATE runner.telegram_out SET next_at = now() - interval '1 second' RETURNING 1")


LONG = "word " * 1000


def test_every_assistant_text_once_in_order_without_tool_output(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig, TWO)
        await rig.output("first", "m1")
        await rig.tool()
        await rig.output(LONG, "m2", ts="2026-11-25T10:01:00.000Z")
        await rig.output("  ", "m3", ts="2026-11-25T10:02:00.000Z")  # no text: nothing to mirror
        await rig.output("from another session", "m9", sid="0193000c-0000-7000-8000-0000000000ff")
        assert await once(rig) == 2.0
        parts = split_text(LONG)
        assert len(parts) == 2
        assert rig.bot.sent == [(CHAT, "first"), (CHAT, parts[0]), (CHAT, parts[1])]  # the second chat: linked later
        assert await out(rig) == {("m1", CHAT): (store.SENT, 1, 0), ("m2", CHAT): (store.SENT, 2, 0)}
        assert await once(rig) == 2.0  # nothing twice
        assert len(rig.bot.sent) == 3
        mirror._marks(rig.context).clear()  # a restart forgets the marks: read from the start, still nothing twice
        assert await once(rig) == 2.0
        assert len(rig.bot.sent) == 3
        await rig.output("an answer to a prompt of the web", "m4", ts="2026-11-25T12:00:00.000Z")
        await rig.output("a report the orchestrator writes by itself", "m5", ts="2026-11-25T12:01:00.000Z")
        assert await once(rig) == 2.0
        assert rig.bot.sent[3:] == [
            (CHAT, "an answer to a prompt of the web"),
            (SECOND_CHAT, "an answer to a prompt of the web"),
            (CHAT, "a report the orchestrator writes by itself"),
            (SECOND_CHAT, "a report the orchestrator writes by itself"),
        ]
        assert not any("secret output" in text for _chat, text in rig.bot.sent)
        texts = await rig.rows("SELECT * FROM runner.telegram_out")
        assert not any("first" in str(value) or TOKEN in str(value) for found in texts for value in found)

    run(store_dsn, monkeypatch, body)


def test_the_fixed_answer_of_a_pass_without_news_goes_to_no_chat(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig)
        await rig.output(mirror.NOTHING_NEW, "m1")
        await rig.output(f"{mirror.NOTHING_NEW} But task #7 asks.", "m2", ts="2026-11-25T10:01:00.000Z")
        assert await once(rig) == 2.0
        assert rig.bot.sent == [(CHAT, f"{mirror.NOTHING_NEW} But task #7 asks.")]

    run(store_dsn, monkeypatch, body)


def test_a_pass_needs_one_pool_connection_at_a_time(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """HOT-42 (`Lent`, 05-runner `STORE_CONNECTIONS`): the read of the drafts and of the rows that settle them shares
    one connection, so a pass runs through on a pool of one connection (two at once would wait for themselves)."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        await rig.output("first", "m1")
        await rig.output("second", "m2", ts="2026-11-25T10:01:00.000Z")
        one = await open_pool(rig.context.dsn, min_size=1, max_size=1, wait=2.0)
        try:
            with monkeypatch.context() as patched:
                patched.setattr(rig.context, "pool", one)
                assert await once(rig) == 2.0
                assert await once(rig) == 2.0  # the rows of the first pass settle the drafts on the same connection
        finally:
            await one.close()
        assert rig.bot.sent == [(CHAT, "first"), (CHAT, "second")]

    run(store_dsn, monkeypatch, body)


def test_a_wait_of_telegram_pauses_the_bot_and_keeps_the_order(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """`429`: the whole bot waits `retry_after` (a pass returns the rest of the wait and reads nothing); after it the
    chat's later messages wait behind the message until it is due; then the message goes, and a part that went out is
    never sent again."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        await rig.output("first", "m1")
        await rig.output("second", "m2", ts="2026-11-25T10:01:00.000Z")
        rig.bot.scripted["sendMessage"] = [refusal(429, retry_after=3)]
        assert await once(rig) == 3.0
        assert await out(rig) == {("m1", CHAT): (store.PENDING, 0, 0)}
        rig.env.clock.now += 1
        assert await once(rig) == 2.0  # the bot's pause: the rest of the wait
        rig.env.clock.now += 2
        assert await once(rig) == 2.0  # the pause is over, the row not due yet: m2 waits behind m1
        assert rig.bot.sent == []
        await due_now(rig)
        assert await once(rig) == 2.0
        assert rig.bot.sent == [(CHAT, "first"), (CHAT, "second")]

    run(store_dsn, monkeypatch, body)


def test_a_failed_part_is_sent_again_and_a_sent_part_never(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A server error or an unreachable Telegram: the backoff for that chat, then the part that failed - never the part
    that went out; an answer of the wrong form fails the message for that chat after `MAX_ATTEMPTS`."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        await rig.output(LONG, "m1")
        parts = split_text(LONG)
        rig.bot.scripted["sendMessage"] = [NORMAL, refusal(502, "Bad Gateway")]
        assert await once(rig) == 2.0
        assert await out(rig) == {("m1", CHAT): (store.PENDING, 1, 1)}
        assert "mirror_retry owner=" in rig.env.log()
        assert "kind=server" in rig.env.log()
        await due_now(rig)
        rig.bot.scripted["sendMessage"] = ["unreachable"]
        assert await once(rig) == 2.0
        assert await out(rig) == {("m1", CHAT): (store.PENDING, 1, 2)}
        await due_now(rig)
        assert await once(rig) == 2.0
        assert rig.bot.sent == [(CHAT, parts[0]), (CHAT, parts[1])]  # each part once
        assert await out(rig) == {("m1", CHAT): (store.SENT, 2, 2)}
        await rig.output("doomed", "m2", ts="2026-11-25T10:05:00.000Z")
        last = mirror.MAX_ATTEMPTS - 1
        async with rig.env.pool.connection() as conn:
            await store.put_out(conn, MAIN, "m2", CHAT, state=store.PENDING, parts_sent=0, attempts=last)
        rig.bot.scripted["sendMessage"] = [httpx.Response(200, text="not an answer of the Bot API")]
        assert await once(rig) == 2.0
        assert (await out(rig))[("m2", CHAT)] == (store.FAILED, 0, mirror.MAX_ATTEMPTS)
        assert "kind=invalid" in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_a_final_chat_is_skipped_and_the_read_goes_on_to_an_open_row(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A message sent to one chat and pending for the other goes again to the other only; a newer message settled for
    every chat does not end the read of the drafts while an older open row was not seen yet."""

    async def body(rig: Rig) -> None:
        both = [dict(TWO[0]), {**TWO[1], "linked_at": LINKED_AT}]
        await ready(rig, both)
        await rig.output("first", "m1")
        rig.bot.scripted["sendMessage"] = [NORMAL, refusal(500, "Internal Server Error")]
        assert await once(rig) == 2.0
        assert await out(rig) == {("m1", CHAT): (store.SENT, 1, 0), ("m1", SECOND_CHAT): (store.PENDING, 0, 1)}
        await due_now(rig)
        assert await once(rig) == 2.0  # the first chat's row is final: skipped; the second chat gets it
        assert rig.bot.sent == [(CHAT, "first"), (SECOND_CHAT, "first")]
        await rig.output("second", "m2", ts="2026-11-25T10:01:00.000Z")
        async with rig.env.pool.connection() as conn:
            for chat in (CHAT, SECOND_CHAT):
                await store.put_out(conn, MAIN, "m2", chat, state=store.SENT, parts_sent=1)
            await store.put_out(conn, MAIN, "m1", SECOND_CHAT, state=store.PENDING, parts_sent=0, attempts=2)
        assert await once(rig) == 2.0
        assert rig.bot.sent[2:] == [(SECOND_CHAT, "first")]
        assert (await out(rig))[("m1", SECOND_CHAT)] == (store.SENT, 1, 2)

    run(store_dsn, monkeypatch, body)


def test_a_gap_row_that_is_no_longer_pending_sends_nothing(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A row another pass settled (or removed) between the read and the gap: nothing is failed, no gap text, no log."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        async with rig.env.pool.connection() as conn:
            await store.put_out(conn, MAIN, "m1", CHAT, state=store.SENT, parts_sent=1)
        async with bot.opened(rig.context, ALICE) as (_found, client):
            await mirror._gaps(rig.context, ALICE, client, MAIN, frozenset({("m1", CHAT), ("m9", CHAT)}))
        assert rig.bot.sent == []
        assert "mirror_gap" not in rig.env.log()
        assert await out(rig) == {("m1", CHAT): (store.SENT, 1, 0)}

    run(store_dsn, monkeypatch, body)


async def gone_drafts(rig: Rig) -> None:
    """The outbox pruned every draft (`sync.outbox.prune`: acknowledged by the hub and older than an hour)."""
    await rig.rows("DELETE FROM runner.outbox RETURNING 1")
    await rig.rows("DELETE FROM runner.outbox_held RETURNING 1")


def test_a_send_that_cannot_go_stays_pending_until_its_draft_is_gone(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`5xx`, a timeout, an unreachable Telegram and `429` (its wait from the body or from the header only) keep the
    message pending with backoff far beyond `MAX_ATTEMPTS`; the chat's later messages wait behind it, so the order
    holds; once Telegram answers, both go in order."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        await rig.output("first", "m1")
        await rig.output("second", "m2", ts="2026-11-25T10:01:00.000Z")
        failures: list[httpx.Response | str] = [
            refusal(500, "Internal Server Error"),
            refusal(502, "Bad Gateway"),
            refusal(503, "Service Unavailable"),
            "timeout",
            "unreachable",
        ]
        rounds = 3 * mirror.MAX_ATTEMPTS
        for attempt in range(1, rounds + 1):
            rig.bot.scripted["sendMessage"] = [failures[attempt % len(failures)]]
            assert await once(rig) == 2.0
            assert await out(rig) == {("m1", CHAT): (store.PENDING, 0, attempt)}
            await due_now(rig)
        rig.bot.scripted["sendMessage"] = [refusal(429, retry_after=3)]
        assert await once(rig) == 3.0
        header_only = httpx.Response(
            429, json={"ok": False, "error_code": 429, "description": "Too Many Requests"}, headers={"Retry-After": "7"}
        )
        rig.bot.scripted["sendMessage"] = [header_only]
        await due_now(rig)
        rig.env.clock.now += 3  # the bot's pause is over
        assert await once(rig) == 7.0
        assert await out(rig) == {("m1", CHAT): (store.PENDING, 0, rounds)}
        assert rig.bot.sent == []
        await due_now(rig)
        rig.env.clock.now += 7
        assert await once(rig) == 2.0
        assert rig.bot.sent == [(CHAT, "first"), (CHAT, "second")]
        assert await out(rig) == {("m1", CHAT): (store.SENT, 1, rounds), ("m2", CHAT): (store.SENT, 1, 0)}
        assert TOKEN not in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_a_gone_draft_fails_its_rows_and_sends_one_gap_text_per_chat(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pending row of a linked chat whose draft is gone: `failed`, and that chat gets the fixed gap text once per gap,
    before the messages that follow; a pending row whose draft is still there stays; a gap text that fails is not sent
    again (a fixed text goes once, best effort); a later gap gets its own text; nothing carries the token."""

    async def body(rig: Rig) -> None:
        both = [dict(TWO[0]), {**TWO[1], "linked_at": LINKED_AT}]
        await ready(rig, both)
        rig.bot.scripted["sendMessage"] = [refusal(500), refusal(500)]
        await rig.output("lost", "m1")
        assert await once(rig) == 2.0
        assert await out(rig) == {("m1", CHAT): (store.PENDING, 0, 1), ("m1", SECOND_CHAT): (store.PENDING, 0, 1)}
        async with rig.env.pool.connection() as conn:  # a second open row of the same gap for the first chat
            await store.put_out(conn, MAIN, "m0", CHAT, state=store.PENDING, parts_sent=0, attempts=4)
        await gone_drafts(rig)
        await rig.output("after the gap", "m2", ts="2026-11-25T10:05:00.000Z")
        await due_now(rig)
        assert await once(rig) == 2.0
        assert rig.bot.sent == [
            (CHAT, texts.GAP),
            (SECOND_CHAT, texts.GAP),
            (CHAT, "after the gap"),
            (SECOND_CHAT, "after the gap"),
        ]
        found = await out(rig)
        assert found[("m0", CHAT)][0] == store.FAILED
        assert found[("m1", CHAT)][0] == store.FAILED
        assert found[("m1", SECOND_CHAT)][0] == store.FAILED
        assert "mirror_gap owner=" in rig.env.log()
        assert await once(rig) == 2.0  # a gap is answered once
        assert len(rig.bot.sent) == 4
        # a draft that is still there keeps its row pending; a later gap gets its own text, sent once even when it fails
        rig.bot.scripted["sendMessage"] = [refusal(503), refusal(503)]
        await rig.output("waiting", "m3", ts="2026-11-25T10:06:00.000Z")
        assert await once(rig) == 2.0
        assert (await out(rig))[("m3", CHAT)] == (store.PENDING, 0, 1)
        assert await once(rig) == 2.0  # not due yet: the draft is there, nothing is failed
        assert (await out(rig))[("m3", CHAT)] == (store.PENDING, 0, 1)
        await gone_drafts(rig)
        rig.bot.scripted["sendMessage"] = [refusal(500, "Internal Server Error")]
        assert await once(rig) == 2.0
        assert (await out(rig))[("m3", CHAT)][0] == store.FAILED
        assert rig.bot.sent[4:] == [(SECOND_CHAT, texts.GAP)]  # the first chat's gap text failed: not sent again
        assert "fixed_text_failed owner=" in rig.env.log()
        assert await once(rig) == 2.0
        assert rig.bot.sent[4:] == [(SECOND_CHAT, texts.GAP)]
        dump = repr([rig.env.log(), await rig.rows("SELECT * FROM runner.telegram_out")])
        assert TOKEN not in dump
        assert TOKEN.split(":")[1] not in dump

    run(store_dsn, monkeypatch, body)


def test_a_chat_linked_again_fails_the_rows_of_its_former_link_without_a_text(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pending row of a chat that was unlinked and linked again belongs to the former link: its message is not due to
    the current one. Whether its draft is read (a message older than the new `linked_at`) or not (a row last written
    before the new link), it fails without a text - no gap text - and the pass keeps its high-water mark."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        rig.bot.scripted["sendMessage"] = [refusal(500, "Internal Server Error")]
        await rig.output("first", "m1")
        assert await once(rig) == 2.0
        assert await out(rig) == {("m1", CHAT): (store.PENDING, 0, 1)}
        async with rig.env.pool.connection() as conn:  # a row of the former link whose draft is gone
            await store.put_out(conn, MAIN, "m0", CHAT, state=store.PENDING, parts_sent=0, attempts=3)
        await rig.rows(
            "UPDATE runner.telegram_out SET updated_at = '2026-11-25T10:30:00Z' WHERE message_id = 'm0' RETURNING 1"
        )
        relinked = [{"user_id": USER, "chat_id": CHAT, "linked_at": LATE}]
        await rig.record(bot_body(accounts=relinked), version=2)
        await rig.served()
        await due_now(rig)
        assert await once(rig) == 2.0
        assert rig.bot.sent == []
        assert {key: value[0] for key, value in (await out(rig)).items()} == {
            ("m0", CHAT): store.FAILED,
            ("m1", CHAT): store.FAILED,
        }
        assert "mirror_gap" not in rig.env.log()
        assert (ALICE, MAIN) in mirror._marks(rig.context)
        # a row written after the new link whose draft is gone is a gap all the same
        async with rig.env.pool.connection() as conn:
            await store.put_out(conn, MAIN, "m9", CHAT, state=store.PENDING, parts_sent=0, attempts=1)
        assert await once(rig) == 2.0
        assert rig.bot.sent == [(CHAT, texts.GAP)]

    run(store_dsn, monkeypatch, body)


def test_a_revoked_token_on_a_gap_text_keeps_the_rows_pending(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Telegram refuses the token (`401`) for a gap text: nothing was delivered, so the chat's rows are `pending` again
    as they were, for the bot's next token, and `Revoked` names the record."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        async with rig.env.pool.connection() as conn:
            await store.put_out(conn, MAIN, "m1", CHAT, state=store.PENDING, parts_sent=0, attempts=4)
        rig.bot.scripted["sendMessage"] = [refusal(401, "Unauthorized")]
        with pytest.raises(Revoked):
            await once(rig)
        assert await out(rig) == {("m1", CHAT): (store.PENDING, 0, 4)}
        assert rig.bot.sent == []

    run(store_dsn, monkeypatch, body)


def test_a_429_on_a_gap_text_loses_no_gap_text(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-706 section 6: a `429` on the first of two gap texts was not delivered: that chat's rows go back to
    `pending` as they were, the second chat's rows are not touched while the pause holds (the pass returns the pause),
    and after the pause each chat gets its gap text once."""

    async def body(rig: Rig) -> None:
        both = [dict(TWO[0]), {**TWO[1], "linked_at": LINKED_AT}]
        await ready(rig, both)
        async with rig.env.pool.connection() as conn:
            await store.put_out(conn, MAIN, "m1", CHAT, state=store.PENDING, parts_sent=0, attempts=4)
            await store.put_out(conn, MAIN, "m1", SECOND_CHAT, state=store.PENDING, parts_sent=0, attempts=2)
        rig.bot.scripted["sendMessage"] = [refusal(429, retry_after=3)]
        assert await once(rig) == 3.0
        assert rig.bot.sent == []
        assert rig.bot.calls.count("sendMessage") == 1  # the second chat's text was not tried during the pause
        assert await out(rig) == {("m1", CHAT): (store.PENDING, 0, 4), ("m1", SECOND_CHAT): (store.PENDING, 0, 2)}
        assert "kind=rate_limited" in rig.env.log()
        rig.env.clock.now += 1
        assert await once(rig) == 2.0  # the rest of the pause: nothing read, nothing failed
        assert await out(rig) == {("m1", CHAT): (store.PENDING, 0, 4), ("m1", SECOND_CHAT): (store.PENDING, 0, 2)}
        rig.env.clock.now += 2
        assert await once(rig) == 2.0
        assert rig.bot.sent == [(CHAT, texts.GAP), (SECOND_CHAT, texts.GAP)]
        assert {state for state, _parts, _attempts in (await out(rig)).values()} == {store.FAILED}
        assert await once(rig) == 2.0  # once each
        assert len(rig.bot.sent) == 2

    run(store_dsn, monkeypatch, body)


def test_a_pause_set_while_gap_texts_go_holds_the_next_chat(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-706 section 6: a pause another task sets after the first chat's gap text went (the poller's `429`) stops the
    pass before the next chat, whose rows stay `pending` untouched; after the pause that chat gets its gap text once."""

    async def body(rig: Rig) -> None:
        both = [dict(TWO[0]), {**TWO[1], "linked_at": LINKED_AT}]
        await ready(rig, both)
        async with rig.env.pool.connection() as conn:
            await store.put_out(conn, MAIN, "m1", CHAT, state=store.PENDING, parts_sent=0, attempts=4)
            await store.put_out(conn, MAIN, "m1", SECOND_CHAT, state=store.PENDING, parts_sent=0, attempts=2)
        original = inbound.send_fixed

        async def sent_then_paused(context: Any, owner: str, client: TelegramClient, chat_id: int, text: str) -> str:
            outcome = await original(context, owner, client, chat_id, text)
            bot.pause_of(context, owner, BOT_ID).hold(5)  # the poller got a `429` meanwhile
            return outcome

        monkeypatch.setattr(inbound, "send_fixed", sent_then_paused)
        assert await once(rig) == 5.0
        assert rig.bot.sent == [(CHAT, texts.GAP)]
        rows = await out(rig)
        assert rows[("m1", CHAT)][0] == store.FAILED
        assert rows[("m1", SECOND_CHAT)] == (store.PENDING, 0, 2)
        monkeypatch.setattr(inbound, "send_fixed", original)
        rig.env.clock.now += 5
        assert await once(rig) == 2.0
        assert rig.bot.sent == [(CHAT, texts.GAP), (SECOND_CHAT, texts.GAP)]
        assert await once(rig) == 2.0  # once each
        assert len(rig.bot.sent) == 2

    run(store_dsn, monkeypatch, body)


def test_a_blocked_chat_a_bad_request_and_a_revoked_token(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """`403`: the message is `blocked` for that chat and counted, the other chats get it; `400`: failed for that chat
    (it would fail every time); `401`: `Revoked` (the bridge sets `token_revoked`)."""

    async def body(rig: Rig) -> None:
        both = [dict(TWO[0]), {**TWO[1], "linked_at": LINKED_AT}]
        await ready(rig, both)
        await rig.output("first", "m1")
        await rig.output("second", "m2", ts="2026-11-25T10:01:00.000Z")
        rig.bot.scripted["sendMessage"] = [refusal(403, "Forbidden: bot was blocked by the user"), NORMAL, refusal(400)]
        assert await once(rig) == 2.0
        found = await out(rig)
        assert found[("m1", CHAT)] == (store.BLOCKED, 0, 0)
        assert found[("m1", SECOND_CHAT)] == (store.SENT, 1, 0)
        assert found[("m2", CHAT)] == (store.FAILED, 0, 0)
        assert found[("m2", SECOND_CHAT)] == (store.SENT, 1, 0)
        async with rig.env.pool.connection() as conn:
            current = await store.poll(conn, ALICE)
        assert current is not None
        assert current.blocked == 1
        await rig.output("third", "m3", ts="2026-11-25T10:02:00.000Z")
        rig.bot.scripted["sendMessage"] = [refusal(401, "Unauthorized")]
        with pytest.raises(Revoked):
            await once(rig)
        assert TOKEN not in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_nothing_to_mirror_to(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """No enrolled device, no served owner, a session the hub has not taken, an unknown session, a retired owner, a
    stopped bridge, no linked chat: the mirror waits (`idle`) and sends nothing."""

    async def body(rig: Rig) -> None:
        assert await once(rig) == 30.0  # not served
        await rig.record(bot_body())
        await rig.session()
        await bridge.targets(rig.context)
        await rig.output("first", "m1")
        assert await once(rig) == 30.0  # the hub has not taken a status with this session yet
        await ready(rig, [])
        assert await once(rig) == 30.0  # no linked chat
        await rig.record(bot_body(), version=2)
        async with rig.env.pool.connection() as conn:
            found = await store.poll(conn, ALICE)
            assert found is not None
            assert await store.retire(conn, found, MAIN)
        assert await once(rig) == 30.0
        async with rig.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.telegram_poll SET retired = false, served = true, state = 'mismatch'")
        assert await once(rig) == 30.0
        async with rig.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.telegram_poll SET state = 'ok', session_id = %s", (CHAT_SESSION,))
        assert await once(rig) == 30.0  # the session is not known here
        async with rig.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.telegram_poll SET session_id = %s", (MAIN,))
        monkeypatch.setattr(mirror, "runtime", lambda _context: None)
        assert await once(rig) == 30.0
        assert rig.bot.sent == []

    run(store_dsn, monkeypatch, body)


def test_only_the_record_get_me_confirmed_sends(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The mirror sends only with the cached record whose version `getMe` confirmed (`confirmed_version`, `record_id`):
    a newer version (a new token) or a record connected again (another ID at version 1) waits (`idle`) until the
    poller checked it, then the message goes."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        await rig.output("first", "m1")
        await rig.record(version=2)  # cached, not checked yet
        assert await once(rig) == 30.0
        assert rig.telegram.requests == []
        await rig.served()  # the poller checked version 2
        assert await once(rig) == 2.0
        assert rig.bot.sent == [(CHAT, "first")]
        # disconnected and connected again: another record at version 1; the row's confirmed version is 1 as well (set
        # here), but of the former record, so only the record ID tells them apart
        async with rig.env.pool.connection() as conn:
            await store.confirm_bot(conn, ALICE, 1)
        del rig.hub.records[(ALICE, bot.KIND)]
        await cache.purge(rig.context, ALICE, bot.KIND)  # the device's purge after the hint of the deletion
        await rig.record()
        await rig.output("second", "m2", ts="2026-11-25T10:01:00.000Z")
        assert await once(rig) == 30.0
        assert rig.bot.sent == [(CHAT, "first")]
        await rig.served()
        assert await once(rig) == 2.0
        assert rig.bot.sent == [(CHAT, "first"), (CHAT, "second")]

    run(store_dsn, monkeypatch, body)


CHAT_SESSION = "0193000c-0000-7000-8000-0000000000ee"


async def older_drafts(rig: Rig, newest: bool = False) -> None:
    """The drafts written so far (with `newest` only the newest numbered one) carry a `created_at` ten minutes back, as
    a writer's transaction that began that long before its commit stamps them: the mark does not go by that time."""
    if newest:
        await rig.rows(
            "UPDATE runner.outbox SET created_at = created_at - interval '10 minutes'"
            " WHERE origin_seq = (SELECT MAX(origin_seq) FROM runner.outbox) RETURNING 1"
        )
        return
    for table in ("runner.outbox", "runner.outbox_held"):
        await rig.rows(f"UPDATE {table} SET created_at = created_at - interval '10 minutes' RETURNING 1")


def counted(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The kinds of the drafts the mirror decrypts, in the order it reads them."""
    opened: list[str] = []
    real = outbox.event_drafts

    async def drafts(
        conn: Any, storage_key: bytes, since: Any, batch: int = 256, after: int | None = None
    ) -> AsyncGenerator[dict[str, Any]]:
        async with aclosing(real(conn, storage_key, since, batch, after)) as found:
            async for draft in found:
                opened.append(str(draft["header"]["kind"]))
                yield draft

    monkeypatch.setattr(mirror, "event_drafts", drafts)
    return opened


def test_a_pass_without_new_output_decrypts_no_draft(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The high-water mark: after a pass that settled everything, the next pass reads only the numbered drafts above
    the outbox position taken before its read - with no new output it decrypts none - and a new message is read
    alone."""
    opened = counted(monkeypatch)

    async def body(rig: Rig) -> None:
        await ready(rig)
        await rig.output("first", "m1")
        await rig.tool()
        await rig.output("second", "m2", ts="2026-11-25T10:01:00.000Z")
        await older_drafts(rig)
        assert await once(rig) == 2.0
        assert rig.bot.sent == [(CHAT, "first"), (CHAT, "second")]
        assert len(opened) == 3
        opened.clear()
        assert await once(rig) == 2.0
        assert opened == []  # no new output: no draft decrypted
        assert len(rig.bot.sent) == 2
        await rig.output("third", "m3", ts="2026-11-25T10:02:00.000Z")
        assert await once(rig) == 2.0
        assert opened == ["session.output"]  # only the new one
        assert rig.bot.sent[2:] == [(CHAT, "third")]

    run(store_dsn, monkeypatch, body)


def test_a_draft_committed_after_the_mark_is_mirrored_whatever_its_created_at(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A writer's transaction that began before the last pass read and committed after it stamps its draft with that
    start (`created_at`, here ten minutes back): its number is above the mark all the same, so the next pass reads and
    sends it - a time mark (less `MARGIN`) would skip it for good."""
    opened = counted(monkeypatch)

    async def body(rig: Rig) -> None:
        await ready(rig)
        await rig.output("first", "m1")
        assert await once(rig) == 2.0
        assert (ALICE, MAIN) in mirror._marks(rig.context)
        await rig.output("late", "m2", ts="2026-11-25T10:01:00.000Z")
        await older_drafts(rig, newest=True)
        opened.clear()
        assert await once(rig) == 2.0
        assert opened == ["session.output"]
        assert rig.bot.sent == [(CHAT, "first"), (CHAT, "late")]

    run(store_dsn, monkeypatch, body)


def test_a_renumbering_reads_from_the_start_again(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A renumbering of the outbox (`hold` moves drafts into a scope queue and closes the gap below) may give a draft
    the mirror never read a number at or below the mark: the numbering changed, so the next pass reads from the start
    again (and the queued drafts, whose IDs do not follow the commits, at every pass)."""
    opened = counted(monkeypatch)

    async def body(rig: Rig) -> None:
        await ready(rig)
        await rig.output("first", "m1")
        assert await once(rig) == 2.0
        mark = mirror._marks(rig.context)[(ALICE, MAIN)]
        await rig.output("second", "m2", ts="2026-11-25T10:01:00.000Z")
        rows = await rig.rows("SELECT MIN(origin_seq) FROM runner.outbox WHERE item_kind = 'event'")
        sync = runtime(rig.context)
        assert sync is not None
        async with rig.env.pool.connection() as conn, conn.transaction():
            await outbox.hold(conn, sync.storage_key, int(rows[0][0]))
            assert (await outbox.position(conn))[1] == mark.numbering + 1
        opened.clear()
        assert await once(rig) == 2.0
        assert rig.bot.sent == [(CHAT, "first"), (CHAT, "second")]
        assert opened.count("session.output") == 2  # read from the start again: the settled one too

    run(store_dsn, monkeypatch, body)


def test_an_open_row_or_another_chat_reads_from_the_start_again(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mark holds only while no row is open and the chats are the same: a pass that leaves a row pending keeps no
    mark, and a chat linked since the mark gets the older messages due to it."""
    opened = counted(monkeypatch)

    async def body(rig: Rig) -> None:
        await ready(rig)
        await rig.output("first", "m1")
        await older_drafts(rig)
        rig.bot.scripted["sendMessage"] = [refusal(500, "Internal Server Error")]
        assert await once(rig) == 2.0
        assert (ALICE, MAIN) not in mirror._marks(rig.context)  # the row stays open: no mark
        await due_now(rig)
        assert await once(rig) == 2.0
        assert rig.bot.sent == [(CHAT, "first")]
        assert (ALICE, MAIN) in mirror._marks(rig.context)
        opened.clear()
        both = [dict(TWO[0]), {**TWO[1], "linked_at": LINKED_AT}]
        await rig.record(bot_body(accounts=both), version=2)
        await rig.served()  # the poller checked version 2
        assert await once(rig) == 2.0
        assert opened == ["session.output"]  # another chat: read from the first link again
        assert rig.bot.sent[1:] == [(SECOND_CHAT, "first")]

    run(store_dsn, monkeypatch, body)


def test_old_rows_are_pruned(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig)
        async with rig.env.pool.connection() as conn:
            await store.put_out(conn, CHAT_SESSION, "old", CHAT, state=store.SENT, parts_sent=1)
            await conn.execute("UPDATE runner.telegram_out SET updated_at = now() - interval '8 days'")
        assert await once(rig) == 2.0
        assert await out(rig) != {}  # a pass of the mirror prunes nothing: the daemon's tick does, once
        found = bridge.Bridge(rig.context)
        try:
            await found.tick()
        finally:
            for owner in sorted(found.tasks):
                await found.stop(owner)
        assert await out(rig) == {}

    run(store_dsn, monkeypatch, body)


def test_a_draft_older_than_the_row_retention_is_never_sent_again(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The outbox may keep a draft longer than the mirror keeps its row (unacknowledged, or its newest item): once the
    row is pruned, a read from the session's start (a restart forgets the mark) skips that draft instead of sending
    it again."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        await rig.output("first", "m1")
        assert await once(rig) == 2.0
        assert rig.bot.sent == [(CHAT, "first")]
        await rig.rows("UPDATE runner.outbox SET created_at = created_at - interval '8 days' RETURNING 1")
        await rig.rows("UPDATE runner.telegram_out SET updated_at = now() - interval '8 days' RETURNING 1")
        async with rig.env.pool.connection() as conn:
            await store.prune_out(conn)
        assert await out(rig) == {}  # the row is gone, the draft is still there
        assert await rig.rows("SELECT 1 FROM runner.outbox WHERE item_kind = 'event'")
        mirror._marks(rig.context).clear()
        assert await once(rig) == 2.0
        assert rig.bot.sent == [(CHAT, "first")]  # not sent again
        await rig.output("second", "m2", ts="2026-11-25T10:01:00.000Z")
        assert await once(rig) == 2.0
        assert rig.bot.sent == [(CHAT, "first"), (CHAT, "second")]

    run(store_dsn, monkeypatch, body)
