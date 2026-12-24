"""ADR-706 sections 4 to 6: which owners this device serves, the poller's states against every answer of Telegram, the
status the hub is told, the owners' tasks and the wiring (daemon task, reconcile step, device request handler).

Real PostgreSQL, the credential hub of the RUN-09 kit with the status route, the Bot API double behind
`httpx.MockTransport` through the runner's own Telegram client.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from agent_hub.requests import store as hub_requests
from agent_runner import registry
from agent_runner.credentials import cache
from agent_runner.requests import service
from agent_runner.sync.backoff import Backoff
from agent_runner.sync.http import HubTransportError
from agent_runner.telegram import bot, bridge, forms, inbound, linking, mirror, reconcile, store, tasks, texts
from agent_runner.telegram.client import MAX_BODY_BYTES, TEXT_MAX_UNITS, UPDATE_LIMIT

from ..credentials.kit import ALICE, BOB, make_record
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
    TOKEN,
    USER,
    Rig,
    bot_body,
    guest,
    message,
    ok,
    refusal,
    run,
)


def backoff() -> Backoff:
    return Backoff(random=lambda: 0.5)


async def poll(
    rig: Rig, owner: str = ALICE, checked: dict[str, int] | None = None, wait: Backoff | None = None
) -> float:
    return await bridge.poll_once(rig.context, owner, wait or backoff(), {} if checked is None else checked)


async def row(rig: Rig, owner: str = ALICE) -> store.Poll:
    async with rig.env.pool.connection() as conn:
        found = await store.poll(conn, owner)
    assert found is not None
    return found


@pytest.mark.parametrize("before", ["token_revoked", "mismatch", "ok"])
def test_a_disconnect_and_a_new_connection_count_as_a_new_record(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, before: str
) -> None:
    """05-runner.md section 17.8 item 2: a deleted record connected again starts at version 1 under another ID. The
    bridge takes it as a new record - `unchecked`, nothing confirmed, not `served`, `getMe` again - so a revoked or
    mismatched token recovers, and `ok` is never reported for the new record before its `getMe`."""

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        guest(rig, monkeypatch)
        checked: dict[str, int] = {}
        if before == "token_revoked":
            rig.bot.scripted["getMe"] = [refusal(401, "Unauthorized")]
        elif before == "mismatch":
            rig.bot.me_id = OTHER_BOT_ID
        await poll(rig, checked=checked)
        first = await row(rig)
        assert (first.state, first.record_version) == (before, 1)
        # the owner disconnects (the device purges its copy on the hint) and connects the same bot again
        del rig.hub.records[(ALICE, bot.KIND)]
        await cache.purge(rig.context, ALICE, bot.KIND)
        rig.bot.me_id = None
        await rig.record()
        cached = await bot.cached(rig.context, ALICE)
        assert cached is not None
        assert cached[1] != first.record_id
        # until the next pass took the new record, no status of the former one is sent for it
        assert await bridge._reportable(rig.context, ALICE, retired=False) is None
        calls = len(rig.bot.calls)
        await poll(rig, checked=checked)
        assert rig.bot.calls[calls] == "getMe"
        found = await row(rig)
        assert (found.state, found.record_version, found.confirmed_version) == ("ok", 1, 1)
        assert found.record_id == cached[1]
        assert await bridge._reportable(rig.context, ALICE, retired=False) is not None
        # `ok` without the confirmation of the version it belongs to is never reported
        async with rig.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.telegram_poll SET confirmed_version = NULL WHERE owner_id = %s", (ALICE,))
        assert await bridge._reportable(rig.context, ALICE, retired=False) is None

    run(store_dsn, monkeypatch, body)


def test_the_owners_served_here(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The newest main session of each owner whose effective profile is the built-in `orchestrator` in the owner's
    private organization; it stays served after it ended; an older session never replaces a newer one."""

    async def body(rig: Rig) -> None:
        assert await bridge.targets(rig.context) == []
        await rig.record()
        async with rig.env.pool.connection() as conn:  # Bob's record in the cache (its body is never opened here)
            await cache._store(conn, BOB, bot.KIND, 1, {"header": {}})
        early = datetime(2026, 11, 20, tzinfo=UTC)
        await rig.session(MAIN, created=early)
        other = "0193000c-0000-7000-8000-0000000000c{}".format
        await rig.session(other(1), profile=None)  # no profile
        # the name decides, the hub's value (ADR-912 section 4): the snapshot 0092 renamed on tasks not created as a
        # hosted orchestrator is not the built-in one
        await rig.session(other(2), profile={"name": "orchestrator_assigned", "operations": [], "reads": "all"})
        await rig.session(other(3), profile={"name": "review", "operations": [], "reads": "all"})
        await rig.session(other(4), depth=1)  # a child
        await rig.session(other(5), org=BOB_ORG, wg=BOB_WG)  # not alice's private organization
        assert await bridge.targets(rig.context) == [ALICE]
        assert (await row(rig)).session_id == MAIN
        await rig.session(NEWER)
        await rig.session(BOB_MAIN, owner=BOB, task=BOB_TASK, org=BOB_ORG, wg=BOB_WG)
        assert sorted(await bridge.targets(rig.context)) == sorted([ALICE, BOB])
        assert (await row(rig)).session_id == NEWER
        await rig.state(NEWER, "stopped")  # ended: still served, so the fixed text can answer
        assert sorted(await bridge.targets(rig.context)) == sorted([ALICE, BOB])
        assert (await row(rig)).session_id == NEWER
        async with rig.env.pool.connection() as conn:
            await store.serve(conn, ALICE, MAIN, early)  # an older session changes nothing
        assert (await row(rig)).session_id == NEWER

    run(store_dsn, monkeypatch, body)


def test_get_me_must_name_the_records_bot(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """`getMe` first, after every start and every new record: another ID is `mismatch` and nothing is polled until the
    record changes."""

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        rig.bot.me_id = 42
        assert await poll(rig) == bridge.IDLE_S
        assert (await row(rig)).state == "mismatch"
        assert "bot_mismatch owner=" in rig.env.log()
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.calls == ["getMe"]
        rig.bot.me_id = None
        await rig.record(version=2)
        checked: dict[str, int] = {}
        assert await poll(rig, checked=checked) == 0.0
        assert checked == {ALICE: 2}
        assert await poll(rig, checked=checked) == 0.0  # checked once per record version
        # the command menu once the hub took the status, once per record version (ADR-706 section 12)
        assert rig.bot.calls == ["getMe", "getMe", "setMyCommands", "setMyCommands", "getUpdates", "getUpdates"]
        assert (await row(rig)).state == "ok"

    run(store_dsn, monkeypatch, body)


def _reply(update_id: int, text: str, size: int) -> dict[str, Any]:
    """A text that replies to a message of `size` characters: the replied-to message comes along in the update."""
    quoted = {"message_id": 1, "date": 1795000000, "chat": {"id": CHAT, "type": "private"}, "text": "x" * size}
    return message(update_id, text, extra={"reply_to_message": quoted})


def test_the_long_poll_asks_for_a_bounded_number_of_updates(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """`getUpdates` asks for at most `UPDATE_LIMIT` updates (Telegram's default is 100), and the confirmation
    right after a batch for one, whose answer is not read: more pending updates than that are handled over passes."""

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [message(i, f"text {i}") for i in range(1, UPDATE_LIMIT + 6)]
        assert await poll(rig) == 0.0
        assert len(delivery.env.handed) == UPDATE_LIMIT
        assert rig.bot.limits == [UPDATE_LIMIT, 1]
        assert await poll(rig) == 0.0
        assert len(delivery.env.handed) == UPDATE_LIMIT + 5
        assert (await row(rig)).update_offset == UPDATE_LIMIT + 6

    run(store_dsn, monkeypatch, body)


def test_an_answer_over_the_cap_is_read_one_update_at_a_time(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Updates that are each below `MAX_BODY_BYTES` but together above it (replies with long replied-to
    messages): the poll asks again for one update, handles it, and the rest follows - nothing blocks."""

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        delivery = guest(rig, monkeypatch)
        each = MAX_BODY_BYTES * 2 // 5
        rig.bot.updates = [_reply(1, "first", each), _reply(2, "second", each), _reply(3, "third", each)]
        assert await poll(rig) == 0.0
        assert "updates_too_large owner=" in rig.env.log()
        # each prompt carries the replied-to text, cut at the bound of a Telegram text (ADR-706 section 12)
        quoted = "[Reply to: " + "x" * TEXT_MAX_UNITS + "…]\n\n"
        assert [text for _session, text in delivery.env.handed] == [quoted + "first"]
        assert rig.bot.limits[:2] == [UPDATE_LIMIT, 1]
        assert (await row(rig)).update_offset == 2
        assert await poll(rig) == 0.0  # two of them fit below the cap
        assert [text for _session, text in delivery.env.handed] == [
            quoted + word for word in ("first", "second", "third")
        ]
        assert (await row(rig)).state == "ok"

    run(store_dsn, monkeypatch, body)


def test_one_update_over_the_cap_is_skipped(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """One update alone above `MAX_BODY_BYTES`: its `update_id`, read from the answer's start, is confirmed
    without handling it (here and at Telegram), so a stranger cannot block the channel with it; the next update is
    handled at the next pass. Without a readable `update_id` the answer stays `invalid` (the backoff)."""

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [_reply(5, "too large", MAX_BODY_BYTES + 1), message(6, "after it")]
        assert await poll(rig) == 0.0
        assert "update_skipped owner=" + ALICE + " update_id=5 reason=too_large" in rig.env.log()
        assert delivery.env.handed == []
        assert (await row(rig)).update_offset == 6
        assert rig.bot.offsets[-1] == 6  # confirmed at Telegram too
        assert await poll(rig) == 0.0
        assert [text for _session, text in delivery.env.handed] == ["after it"]
        # an answer over the cap whose start names no update: `invalid`, as any answer of the wrong form
        huge = httpx.Response(200, content=b'{"ok":true,"result":[' + b" " * (MAX_BODY_BYTES + 1) + b"]}")
        rig.bot.scripted["getUpdates"] = [huge, huge]
        assert await poll(rig) > 0
        assert "poll_failed owner=" + ALICE + " kind=invalid" in rig.env.log()
        assert (await row(rig)).state == "unreachable"

    run(store_dsn, monkeypatch, body)


def test_an_update_too_large_is_not_skipped_by_a_device_that_no_longer_serves(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The skip is a confirmation: the hub is asked first, and when it names another device meanwhile (`403`), nothing
    is confirmed - Telegram keeps the update for the device that serves."""

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        guest(rig, monkeypatch)
        rig.bot.updates = [_reply(5, "too large", MAX_BODY_BYTES + 1)]
        rig.hub.status_refusals = [(200, {}), (403, {"error": "device_not_assigned"})]
        assert await poll(rig) == bridge.IDLE_S
        assert "update_skipped owner=" not in rig.env.log()
        assert (await row(rig)).update_offset == 0
        assert [u["update_id"] for u in rig.bot.updates] == [5]

    run(store_dsn, monkeypatch, body)


def test_a_token_of_an_account_that_is_no_bot_is_a_mismatch(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """`getMe` names the record's ID but `is_bot` false (the token of a user account): `mismatch`, nothing polled and
    the version not confirmed, so no `ok` is ever reported for it."""

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        rig.bot.me_is_bot = False
        checked: dict[str, int] = {}
        assert await poll(rig, checked=checked) == bridge.IDLE_S
        found = await row(rig)
        assert (found.state, found.confirmed_version) == ("mismatch", None)
        assert checked == {}
        assert "bot_mismatch owner=" in rig.env.log()
        assert rig.bot.calls == ["getMe"]

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize("method", ["getMe", "getUpdates"])
def test_every_answer_of_telegram(store_dsn: str, monkeypatch: pytest.MonkeyPatch, method: str) -> None:
    """`401` -> `token_revoked`; `409` -> `conflict` with the backoff; `429` -> `retry_after`, during which the bot
    calls Telegram no more; `5xx`, an unreachable Telegram, a `400` or an answer of the wrong form -> `unreachable` with
    the backoff; a success resets both."""

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        rig.bot.scripted[method] = [
            refusal(409, "Conflict: terminated by other getUpdates request"),
            refusal(429, retry_after=7),
            refusal(502, "Bad Gateway"),
            "unreachable",
            refusal(400, "Bad Request"),
            refusal(200, "odd"),
        ]
        wait = backoff()
        assert await poll(rig, wait=wait) == 1.0
        assert (await row(rig)).state == "conflict"
        assert await poll(rig, wait=wait) == 7.0
        calls = len(rig.bot.calls)
        assert await poll(rig, wait=wait) == 7.0  # the bot is paused: nothing goes to Telegram until `retry_after`
        assert len(rig.bot.calls) == calls
        rig.env.clock.now += 7
        assert await poll(rig, wait=wait) == 2.0
        assert (await row(rig)).state == "unreachable"
        assert await poll(rig, wait=wait) == 4.0
        assert await poll(rig, wait=wait) == 8.0
        assert await poll(rig, wait=wait) == 16.0
        assert await poll(rig, wait=wait) == 0.0
        assert (await row(rig)).state == "ok"
        assert wait.failures == 0
        rig.bot.scripted[method] = [refusal(401, "Unauthorized")]
        assert await poll(rig, wait=wait) == bridge.IDLE_S
        assert (await row(rig)).state == "token_revoked"
        for kind in ("conflict", "rate_limited", "server", "unreachable", "bad_request", "invalid", "unauthorized"):
            assert f"kind={kind}" in rig.env.log()
        assert TOKEN not in rig.env.log()

    run(store_dsn, monkeypatch, body)


WEBHOOK = "Conflict: can't use getUpdates method while webhook is active; use deleteWebhook to delete the webhook first"


def test_a_webhook_of_the_bot_is_deleted_once(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A `409` that names a webhook set for the bot elsewhere: the bridge deletes it once (`deleteWebhook`, the pending
    updates kept) and polls again at once; a webhook set again stays `conflict` with the backoff, and a delete that
    fails is logged and is `conflict` as well. Another conflict (a second poller) never deletes anything."""

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        wait = backoff()
        rig.bot.scripted["getUpdates"] = [refusal(409, "Conflict: terminated by other getUpdates request")]
        assert await poll(rig, wait=wait) == 1.0
        assert "deleteWebhook" not in rig.bot.calls
        rig.bot.scripted["getUpdates"] = [refusal(409, WEBHOOK), refusal(409, WEBHOOK)]
        assert await poll(rig, wait=wait) == 0.0
        assert rig.bot.calls.count("deleteWebhook") == 1
        assert "webhook_deleted owner=" in rig.env.log()
        assert await poll(rig, wait=wait) == 2.0  # set again: deleted only once per daemon start
        assert rig.bot.calls.count("deleteWebhook") == 1
        assert (await row(rig)).state == "conflict"
        bridge._webhooks(rig.context).clear()  # a new start of the daemon
        rig.bot.scripted["getUpdates"] = [refusal(409, WEBHOOK)]
        rig.bot.scripted["deleteWebhook"] = [refusal(500, "Internal Server Error")]
        assert await poll(rig, wait=wait) == 4.0
        assert "webhook_delete_failed owner=" in rig.env.log()
        rig.bot.scripted["getUpdates"] = [refusal(409, WEBHOOK)]
        rig.bot.scripted["deleteWebhook"] = [ok(False)]  # `result` false: the delete did not happen
        bridge._webhooks(rig.context).clear()
        assert await poll(rig, wait=wait) == 8.0
        assert await poll(rig, wait=wait) == 0.0
        assert (await row(rig)).state == "ok"
        assert TOKEN not in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_a_passing_refusal_of_the_hub_keeps_the_row_served(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A `5xx` or `429` of the hub to the status says nothing about who serves the owner: the poller waits its backoff,
    as for an unreachable hub, and the mirror keeps sending (the row stays `served`); another refusal unserves it."""

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        await rig.served()
        wait = backoff()
        rig.hub.status_refusals = [(503, {"error": "unavailable"}), (429, {"error": "rate_limited"})]
        assert await poll(rig, wait=wait) == 1.0
        assert (await row(rig)).served
        assert await poll(rig, wait=wait) == 2.0
        assert (await row(rig)).served
        assert rig.bot.offsets == []  # nothing polled without the hub's word
        # a `429` with `Retry-After` is not asked again before it ran out (the backoff alone would wait 4 s)
        rig.hub.scripted = [(429, {"error": "rate_limited"}, {"retry-after": "9"})]
        assert await poll(rig, wait=wait) == 9.0
        assert (await row(rig)).served
        assert bridge._hub_waits(rig.context) == {}  # taken once
        # a `Retry-After` a `report` stored counts only with its rest: dropped once it passed, shortened before
        for passed, expected in ((10, 1.0), (5, 4.0)):
            rig.hub.scripted = [(429, {"error": "rate_limited"}, {"retry-after": "9"})]
            assert not await bridge.report(rig.context, ALICE, force=True)
            rig.env.clock.now += passed
            rig.hub.status_refusals = [(503, {"error": "unavailable"})]
            assert await poll(rig, wait=backoff()) == expected, passed
            assert bridge._hub_waits(rig.context) == {}
        rig.hub.status_refusals = [(400, {"error": "request_invalid"})]
        assert await poll(rig, wait=wait) == bridge.IDLE_S
        assert not (await row(rig)).served

    run(store_dsn, monkeypatch, body)


def test_the_first_alignment_and_a_stop_end_the_service(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub took the statuses of a former daemon (or of a stopped owner's tasks) and may name another device's
    session since: the first `align` of a daemon and `stop` take `served`, so the mirror sends nothing before the hub
    took a status again; a later `align` keeps it."""

    async def body(rig: Rig) -> None:
        found = bridge.Bridge(rig.context)

        async def idle(_owner: str, _wait: Backoff) -> float:
            await asyncio.Event().wait()
            return 0.0

        monkeypatch.setattr(found, "poll_pass", idle)
        monkeypatch.setattr(found, "mirror_pass", idle)
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        await rig.served()
        await found.align()
        assert sorted(found.tasks) == [ALICE]
        assert not (await row(rig)).served
        await rig.served()
        await found.align()
        assert (await row(rig)).served
        await found.stop(ALICE)
        assert not (await row(rig)).served

    run(store_dsn, monkeypatch, body)


def sticker(update_id: int) -> dict[str, Any]:
    """A sticker of the linked account: answered with the fixed text-only text."""
    return message(update_id, None, extra={"sticker": {"file_id": "fake-file", "file_unique_id": "fake"}})


def test_a_wait_of_telegram_pauses_the_whole_bot(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-706 section 6: a `429` pauses the whole bot, not only the task that got it. A `429` of the mirror holds the
    poller and the fixed texts, a `429` of the poller holds the mirror, and a `429` of a fixed text ends the poller's
    batch before its next update and holds the mirror: none of them calls Telegram until `retry_after` passed, then
    each goes on."""

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        guest(rig, monkeypatch)
        checked: dict[str, int] = {}
        assert await poll(rig, checked=checked) == 0.0  # served, the token checked
        # a `429` of the mirror: the poller and the fixed texts wait as well
        await rig.output("first", "m1")
        rig.bot.scripted["sendMessage"] = [refusal(429, retry_after=9)]
        assert await mirror.mirror_once(rig.context, ALICE, 30.0, 2.0) == 9.0
        calls = len(rig.bot.calls)
        rig.bot.updates = [sticker(1)]
        assert await poll(rig, checked=checked) == 9.0  # no `getUpdates`
        async with bot.opened(rig.context, ALICE) as (_found, client):
            await inbound.send_fixed(rig.context, ALICE, client, CHAT, texts.TEXT_ONLY)  # not sent: logged
        assert rig.bot.calls[calls:] == []
        assert "fixed_text_failed owner=" in rig.env.log()
        rig.env.clock.now += 4
        assert await mirror.mirror_once(rig.context, ALICE, 30.0, 2.0) == 5.0  # the rest of the wait
        assert rig.bot.calls[calls:] == []
        rig.env.clock.now += 5  # `retry_after` passed: everybody goes on
        assert await poll(rig, checked=checked) == 0.0
        await rig.rows("UPDATE runner.telegram_out SET next_at = now() - interval '1 second' RETURNING 1")
        assert await mirror.mirror_once(rig.context, ALICE, 30.0, 2.0) == 2.0
        assert rig.bot.sent == [(CHAT, texts.TEXT_ONLY), (CHAT, "first")]
        # a `429` of the poller: the mirror waits
        rig.bot.scripted["getUpdates"] = [refusal(429, retry_after=4)]
        assert await poll(rig, checked=checked) == 4.0
        await rig.output("second", "m2", ts="2026-11-25T10:01:00.000Z")
        sent = len(rig.bot.sent)
        assert await mirror.mirror_once(rig.context, ALICE, 30.0, 2.0) == 4.0
        assert len(rig.bot.sent) == sent
        rig.env.clock.now += 4
        # a `429` of a fixed text: its update is kept `held` (no text lost to the pause), the batch ends there without
        # moving the offset (so nothing is confirmed at Telegram), the poller waits for the pause (longer than
        # `HOLD_S`), and the mirror waits
        rig.bot.scripted["sendMessage"] = [refusal(429, retry_after=6)]
        rig.bot.updates = [sticker(2), sticker(3)]
        assert await poll(rig, checked=checked) == 6.0 > bridge.HOLD_S
        assert await rig.rows("SELECT update_id, state FROM runner.telegram_update") == [(2, store.HELD)]
        assert (await row(rig)).update_offset == 2
        assert await mirror.mirror_once(rig.context, ALICE, 30.0, 2.0) == 6.0
        assert len(rig.bot.sent) == sent
        rig.env.clock.now += 6
        # after the pause the kept update gets its text, then the next one, then the mirror goes on
        assert await poll(rig, checked=checked) == 0.0
        assert await mirror.mirror_once(rig.context, ALICE, 30.0, 2.0) == 2.0
        assert rig.bot.sent[sent:] == [(CHAT, texts.TEXT_ONLY), (CHAT, texts.TEXT_ONLY), (CHAT, "second")]
        assert TOKEN not in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_a_pause_set_during_a_batch_stops_it_before_the_next_update(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-706 section 6: a pause another task sets while the poller handles a batch (the mirror's `429`) ends the
    batch before its next update; that update waits for the end of the pause and gets its fixed text once after it."""

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        guest(rig, monkeypatch)
        checked: dict[str, int] = {}
        assert await poll(rig, checked=checked) == 0.0
        original = inbound.handle

        async def handled_then_paused(
            context: Any, current: Any, found: Any, client: Any, update: Any, *, members: Any
        ) -> str:
            outcome = await original(context, current, found, client, update, members=members)
            bot.pause_of(context, ALICE, BOT_ID).hold(7)  # the mirror got a `429` meanwhile
            return outcome

        monkeypatch.setattr(inbound, "handle", handled_then_paused)
        rig.bot.updates = [sticker(1), sticker(2)]
        assert await poll(rig, checked=checked) == 7.0
        assert rig.bot.sent == [(CHAT, texts.TEXT_ONLY)]
        monkeypatch.setattr(inbound, "handle", original)
        rig.env.clock.now += 7
        assert await poll(rig, checked=checked) == 0.0
        assert rig.bot.sent == [(CHAT, texts.TEXT_ONLY), (CHAT, texts.TEXT_ONLY)]

    run(store_dsn, monkeypatch, body)


def test_a_fetch_between_the_two_reads_never_revokes_the_new_token(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """05-runner.md section 17.8 item 2: the owner replaces the token (same bot) and the fetch of the new version lands
    while the poller opens the old one. The old token's `401` marks `token_revoked` for the version it was opened from,
    not for the new one, so the next pass polls with the new token and the bot does not stay `token_revoked`."""
    new_token = f"{BOT_ID}:FAKE-new-token-not-real-0000000000000"

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        assert await poll(rig) == 0.0
        assert (await row(rig)).state == "ok"
        # the new token is the same bot
        rig.telegram.bots[new_token] = rig.bot
        original, landed = cache._open, list[bool]()

        async def racing(context: Any, owner: str, kind: str, record: object) -> dict[str, Any]:
            opened = await original(context, owner, kind, record)
            if not landed:  # the fetch of version 2 lands right after the old body was opened
                landed.append(True)
                await rig.record(bot_body(token=new_token), version=2)
                del rig.telegram.bots[TOKEN]  # Telegram refuses the old token from now on (`401`)
            return opened

        monkeypatch.setattr(cache, "_open", racing)
        await poll(rig)
        revoked = await row(rig)
        # `token_revoked` for the version the old token came from, though the cache holds version 2 now
        assert (revoked.state, revoked.record_version) == ("token_revoked", 1)
        assert await bot.version(rig.context, ALICE) == 2
        assert await poll(rig) == 0.0  # the record changed: polled again, with the new token
        assert (await row(rig)).state == "ok"
        assert TOKEN not in rig.env.log()
        assert new_token not in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_an_owner_without_a_bot_causes_no_hub_request(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """05-runner.md section 17.8 item 1: the hosted orchestrator of an owner without a cached `telegram_bot` record
    gets no task and no hub request, only the row that remembers its session; once the credential refresh brings the
    record in, the owner is served."""

    async def body(rig: Rig) -> None:
        await rig.session()
        bridge_ = bridge.Bridge(rig.context)
        rig.hub.routed.clear()  # the requests of the rig's own start
        try:
            await bridge_.align()
            assert bridge_.tasks == {}
            remembered = await rig.rows("SELECT owner_id::text, session_id::text FROM runner.telegram_poll")
            assert remembered == [(ALICE, MAIN)]
            assert rig.hub.routed == []
            await rig.record()  # the refresh of the owner's credentials brings the record in
            await bridge_.align()
            assert sorted(bridge_.tasks) == [ALICE]
        finally:
            await bridge_.stop(ALICE)

    run(store_dsn, monkeypatch, body)


def test_without_a_usable_record_nothing_is_polled(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """No record (the unconfigured default): nothing polled, nothing logged. A record that does not have the contract's
    form: nothing polled, the reason logged (never the body)."""

    async def body(rig: Rig) -> None:
        assert await poll(rig) == bridge.IDLE_S  # not served here at all
        await rig.session()
        await bridge.targets(rig.context)
        assert await poll(rig) == bridge.IDLE_S
        assert "record_unavailable" not in rig.env.log()
        await rig.record(bot_body(bot_id=OTHER_BOT_ID))  # the bot_id is not the token's prefix
        await bridge.targets(rig.context)
        assert await poll(rig) == bridge.IDLE_S
        assert "record_unavailable owner=" in rig.env.log()
        assert "reason=invalid" in rig.env.log()
        assert rig.telegram.requests == []
        assert TOKEN not in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_the_status_reaches_the_hub_when_it_changes(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """`{session_id, state, refused, blocked}` when it changed and once after a start; a `403` (the hub means another
    session) retires the owner here, and the poller asks the hub again for it without opening the record until the
    hub takes the status; `404` and an unreachable hub retire nothing."""

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        assert await bridge.report(rig.context, ALICE, force=True)
        assert rig.hub.statuses == []  # `unchecked`: the hub's own state until the device has something to say
        guest(rig, monkeypatch)
        rig.bot.updates = [message(1, "x", user=9999, chat=9999)]
        assert await poll(rig) == 0.0
        # the poller asked before its poll and before the batch (`serving`), with the state `getMe` left: `ok`
        assert rig.hub.statuses == [(ALICE, {"state": "ok", "refused": 0, "blocked": 0})] * 2
        # the stranger's text raised `refused`: higher counters alone wait for the window (`forms.COUNTER_WINDOW_S`)
        assert await bridge.report(rig.context, ALICE)
        assert len(rig.hub.statuses) == 2
        rig.env.clock.now += forms.COUNTER_WINDOW_S
        assert await bridge.report(rig.context, ALICE)
        assert rig.hub.statuses[2:] == [(ALICE, {"state": "ok", "refused": 1, "blocked": 0})]
        assert await bridge.report(rig.context, ALICE)  # unchanged: not sent again
        assert len(rig.hub.statuses) == 3
        assert await bridge.report(rig.context, ALICE, force=True)  # after a start
        assert len(rig.hub.statuses) == 4
        assert await bridge.report(rig.context, BOB)  # no row of that owner
        rig.hub.status_refusals = [(404, {"error": "not_found"})]
        async with rig.env.pool.connection() as conn:
            await store.count(conn, ALICE, blocked=1)
        asked = len(rig.hub.sessions)
        assert await bridge.report(rig.context, ALICE, force=True)  # the counter is held, the status is sent: `404`
        assert len(rig.hub.sessions) == asked + 1
        found = await row(rig)
        assert (found.retired, found.served) == (False, False)
        client = rig.env.sync.client
        original = client.request
        monkeypatch.setattr(client, "request", _unreachable)
        assert not await bridge.report(rig.context, ALICE)
        assert "status_unreachable owner=" in rig.env.log()
        monkeypatch.setattr(client, "request", original)
        await _retire(rig)

    run(store_dsn, monkeypatch, body)


def test_a_stranger_who_floods_the_bot_reaches_the_hub_once_per_window(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-706 section 6 with E-66: the hub audits every counter change, so the device sends higher counters alone at
    most once per `forms.COUNTER_WINDOW_S`. A stranger writes to the bot on every pass (every 5 s, 15 minutes): the
    statuses before each poll (`serving`) and after each pass (`report`) carry the counters last reported in between,
    and the counters change at the hub once per window only. A new state and lower counters go out at once."""

    async def body(rig: Rig) -> None:
        assert forms.COUNTER_WINDOW_S == 300
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        guest(rig, monkeypatch)
        assert await poll(rig) == 0.0  # served: `ok` with the counters 0 (the clock of that report starts the window)
        for update in range(1, 181):
            rig.env.clock.now += 5
            rig.bot.updates = [message(update, "x", user=9999, chat=9999)]
            assert await poll(rig) == 0.0
            assert await bridge.report(rig.context, ALICE)  # the bridge's report after every pass
        assert (await row(rig)).refused == 180
        sent = [status["refused"] for _owner, status in rig.hub.statuses]
        changes = [count for before, count in zip([None, *sent], sent, strict=False) if count != before]
        # the first status after each window carries the counters the device held: the pass before its text was handled
        assert changes == [0, 59, 119, 179]
        assert {status["blocked"] for _owner, status in rig.hub.statuses} == {0}
        assert (await row(rig)).reported == ("ok", 179, 0)
        # a new state sends the counters at once; higher ones alone wait again; lower ones (a reset) go at once
        async with rig.env.pool.connection() as conn:
            await store.set_state(conn, ALICE, "unreachable")
        assert await bridge.report(rig.context, ALICE)
        assert rig.hub.statuses[-1] == (ALICE, {"state": "unreachable", "refused": 180, "blocked": 0})
        taken = len(rig.hub.statuses)
        async with rig.env.pool.connection() as conn:
            await store.count(conn, ALICE, refused=1)
        assert await bridge.report(rig.context, ALICE)
        assert len(rig.hub.statuses) == taken
        async with rig.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.telegram_poll SET refused = 0 WHERE owner_id = %s", (ALICE,))
        assert await bridge.report(rig.context, ALICE)
        assert rig.hub.statuses[-1] == (ALICE, {"state": "unreachable", "refused": 0, "blocked": 0})

    run(store_dsn, monkeypatch, body)


def test_a_row_not_served_sends_its_counters_at_once(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """`bridge.outgoing`: while the row is not `served` (a new session, record or device - the hub's row may hold other
    counters) the counters go out at once, also inside the window; a served row holds higher counters alone."""

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        await rig.served()  # reported `ok`, 0, 0
        await bridge.report(rig.context, ALICE, force=True)
        async with rig.env.pool.connection() as conn:
            await store.count(conn, ALICE, refused=2)
        assert await bridge.report(rig.context, ALICE)  # the first change after a start goes out at once
        assert rig.hub.statuses[-1] == (ALICE, {"state": "ok", "refused": 2, "blocked": 0})
        async with rig.env.pool.connection() as conn:
            await store.count(conn, ALICE, refused=1)
        assert bridge.outgoing(rig.context, await row(rig)) == ("ok", 2, 0)  # held: inside the window
        async with rig.env.pool.connection() as conn:
            await store.unserve(conn, ALICE)
        assert bridge.outgoing(rig.context, await row(rig)) == ("ok", 3, 0)
        assert await bridge.report(rig.context, ALICE)
        assert rig.hub.statuses[-1] == (ALICE, {"state": "ok", "refused": 3, "blocked": 0})
        assert (await row(rig)).served

    run(store_dsn, monkeypatch, body)


def test_two_senders_go_one_at_a_time(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The poller and the mirror both send statuses of one owner. They go one at a time (`bridge._sending`): the second
    status waits until the first one's answer is stored."""

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        await rig.served()
        client = rig.env.sync.client
        original = client.request
        inside: list[int] = []
        overlapped: list[bool] = []
        entered, gate = asyncio.Event(), asyncio.Event()

        async def held(*args: Any, **kwargs: Any) -> Any:
            overlapped.append(bool(inside))
            inside.append(len(overlapped))
            try:
                if len(overlapped) == 1:  # the first status waits for its answer until the test lets it go
                    entered.set()
                    await gate.wait()
                return await original(*args, **kwargs)
            finally:
                inside.pop()

        monkeypatch.setattr(client, "request", held)
        first = asyncio.create_task(bridge.report(rig.context, ALICE, force=True))
        second = asyncio.create_task(bridge.report(rig.context, ALICE, force=True))
        await entered.wait()
        await asyncio.sleep(0.2)
        assert overlapped == [False]  # the second status waits for the lock while the first one's answer is out
        gate.set()
        assert await first
        assert await second
        assert overlapped == [False, False]

    run(store_dsn, monkeypatch, body)


def test_a_state_read_before_a_newer_one_never_follows_it(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each sender reads the owner's row only once it holds the owner's lock (`bridge._reportable` inside
    `bridge._send_status`): the first sender reads `ok` and is held while it checks the cached record, the state moves
    on to `unreachable`, and the second sender - which starts meanwhile - reads it only after the first status went
    out. So the hub gets `ok`, then `unreachable`: an older state never reaches it after a newer one."""

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        await rig.served()
        assert await bridge.report(rig.context, ALICE, force=True)
        taken = len(rig.hub.statuses)
        original = bot.cached
        entered, gate = asyncio.Event(), asyncio.Event()
        looks: list[int] = []

        async def held(context: Any, owner: str) -> Any:
            looks.append(len(looks))
            if len(looks) == 1:  # the first sender has read its row; it waits here until the test lets it go
                entered.set()
                await gate.wait()
            return await original(context, owner)

        monkeypatch.setattr(bot, "cached", held)
        first = asyncio.create_task(bridge.report(rig.context, ALICE, force=True))
        await entered.wait()
        async with rig.env.pool.connection() as conn:
            await store.set_state(conn, ALICE, "unreachable")
        second = asyncio.create_task(bridge.report(rig.context, ALICE, force=True))
        await asyncio.sleep(0.2)
        assert looks == [0]  # the second sender has not read the row yet: it waits for the lock
        gate.set()
        assert await first
        assert await second
        states = [status["state"] for _owner, status in rig.hub.statuses[taken:]]
        assert states == ["ok", "unreachable"]
        assert (await row(rig)).reported[0] == "unreachable"

    run(store_dsn, monkeypatch, body)


def gate_status(monkeypatch: pytest.MonkeyPatch, rig: Rig) -> tuple[asyncio.Event, asyncio.Event]:
    """Hold the next status at the hub's door until the test sets the second event (the first is set once it waits)."""
    client = rig.env.sync.client
    original = client.request
    entered, gate = asyncio.Event(), asyncio.Event()

    async def held(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        await gate.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(client, "request", held)
    return entered, gate


async def newer_session(rig: Rig) -> None:
    """A newer main session of the orchestrator here: `store.serve` puts it into the row (not `served`, not retired),
    a path that does not take the owner's lock."""
    await rig.session(NEWER, created=datetime(2026, 11, 26, tzinfo=UTC))
    await bridge.targets(rig.context)
    found = await row(rig)
    assert (found.retired, found.served, found.session_id) == (False, False, NEWER)


def test_a_late_accept_never_serves_the_session_another_path_moved_to(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A status is out when a newer session takes the row (`store.serve`): the hub's late accept for the former session
    marks nothing served and keeps no counter time (`store.reported` names the session, the record and its version)."""

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        await rig.served()
        async with rig.env.pool.connection() as conn:
            await store.count(conn, ALICE, refused=5)
        entered, gate = gate_status(monkeypatch, rig)
        sent = asyncio.create_task(bridge.report(rig.context, ALICE, force=True))
        await entered.wait()
        await newer_session(rig)
        gate.set()
        assert await sent
        assert rig.hub.statuses[-1] == (ALICE, {"state": "ok", "refused": 5, "blocked": 0})
        assert rig.hub.sessions[-1] == MAIN
        found = await row(rig)
        assert (found.retired, found.served, found.session_id) == (False, False, NEWER)
        assert found.reported == ("ok", 0, 0)
        assert ALICE not in bridge._counted(rig.context)
        assert "status_stale owner=" in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_a_late_403_never_retires_the_session_another_path_moved_to(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A status is out when a newer session takes the row (`store.serve`); the hub refuses the former session with
    `403`. The refusal belonged to that session: the newer one is not retired (`store.retire` names the session, the
    record and its version), and its own status goes to the hub and serves it."""

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        await rig.served()
        rig.hub.status_refusals = [FORBIDDEN]
        entered, gate = gate_status(monkeypatch, rig)
        sent = asyncio.create_task(bridge.report(rig.context, ALICE, force=True))
        await entered.wait()
        await newer_session(rig)
        gate.set()
        assert await sent
        assert rig.hub.sessions[-1] == MAIN
        found = await row(rig)
        assert (found.retired, found.served, found.session_id) == (False, False, NEWER)
        assert "status_stale owner=" in rig.env.log()
        assert await bridge.serving(rig.context, ALICE, backoff()) is None
        found = await row(rig)
        assert (found.retired, found.served, found.session_id) == (False, True, NEWER)
        assert rig.hub.sessions[-1] == NEWER

    run(store_dsn, monkeypatch, body)


async def _unreachable(*_args: Any, **_kwargs: Any) -> Any:
    raise HubTransportError("hub_unreachable")


FORBIDDEN = (403, {"error": "device_not_assigned"})


async def _retire(rig: Rig) -> None:
    rig.hub.status_refusals = [FORBIDDEN]
    assert await bridge.report(rig.context, ALICE)
    found = await row(rig)
    assert (found.retired, found.served, found.session_id) == (True, False, MAIN)  # the only candidate here
    assert "status_refused owner=" in rig.env.log()
    assert "code=device_not_assigned" in rig.env.log()
    calls, asked = len(rig.bot.calls), len(rig.hub.sessions)
    assert await bridge.report(rig.context, ALICE, force=True)  # retired: the report sends nothing, the poller asks
    assert len(rig.hub.sessions) == asked
    rig.hub.status_refusals = [FORBIDDEN]
    assert await poll(rig) == bridge.IDLE_S  # retired and refused again: nothing opened, nothing polled
    assert len(rig.bot.calls) == calls
    assert rig.hub.sessions[asked:] == [MAIN]
    # the same refusal again is counted, not logged again (2026-12-11: every few seconds for the same owner)
    assert rig.env.log().count(f"status_refused owner={ALICE} code=device_not_assigned") == 1
    # the hub takes the status again (its newer orchestrator closed, ADR-706 section 10): served again, polled
    assert await poll(rig) == 0.0
    found = await row(rig)
    assert (found.retired, found.served) == (False, True)
    assert rig.bot.calls[calls:].count("getUpdates") == 1
    assert f"status_accepted owner={ALICE} repeated=1" in rig.env.log()


def test_a_device_whose_session_moved_takes_no_update(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub names another device for the owner while this device's state stays `ok` (no state change, no restart):
    before the poll, or during the long poll, this device asks the hub, stops at its `403` and neither takes nor
    confirms an update, so Telegram keeps every update for the device that serves (05-runner.md section 17.8)."""

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        delivery = guest(rig, monkeypatch)
        assert await poll(rig) == 0.0  # served: `ok`
        assert (await row(rig)).state == "ok"
        # the session moved before the poll: nothing polled at all
        waiting = [message(1, "for the orchestrator")]
        rig.bot.updates = list(waiting)
        rig.hub.status_refusals = [FORBIDDEN]
        polls = rig.bot.calls.count("getUpdates")
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.calls.count("getUpdates") == polls
        found = await row(rig)
        assert (found.retired, found.state, found.update_offset) == (True, "ok", 0)
        rig.hub.status_refusals = [FORBIDDEN]
        assert await poll(rig) == bridge.IDLE_S  # retired: asked again, refused, not polled
        assert rig.bot.calls.count("getUpdates") == polls
        # served again (the hub takes the retired owner's status and the one before the poll), and the session moves
        # during the long poll: the batch is neither handled nor confirmed
        rig.hub.status_refusals = [(200, {}), (200, {}), FORBIDDEN]
        assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.calls.count("getUpdates") == polls + 1
        found = await row(rig)
        assert (found.retired, found.state, found.update_offset) == (True, "ok", 0)
        assert await rig.rows("SELECT * FROM runner.telegram_update") == []
        assert delivery.env.handed == []
        assert rig.bot.sent == []
        assert rig.bot.updates == waiting  # still at Telegram for the device that serves
        assert "status_refused owner=" in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_a_renumbering_of_the_update_ids_restarts_the_offset(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """After a week without an update Telegram chooses the next update ID at random, also below the stored offset, and
    returns those updates for the former offset: the offset starts again at the lowest ID returned, the rows of the
    former numbering are dropped, and the updates are handled - never dropped for good, and no pass runs at once again
    for an answer it settled nothing of."""

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [message(500, "first")]
        assert await poll(rig) == 0.0
        assert (await row(rig)).update_offset == 501
        rig.bot.updates = [message(7, "after a week"), message(8, "and more")]
        rig.bot.renumbered = True
        assert await poll(rig) == 0.0
        assert [text for _session, text in delivery.env.handed] == ["first", "after a week", "and more"]
        assert (await row(rig)).update_offset == 9
        assert sorted(int(r[0]) for r in await rig.rows("SELECT update_id FROM runner.telegram_update")) == [7, 8]
        assert "updates_renumbered owner=" in rig.env.log()
        assert rig.bot.offsets[-1] == 9  # the new offset confirmed at Telegram (`_acknowledge`)
        assert await poll(rig) == 0.0  # nothing new: no update handed twice
        assert len(delivery.env.handed) == 3

    run(store_dsn, monkeypatch, body)


def test_a_fetch_the_cache_refuses_after_a_refused_status_is_not_repeated(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub holds a lower version of the same record, which the cache's rollback guard refuses (`RecordRefused`,
    audited once): every status of the row's record is refused with `409 version_conflict`, but the fetch is not tried
    again while the row names that record and version, so the refusal is audited once, not every pass, and the cached
    record stays; another bridge start tries once again."""

    async def body(rig: Rig) -> None:
        await rig.record(version=3)
        await rig.session()
        await bridge.targets(rig.context)
        guest(rig, monkeypatch)
        assert await poll(rig) == 0.0
        cached = await bot.cached(rig.context, ALICE)
        assert cached is not None
        older = make_record(bot_body(), owner=ALICE, kind=bot.KIND, version=1, record_id=cached[1])
        rig.hub.records[(ALICE, bot.KIND)] = older
        for _ in range(3):
            assert await poll(rig) == bridge.IDLE_S
        assert rig.env.log().count("record_refused owner=") == 1
        assert rig.env.log().count("record_fetch_failed owner=") == 1
        assert "record_replaced owner=" not in rig.env.log()
        assert await bot.cached(rig.context, ALICE) == cached
        assert ALICE in bridge._refused_fetches(rig.context)
        found = bridge.Bridge(rig.context)
        await found.stop(ALICE)
        assert ALICE not in bridge._refused_fetches(rig.context)

    run(store_dsn, monkeypatch, body)


def test_a_lower_version_under_another_id_replaces_the_cached_record(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A disconnect and a new connection whose `404` the device missed: the hub holds a lower version under another ID,
    which the cache's rollback guard (versions only) refuses. The bridge takes it as another record: after the refused
    status it reads the hub's record once, verifies it and puts it in the cached record's place (`cache.replace`), so
    the next pass checks the new record with `getMe` and its status names it, instead of serving the former record for
    good."""

    async def body(rig: Rig) -> None:
        await rig.record(version=3)
        await rig.session()
        await bridge.targets(rig.context)
        guest(rig, monkeypatch)
        assert await poll(rig) == 0.0
        former = await bot.cached(rig.context, ALICE)
        assert former is not None
        connected = make_record(bot_body(), owner=ALICE, kind=bot.KIND, version=1)
        assert connected["header"]["id"] != former[1]
        rig.hub.records[(ALICE, bot.KIND)] = connected
        assert await poll(rig) == bridge.IDLE_S  # its status names the former record: refused, the new one taken
        assert rig.env.log().count("record_refused owner=") == 1
        assert "record_replaced owner=" in rig.env.log()
        assert "record_fetch_failed owner=" not in rig.env.log()
        assert await bot.cached(rig.context, ALICE) == (1, connected["header"]["id"])
        assert ALICE not in bridge._refused_fetches(rig.context)
        calls = len(rig.bot.calls)
        assert await poll(rig) == 0.0
        assert "getMe" in rig.bot.calls[calls:]
        assert rig.hub.checked_records[-1:] == [(connected["header"]["id"], 1)]
        assert (await row(rig)).record_id == connected["header"]["id"]

    run(store_dsn, monkeypatch, body)


def _answers_of_credential_gets(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, answers: dict[int, tuple[int, dict[str, Any]]]
) -> None:
    """The hub double answers the n-th `GET` of the owner's `telegram_bot` record from now on (1: the fetch after the
    refused status, 2: `_replaced`'s read) with `answers[n]` when given."""
    real = rig.hub.route
    count = 0

    def route(method: str, target: str, body: Any) -> tuple[int, dict[str, Any]]:
        nonlocal count
        if method == "GET" and target.endswith(f"/v1/device/credentials/{ALICE}/{bot.KIND}"):
            count += 1
            if count in answers:
                return answers[count]
        return real(method, target, body)

    monkeypatch.setattr(rig.hub, "route", route)


async def _served_then_connected_again(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, dict[str, Any]]:
    """The owner served at version 3, then a new connection at the hub (version 1 under another ID): the cached
    record before and the hub's new one."""
    await rig.record(version=3)
    await rig.session()
    await bridge.targets(rig.context)
    guest(rig, monkeypatch)
    assert await poll(rig) == 0.0
    former = await bot.cached(rig.context, ALICE)
    assert former is not None
    connected = make_record(bot_body(), owner=ALICE, kind=bot.KIND, version=1)
    rig.hub.records[(ALICE, bot.KIND)] = connected
    return former, connected


@pytest.mark.parametrize("answer", [(503, {"error": "unavailable"}), (404, {"error": "not_found"})])
def test_a_replacement_that_fails_for_now_is_tried_again(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, answer: tuple[int, dict[str, Any]]
) -> None:
    """A replacement whose read the hub refuses (`503`, or `404`: the record gone meanwhile) is `LATER`: logged, not
    remembered as refused, and the cached record untouched, so the owner stays served (`targets`) and the next refused
    status tries again and takes the hub's record once it can."""

    async def body(rig: Rig) -> None:
        former, connected = await _served_then_connected_again(rig, monkeypatch)
        _answers_of_credential_gets(rig, monkeypatch, {2: answer})
        assert await poll(rig) == bridge.IDLE_S
        assert "record_replace_later owner=" in rig.env.log()
        assert "record_replaced owner=" not in rig.env.log()
        assert ALICE not in bridge._refused_fetches(rig.context)
        assert await bot.cached(rig.context, ALICE) == former
        assert ALICE in await bridge.targets(rig.context)
        _answers_of_credential_gets(rig, monkeypatch, {})
        assert await poll(rig) == bridge.IDLE_S  # refused again: the replacement goes through this time
        assert await bot.cached(rig.context, ALICE) == (1, connected["header"]["id"])
        assert rig.env.log().count("record_replaced owner=") == 1
        assert "runner.credentials replaced owner=" in rig.env.log()
        assert await poll(rig) == 0.0
        assert rig.hub.checked_records[-1:] == [(connected["header"]["id"], 1)]

    run(store_dsn, monkeypatch, body)


def test_a_replacement_never_rolls_back_a_newer_record_cached_meanwhile(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Between `_replaced`'s read of the hub's record and `cache.replace`, another path (a `refresh_owner` on a change
    notice) caches a newer version of that new record: `replace` finds the cached row moved on from the record it was
    given to replace, changes nothing (`LATER`), and the newer version stays."""

    async def body(rig: Rig) -> None:
        former, connected = await _served_then_connected_again(rig, monkeypatch)
        newer = make_record(bot_body(), owner=ALICE, kind=bot.KIND, version=4, record_id=str(connected["header"]["id"]))
        real = cache.replace

        async def racing(context: Any, owner: str, kind: str, record: Any, cached_id: str) -> bool:
            rig.hub.records[(ALICE, bot.KIND)] = newer
            await cache.fetch(context, owner, kind)  # the newer version, cached by another path
            return await real(context, owner, kind, record, cached_id)

        monkeypatch.setattr(cache, "replace", racing)
        assert await poll(rig) == bridge.IDLE_S
        assert "record_replace_later owner=" + ALICE + " reason=cache_moved" in rig.env.log()
        assert "record_replaced owner=" not in rig.env.log()
        assert await bot.cached(rig.context, ALICE) == (4, connected["header"]["id"])
        assert await bot.cached(rig.context, ALICE) != former
        assert ALICE not in bridge._refused_fetches(rig.context)

    run(store_dsn, monkeypatch, body)


def test_a_replacement_the_cache_refuses_is_not_tried_again(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub's record of another ID does not verify (an author the reader's rule does not admit): `KEPT`, the cached
    record stays and the row is remembered as refused, so the refusal is not repeated every pass."""

    async def body(rig: Rig) -> None:
        former, _connected = await _served_then_connected_again(rig, monkeypatch)
        foreign = make_record(bot_body(), owner=ALICE, kind=bot.KIND, version=1, author="bob")
        _answers_of_credential_gets(rig, monkeypatch, {2: (200, {"record": foreign})})
        assert await poll(rig) == bridge.IDLE_S
        assert "record_replace_refused owner=" in rig.env.log()
        assert await bot.cached(rig.context, ALICE) == former
        assert ALICE in bridge._refused_fetches(rig.context)
        assert rig.env.log().count("record_fetch_failed owner=") == 1

    run(store_dsn, monkeypatch, body)


def test_nothing_to_replace_without_a_runtime_or_a_cached_record(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the sync runtime or without a cached record there is nothing to replace now: `LATER`, logged."""

    async def body(rig: Rig) -> None:
        await rig.record()
        with monkeypatch.context() as patched:
            patched.setattr(bridge, "runtime", lambda _context: None)
            assert await bridge._replaced(rig.context, ALICE) == bridge.LATER
        await cache.purge(rig.context, ALICE, bot.KIND)
        assert await bridge._replaced(rig.context, ALICE) == bridge.LATER
        assert "record_replace_later owner=" + ALICE + " reason=no_runtime" in rig.env.log()
        assert "record_replace_later owner=" + ALICE + " reason=nothing_cached" in rig.env.log()
        assert await bot.cached(rig.context, ALICE) is None

    run(store_dsn, monkeypatch, body)


def test_without_the_hubs_word_nothing_is_polled(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nobody serves (`404`: no open hosted orchestrator, or its newest session has no device yet) or the hub cannot be
    reached: the poll is skipped (the wait, or the backoff), nothing is retired, and the next pass asks again."""

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        guest(rig, monkeypatch)
        rig.bot.updates = [message(1, "hello")]
        rig.hub.status_refusals = [(404, {"error": "not_found"})]
        assert await poll(rig) == bridge.IDLE_S
        assert "getUpdates" not in rig.bot.calls
        assert not (await row(rig)).retired
        client = rig.env.sync.client
        original = client.request
        monkeypatch.setattr(client, "request", _unreachable)
        wait = backoff()
        assert await poll(rig, wait=wait) == 1.0
        assert await poll(rig, wait=wait) == 2.0
        assert "getUpdates" not in rig.bot.calls
        monkeypatch.setattr(client, "request", original)
        assert await poll(rig, wait=wait) == 0.0  # the hub took the status: polled and handled
        assert rig.bot.calls.count("getUpdates") == 2  # the long poll and the confirmation of the settled update
        assert (await row(rig)).update_offset == 2
        async with rig.env.pool.connection() as conn:
            await store.set_state(conn, ALICE, "unchecked")
        assert await bridge.serving(rig.context, ALICE, wait) == bridge.IDLE_S  # no status to send

    run(store_dsn, monkeypatch, body)


def test_another_bot_starts_its_updates_afresh(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Telegram numbers updates per bot: a record with another bot sets the offset back to 0 and forgets the update
    rows of the former bot, so no update of the new bot is skipped or taken for an old one; a new version of the same
    bot keeps both."""

    async def body(rig: Rig) -> None:
        other = rig.telegram.add(OTHER_TOKEN, OTHER_BOT_ID)
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [message(7, "x", user=9999, chat=9999)]
        assert await poll(rig) == 0.0
        assert ((await row(rig)).update_offset, (await row(rig)).refused) == (8, 1)
        assert await rig.rows("SELECT update_id, state FROM runner.telegram_update") == [(7, store.REFUSED)]
        other.updates = [message(3, "to the new bot")]
        await rig.record(bot_body(OTHER_TOKEN, OTHER_BOT_ID), version=2)
        assert await poll(rig) == 0.0
        assert other.offsets == [0, 4]  # the long poll, and the confirmation of the settled update
        assert delivery.env.handed == [(MAIN, "to the new bot")]
        found = await row(rig)
        # the counters belong to the bot: the hub's row of the new bot starts at 0 as well
        assert (found.bot_id, found.update_offset, found.refused, found.blocked) == (OTHER_BOT_ID, 4, 0, 0)
        assert await rig.rows("SELECT update_id, state FROM runner.telegram_update") == [(3, store.ACCEPTED)]
        await rig.record(bot_body(OTHER_TOKEN, OTHER_BOT_ID), version=3)  # the same bot again
        assert await poll(rig) == 0.0
        assert other.offsets[-1] == 4
        assert (await row(rig)).update_offset == 4

    run(store_dsn, monkeypatch, body)


def test_a_second_owners_bot_and_chats_are_never_served_with_the_first_owners_session(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(rig: Rig) -> None:
        other = rig.telegram.add(OTHER_TOKEN, OTHER_BOT_ID)
        await rig.record()
        linked = [{"user_id": 6001, "chat_id": 6001, "linked_at": "2026-11-21T12:00:00.000Z"}]
        await rig.record(bot_body(OTHER_TOKEN, OTHER_BOT_ID, linked), owner=BOB, author="bob")
        await rig.session()
        await rig.session(BOB_MAIN, owner=BOB, task=BOB_TASK, org=BOB_ORG, wg=BOB_WG)
        await bridge.targets(rig.context)
        delivery = guest(rig, monkeypatch)
        rig.bot.updates = [message(1, "from alice"), message(2, "bob into alice's bot", user=6001, chat=6001)]
        other.updates = [message(1, "from bob", user=6001, chat=6001), message(2, "alice into bob's bot")]
        assert await poll(rig, ALICE) == 0.0
        assert await poll(rig, BOB) == 0.0
        assert delivery.env.handed == [(MAIN, "from alice"), (BOB_MAIN, "from bob")]
        assert (await row(rig, ALICE)).refused == 1
        assert (await row(rig, BOB)).refused == 1
        assert rig.bot.calls.count("getUpdates") == 2  # each: the long poll and the confirmation of its own batch
        assert other.calls.count("getUpdates") == 2
        await rig.output("for alice only", "m1")
        await rig.output("for bob only", "m1", sid=BOB_MAIN)
        assert await mirror.mirror_once(rig.context, ALICE, 30.0, 2.0) == 2.0
        assert await mirror.mirror_once(rig.context, BOB, 30.0, 2.0) == 2.0
        assert rig.bot.sent == [(CHAT, "for alice only")]
        assert other.sent == [(6001, "for bob only")]

    run(store_dsn, monkeypatch, body)


def test_the_owners_tasks(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """`align` starts a poller and a mirror per served owner and stops those of an owner no longer served; a pass that
    fails is logged and waits the backoff; the status follows every pass; `run` aligns until the daemon stops."""

    async def body(rig: Rig) -> None:
        found = bridge.bridge_for(rig.context)
        assert bridge.bridge_for(rig.context) is found
        passes: list[str] = []
        stop = asyncio.Event()

        async def poll_pass(owner: str, wait: Backoff) -> float:
            passes.append(owner)
            if len(passes) == 1:
                raise RuntimeError("one bad pass")
            if len(passes) >= 3:
                stop.set()
                await asyncio.Event().wait()
            return 0.0

        async def mirror_pass(owner: str, wait: Backoff) -> float:
            await asyncio.Event().wait()
            return 0.0

        monkeypatch.setattr(found, "poll_pass", poll_pass)
        monkeypatch.setattr(found, "mirror_pass", mirror_pass)
        await rig.record()
        await rig.session()
        await reconcile.step(cast(Any, SimpleNamespace(context=rig.context)))
        await asyncio.wait_for(stop.wait(), 5)
        assert sorted(found.tasks) == [ALICE]
        assert "pass_failed owner=" in rig.env.log()
        assert "error=RuntimeError" in rig.env.log()
        assert ALICE in found.reported
        await found.align()  # unchanged: the running tasks stay
        assert len(found.tasks[ALICE]) == 2
        async with rig.env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.telegram_poll")
            await conn.execute("UPDATE runner.session SET depth = 1")  # no hosted orchestrator here any more
        await found.align()
        assert found.tasks == {}

        async def failing() -> list[str]:
            raise RuntimeError("store down")

        monkeypatch.setattr(bridge, "targets", lambda _context: failing())
        monkeypatch.setattr(bridge, "TICK_S", 0.01)
        rig.context.stopping = asyncio.Event()
        runner = asyncio.create_task(tasks.run_bridge(rig.context))
        await asyncio.sleep(0.05)
        rig.context.stopping.set()
        await asyncio.wait_for(runner, 5)
        assert "align_failed error=RuntimeError" in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_run_stops_the_owners_tasks_with_the_daemon(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        found = bridge.bridge_for(rig.context)
        started = asyncio.Event()

        async def pass_(owner: str, wait: Backoff) -> float:
            started.set()
            return 60.0

        async def unreachable_hub(_context: Any, _owner: str, *, force: bool = False) -> bool:
            return False  # the hub could not be reached: the report after the start is due again

        monkeypatch.setattr(found, "poll_pass", pass_)
        monkeypatch.setattr(found, "mirror_pass", pass_)
        monkeypatch.setattr(bridge, "report", unreachable_hub)
        monkeypatch.setattr(rig.context.host, "sleep", lambda _s: asyncio.Event().wait())
        await rig.record()
        await rig.session()
        rig.context.stopping = asyncio.Event()
        runner = asyncio.create_task(found.run())
        await asyncio.wait_for(started.wait(), 5)
        rig.context.stopping.set()
        await asyncio.wait_for(runner, 5)
        assert found.tasks == {}
        assert found.reported == set()
        # an alignment after the daemon began to stop (a reconcile run) starts nothing again
        await found.align()
        assert found.tasks == {}

    run(store_dsn, monkeypatch, body)


def test_the_stop_waits_for_an_alignment_that_runs(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """`run` stops the owners' tasks under the lock of `align`: an alignment still running (the reconcile step) ends
    first, and what it started is stopped with the rest."""

    async def body(rig: Rig) -> None:
        found = bridge.bridge_for(rig.context)

        async def pass_(owner: str, wait: Backoff) -> float:
            return 60.0

        monkeypatch.setattr(found, "poll_pass", pass_)
        monkeypatch.setattr(found, "mirror_pass", pass_)
        monkeypatch.setattr(rig.context.host, "sleep", lambda _s: asyncio.Event().wait())
        await rig.record()
        await rig.session()
        rig.context.stopping = asyncio.Event()
        rig.context.stopping.set()  # the daemon stops right away: `run` only stops the tasks
        await found.aligning.acquire()  # an alignment that is still running

        async def forever() -> None:
            await asyncio.Event().wait()

        found.tasks[ALICE] = [asyncio.create_task(forever())]  # the tasks it started
        runner = asyncio.create_task(found.run())
        await asyncio.sleep(0.05)
        assert not runner.done()  # waits for the alignment
        assert ALICE in found.tasks
        found.aligning.release()
        await asyncio.wait_for(runner, 5)
        assert found.tasks == {}

    run(store_dsn, monkeypatch, body)


def test_the_passes_of_an_owner(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The bridge's passes: the poller's, and the mirror's, which turns a revoked token into `token_revoked` and a
    record that cannot be used into a wait."""

    async def body(rig: Rig) -> None:
        found = bridge.bridge_for(rig.context)
        await rig.session()
        async with rig.env.pool.connection() as conn:
            # a row whose record is not there (yet): `targets` makes none, a row left from an earlier record is one
            await store.serve(conn, ALICE, MAIN, datetime(2026, 11, 25, tzinfo=UTC))
            first = await store.poll(conn, ALICE)
            assert first is not None
            assert await store.reported(conn, first, ("ok", 0, 0))  # the hub took a status with the session: served
        assert await found.poll_pass(ALICE, backoff()) == bridge.IDLE_S  # no record
        assert await found.mirror_pass(ALICE, backoff()) == bridge.IDLE_S
        await rig.record()
        await bridge.targets(rig.context)
        await rig.served()
        await rig.output("hello", "m1")
        rig.bot.scripted["sendMessage"] = [refusal(401, "Unauthorized")]
        assert await found.mirror_pass(ALICE, backoff()) == bridge.IDLE_S
        assert (await row(rig)).state == "token_revoked"
        assert await found.mirror_pass(ALICE, backoff()) == bridge.IDLE_S  # stopped until the record changes
        assert rig.bot.calls == ["sendMessage"]
        # the record is gone at the hub and from the cache while the owner's row stays: both passes wait, nothing logged
        del rig.hub.records[(ALICE, bot.KIND)]
        await rig.rows("DELETE FROM runner.credential_cache WHERE owner_id = %s RETURNING owner_id", ALICE)
        assert await found.poll_pass(ALICE, backoff()) == bridge.IDLE_S
        assert await found.mirror_pass(ALICE, backoff()) == bridge.IDLE_S
        assert "record_unavailable" not in rig.env.log()
        assert rig.bot.calls == ["sendMessage"]

    run(store_dsn, monkeypatch, body)


def test_the_token_is_never_kept(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The canary token reaches no log line, no row of the bridge, no status, no request to the hub and no audit; the
    texts of the chat reach no row either."""

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        guest(rig, monkeypatch)
        rig.bot.scripted["getUpdates"] = [refusal(409, f"Conflict with {TOKEN}"), refusal(401, f"bad token {TOKEN}")]
        assert await poll(rig) == 1.0
        assert await poll(rig) == bridge.IDLE_S
        await rig.record(version=2)
        rig.bot.updates = [message(1, "a confidential text"), message(2, "x", user=9999, chat=9999)]
        assert await poll(rig) == 0.0
        await rig.output("a confidential answer", "m1")
        assert await mirror.mirror_once(rig.context, ALICE, 30.0, 2.0) == 2.0
        assert await bridge.report(rig.context, ALICE, force=True)
        kept: list[object] = [rig.env.log(), rig.hub.statuses, await rig.env.audits(), *rig.hub.requests]
        for table in ("telegram_poll", "telegram_update", "telegram_out", "telegram_notice"):
            kept += await rig.rows(f"SELECT * FROM runner.{table}")
        dump = repr(kept)
        assert TOKEN not in dump
        assert TOKEN.split(":")[1] not in dump
        assert "confidential" not in dump

    run(store_dsn, monkeypatch, body)


def test_the_wiring() -> None:
    """The area registers its device request handler, its daemon task and its reconcile step (ADR-027 section 4); the
    link's expiry is the hub's."""
    assert registry.request_handlers()[linking.KIND] is linking.handle
    assert "telegram" in {spec.name for spec in registry.tasks()}
    assert ("telegram", 75) in {(step.name, step.order) for step in registry.reconcile_steps()}
    assert service.expiry(linking.KIND) == 600 == hub_requests.TTL_BY_KIND[linking.KIND].total_seconds()


def test_the_fixed_texts() -> None:
    """English, then German, in one message; within one Telegram message; no address, no host - but the link of a page,
    on a last line of its own, once a text that sends the owner there is sent (`with_page`)."""
    for text in texts.ALL:
        english, german = text.split("\n\n")
        assert english
        assert german
        assert len(text) < 4096
        assert "http" not in text
        assert "://" not in text
        assert "@" not in text
        assert ".swiss" not in text
    for text in texts.VISIT:
        assert '"Orchestrator"' in text
        sent = texts.with_page(text, "https://hub.example")
        assert sent == f"{text}\n\nhttps://hub.example/orchestrator"
        assert texts.fixed(sent)
        assert texts.with_page(text, None) == text
    assert set(texts.ALL) >= set(texts.LINKS) == {*texts.VISIT, texts.NO_CREDIT}
    credit = texts.with_page(texts.NO_CREDIT, "https://hub.example")
    assert credit == f"{texts.NO_CREDIT}\n\nhttps://hub.example/settings#billing"
    assert texts.fixed(credit)
    assert texts.with_page(texts.KEPT, "https://hub.example") == texts.KEPT
    assert not texts.fixed(None)
    assert not texts.fixed("a text of the orchestrator\n\nhttps://hub.example/orchestrator")
    # a kept message is never asked for again, and each text names the bound it is kept for
    for text in (*texts.LINKS, texts.KEPT, texts.KEPT_LAST):
        assert "it again" not in text
        assert "noch einmal" not in text
        assert text.count("23 ") == 2
    assert inbound.KEPT_MAX_S == 23 * 3600
    assert "end-to-end" in texts.NOTICE
    assert BOT_ID
    assert USER
    assert TOKEN


def test_every_status_names_the_record_it_belongs_to(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every status names the record and the version it belongs to (`record_id`, `record_version`), and `ok` also the
    bot `getMe` confirmed for that version. The hub refuses a status of an older version than its own (`409
    version_conflict`), whatever its state - so a late `token_revoked` of a former token never replaces the hub's
    `unchecked` of a newer one -: the row is not `served` until the hub takes a status again, and once the newer version
    is cached the next pass checks it with `getMe` and reports `ok` for it."""

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        guest(rig, monkeypatch)
        cached = await bot.cached(rig.context, ALICE)
        assert cached is not None
        version, record_id = cached
        assert await poll(rig) == 0.0
        assert rig.hub.checked_records == [(record_id, version)]
        assert rig.hub.confirmed == [BOT_ID]
        async with rig.env.pool.connection() as conn:
            await store.set_state(conn, ALICE, "unreachable")
        assert await bridge.report(rig.context, ALICE)
        assert (rig.hub.checked_records[-1], rig.hub.confirmed[-1]) == ((record_id, 1), None)  # no `bot_id`
        assert rig.hub.statuses[-1] == (ALICE, {"state": "unreachable", "refused": 0, "blocked": 0})
        # the owner wrote version 2 (a new token of the same bot); the device has not fetched it yet
        newer = make_record(bot_body(), owner=ALICE, kind=bot.KIND, version=2, record_id=record_id)
        rig.hub.records[(ALICE, bot.KIND)] = newer
        taken = len(rig.hub.statuses)
        async with rig.env.pool.connection() as conn:
            await store.set_state(conn, ALICE, "token_revoked")  # learned with the token of version 1
        assert await bridge.report(rig.context, ALICE)
        assert rig.hub.checked_records[-1:] == [(record_id, 1)]
        assert len(rig.hub.statuses) == taken  # refused: the hub keeps its state of version 2
        assert "code=version_conflict" in rig.env.log()
        assert not (await row(rig)).served
        async with rig.env.pool.connection() as conn:
            await store.set_state(conn, ALICE, "ok")
        assert await bridge.report(rig.context, ALICE)
        assert rig.hub.checked_records[-1:] == [(record_id, 1)]
        found = await row(rig)
        assert (found.served, found.retired, found.reported[0]) == (False, False, "unreachable")
        await cache.fetch(rig.context, ALICE, bot.KIND)
        calls = len(rig.bot.calls)
        assert await poll(rig) == 0.0
        assert rig.bot.calls[calls] == "getMe"
        assert rig.hub.checked_records[-1:] == [(record_id, 2)]
        found = await row(rig)
        assert (found.served, found.confirmed_version, found.reported[0]) == (True, 2, "ok")

    run(store_dsn, monkeypatch, body)


def test_a_revoked_former_token_leaves_the_newer_record_unchecked(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mirror holds the token of version 1 when the poller takes version 2, and Telegram then refuses the former
    token (`401`): the row of version 2 stays `unchecked` - its own `getMe` decides -, so no `token_revoked` of the
    former token is reported for the newer record (the status names the row's record)."""

    async def body(rig: Rig) -> None:
        found = bridge.bridge_for(rig.context)
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        await rig.served()
        cached = await bot.cached(rig.context, ALICE)
        assert cached is not None
        await rig.output("hello", "m1")
        rig.bot.scripted["sendMessage"] = [refusal(401, "Unauthorized")]
        original = mirror.pending

        async def moved(*args: Any, **kwargs: Any) -> mirror.Due:
            async with rig.env.pool.connection() as conn:  # the poller takes version 2 meanwhile
                await store.set_record(conn, ALICE, 2, BOT_ID, cached[1])
            return await original(*args, **kwargs)

        monkeypatch.setattr(mirror, "pending", moved)
        assert await found.mirror_pass(ALICE, backoff()) == bridge.IDLE_S
        assert rig.bot.calls == ["sendMessage"]
        current = await row(rig)
        assert (current.state, current.record_version) == ("unchecked", 2)
        assert await bridge.report(rig.context, ALICE, force=True)
        assert rig.hub.sessions == []  # `unchecked` is never reported

    run(store_dsn, monkeypatch, body)


def test_the_mirrors_backoff_starts_again_after_a_pass(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A mirror pass that ran through resets its backoff, so the next failure waits the first step again; a pass that
    found the token revoked or the record unusable resets nothing."""

    async def body(rig: Rig) -> None:
        found = bridge.bridge_for(rig.context)
        wait = backoff()
        assert (wait.next(), wait.next()) == (1.0, 2.0)
        assert await found.mirror_pass(ALICE, wait) == bridge.IDLE_S  # no row: nothing to mirror, the pass ran
        assert wait.next() == 1.0
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        await rig.served()
        await rig.output("hello", "m1")
        rig.bot.scripted["sendMessage"] = [refusal(401, "Unauthorized")]
        assert await found.mirror_pass(ALICE, wait) == bridge.IDLE_S  # `Revoked`: no reset
        assert (await row(rig)).state == "token_revoked"
        assert wait.next() == 2.0  # the step after the one above: not started again

    run(store_dsn, monkeypatch, body)


def test_a_stopped_owner_is_checked_and_reported_afresh(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """`stop` forgets the version `getMe` confirmed, the report after the start and the time the hub last took higher
    counters: when the owner is served here again, the first pass checks the token with `getMe`, the status is sent at
    once (`force`) and higher counters are not held by a window of the former service."""

    async def body(rig: Rig) -> None:
        found = bridge.bridge_for(rig.context)
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        guest(rig, monkeypatch)
        assert await found.poll_pass(ALICE, backoff()) == 0.0
        found.reported.add(ALICE)
        bridge._counted(rig.context)[ALICE] = rig.env.clock.now
        assert found.checked == {ALICE: 1}
        await found.stop(ALICE)
        assert (found.checked, found.reported) == ({}, set())
        assert ALICE not in bridge._counted(rig.context)
        calls = len(rig.bot.calls)
        assert await found.poll_pass(ALICE, backoff()) == 0.0
        assert rig.bot.calls[calls] == "getMe"

    run(store_dsn, monkeypatch, body)


def test_the_counters_stop_at_the_bound_the_hub_takes(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The counters `refused` and `blocked` stop at 2^31-1, the bound of the hub's status contract."""

    async def body(rig: Rig) -> None:
        await rig.record()
        await rig.session()
        await bridge.targets(rig.context)
        async with rig.env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.telegram_poll SET refused = %s, blocked = %s", (store.COUNTER_MAX - 1, store.COUNTER_MAX)
            )
            await store.count(conn, ALICE, refused=5, blocked=1)
        found = await row(rig)
        assert (found.refused, found.blocked) == (store.COUNTER_MAX, store.COUNTER_MAX)

    run(store_dsn, monkeypatch, body)
