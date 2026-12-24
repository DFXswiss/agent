"""ADR-706 section 3: a Telegram account is linked by `/start <code>` while the owner's `telegram.link` request is
open.

The request is sealed by the user and processed by the runner's real request service; the record's next version is
written to the credential hub (author signature, `expected_version`, the current `CK` epoch, an active request of the
owner) and opened again with the owner's `CK`, independently of the code under test.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_hub.telegram import routes as hub_routes
from agent_runner.credentials import cache
from agent_runner.crypto import credential as credential_format
from agent_runner.crypto.encoding import parse_json
from agent_runner.requests.service import service_for
from agent_runner.sessions.records import time_text
from agent_runner.sync.backoff import Backoff
from agent_runner.sync.runtime import runtime
from agent_runner.telegram import bot, bridge, forms, inbound, linking, store, texts

from ..credentials.kit import ALICE, WALL, ck, make_record, seal_request
from .support import CHAT, LINKED_AT, MAIN, USER, Rig, bot_body, guest, message, page, refusal, run

CODE = "ABCD2345"
NEW_USER = 6001


async def ready(rig: Rig, body: dict[str, Any] | None = None) -> None:
    await rig.record(body)
    await rig.session()
    await bridge.targets(rig.context)


async def open_link(rig: Rig, body: dict[str, Any] | None = None, ts: float = WALL) -> str:
    """Send the owner's `telegram.link` and let the device's request service take it."""
    request_id = rig.hub.add_request(
        seal_request(linking.KIND, body if body is not None else {"code_hash": forms.code_hash(CODE)}, ts=ts)
    )
    service = service_for(rig.context)
    assert service is not None
    await service.process(request_id)
    for _ in range(50):
        if ALICE in linking.links(rig.context) or request_id not in service.flows:
            break
        await asyncio.sleep(0)
    return request_id


async def poll(rig: Rig) -> float:
    return await bridge.poll_once(rig.context, ALICE, Backoff(random=lambda: 0.5), {})


def accounts(rig: Rig) -> list[dict[str, Any]]:
    record = rig.hub.records[(ALICE, bot.KIND)]
    author = rig.hub.device_public if record["header"]["author"] == rig.hub.device_id else None
    assert author is not None
    body = cast(dict[str, Any], parse_json(credential_format.open_credential(ck(ALICE), record, author)))
    assert (body["token"], body["bot_id"]) == (bot_body()["token"], bot_body()["bot_id"])  # unchanged
    return cast(list[dict[str, Any]], body["accounts"])


async def row(rig: Rig) -> store.Poll:
    async with rig.env.pool.connection() as conn:
        found = await store.poll(conn, ALICE)
    assert found is not None
    return found


async def states(rig: Rig) -> dict[int, str]:
    rows = await rig.rows("SELECT update_id, state FROM runner.telegram_update")
    return {int(r[0]): str(r[1]) for r in rows}


def test_the_right_code_links_once(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        request_id = await open_link(rig)
        rig.bot.updates = [
            message(1, f"/start {CODE[:4]}-{CODE[4:].lower()}", user=NEW_USER, chat=NEW_USER, chat_type="group"),
            message(2, f"/start {CODE}", user=NEW_USER, chat=NEW_USER, is_bot=True),
            message(3, f"/start {CODE[:4]}-{CODE[4:].lower()}", user=NEW_USER, chat=NEW_USER),
            message(4, f"/start {CODE}", user=NEW_USER, chat=NEW_USER),  # the same code again: links nothing
            message(5, "now linked", user=NEW_USER, chat=NEW_USER),  # in the same batch as the link
        ]
        assert await poll(rig) == 0.0
        assert rig.hub.bodies(request_id) == [{"step": "done"}]
        assert rig.hub.records[(ALICE, bot.KIND)]["header"]["version"] == 2
        assert accounts(rig) == [
            {"user_id": USER, "chat_id": CHAT, "linked_at": LINKED_AT},
            {"user_id": NEW_USER, "chat_id": NEW_USER, "linked_at": time_text(WALL)},
        ]
        assert rig.bot.sent == [(NEW_USER, texts.NOTICE)]
        # the link ended the batch: the rest waits, unconfirmed, for the pass that reads the record with the account
        assert await states(rig) == {1: store.REFUSED, 2: store.REFUSED, 3: store.ANSWERED}
        assert (await row(rig)).update_offset == 4
        assert ALICE not in linking.links(rig.context)
        # the next pass judges them with the new account: the same code again links nothing and is answered with
        # nothing (a linked account's `/start`), and the text reaches the orchestrator
        assert await poll(rig) == 0.0
        found = await states(rig)
        assert (found[4], found[5]) == (store.ANSWERED, store.ACCEPTED)
        assert delivery.env.handed == [(MAIN, "now linked")]
        assert rig.bot.sent == [(NEW_USER, texts.NOTICE)]
        # linked again (a new chat of the same account): the notice is not sent a second time
        request_id = await open_link(rig)
        rig.bot.updates = [message(6, f"/start {CODE}", user=NEW_USER, chat=NEW_USER + 1)]
        assert ALICE in linking.links(rig.context)
        assert await poll(rig) == 0.0
        assert rig.hub.bodies(request_id) == [{"step": "done"}]
        assert [a["chat_id"] for a in accounts(rig) if a["user_id"] == NEW_USER] == [NEW_USER + 1]
        assert rig.bot.sent == [(NEW_USER, texts.NOTICE)]

    run(store_dsn, monkeypatch, body)


def test_a_code_behind_a_kept_message_links_and_the_new_chat_is_kept_too(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-706 section 4, amendment of 2026-12-24: a `/start <code>` does not wait behind a kept message; what the new
    account writes after it is judged with the new record, kept, and handed over after the first message."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        await rig.state(MAIN, "stopped")
        request_id = await open_link(rig)
        rig.bot.updates = [
            message(1, "first"),
            message(2, f"/start {CODE}", user=NEW_USER, chat=NEW_USER),
            message(3, "from the new chat", user=NEW_USER, chat=NEW_USER),
        ]
        assert await poll(rig) == 0.0
        assert rig.hub.bodies(request_id) == [{"step": "done"}]
        assert rig.bot.sent == [(CHAT, page(texts.NOT_RUNNING)), (NEW_USER, texts.NOTICE)]
        assert await states(rig) == {1: store.HELD, 2: store.ANSWERED}
        for _ in range(2):
            assert await poll(rig) == bridge.IDLE_S
        assert rig.bot.sent[2:] == [(NEW_USER, page(texts.NOT_RUNNING))]  # its first word of the reason
        assert await states(rig) == {1: store.HELD, 2: store.ANSWERED, 3: store.HELD}
        await rig.state(MAIN, "idle")
        assert await poll(rig) == 0.0
        assert delivery.env.handed == [(MAIN, "first"), (MAIN, "from the new chat")]
        assert (await row(rig)).update_offset == 4

    run(store_dsn, monkeypatch, body)


def test_a_failed_re_read_after_a_link_holds_the_poll_until_the_record_is_in(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-706 section 3: the re-read of the record after the link fails and the hub sends the writing device no
    change notice; the next pass fetches the version the link wrote first, waits without a `getUpdates` while that fails
    too, and the new account's first text is delivered once the record is in - never refused with the older record."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        request_id = await open_link(rig)
        original = rig.hub.put

        def put(owner: str, kind: str, written: Any) -> tuple[int, dict[str, Any]]:
            answer = original(owner, kind, written)
            rig.hub.get_refusals = [(503, {"error": "unavailable"})]  # the re-read after the write fails
            return answer

        monkeypatch.setattr(rig.hub, "put", put)
        rig.bot.updates = [
            message(1, f"/start {CODE}", user=NEW_USER, chat=NEW_USER),
            message(2, "my first text", user=NEW_USER, chat=NEW_USER),
        ]
        assert await poll(rig) == 0.0
        monkeypatch.setattr(rig.hub, "put", original)
        assert rig.hub.bodies(request_id) == [{"step": "done"}]
        assert await bot.version(rig.context, ALICE) == 1  # the cache still holds the version before the link
        assert (await row(rig)).linked_version == 2
        calls = len(rig.bot.calls)
        rig.hub.get_refusals = [(503, {"error": "unavailable"})]
        assert await poll(rig) == bridge.HOLD_S
        assert rig.bot.calls[calls:] == []  # no `getUpdates`, nothing judged
        assert "record_behind_link owner=" in rig.env.log()
        assert 2 not in await states(rig)
        assert await poll(rig) == 0.0
        assert await bot.version(rig.context, ALICE) == 2
        assert (await states(rig))[2] == store.ACCEPTED
        assert delivery.env.handed == [(MAIN, "my first text")]
        # the record is in: the next pass fetches nothing first
        assert await poll(rig) == 0.0

    run(store_dsn, monkeypatch, body)


def test_a_newer_record_or_a_deleted_one_ends_the_wait_for_the_linked_version(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def linked_to(rig: Rig, record_id: str, version: int) -> store.Poll:
        async with rig.env.pool.connection() as conn:
            await store.linked(conn, ALICE, record_id, version)
        return await row(rig)

    async def body(rig: Rig) -> None:
        await ready(rig)
        record_id = str(rig.hub.records[(ALICE, bot.KIND)]["header"]["id"])
        await linked_to(rig, record_id, 3)
        found = await linked_to(rig, record_id, 2)  # never moves back for the same record
        assert (found.linked_version, found.linked_record) == (3, record_id)
        # the hub still names an older version of that record: the pass waits
        assert await bridge._behind_link(rig.context, ALICE, found) is True
        assert (await row(rig)).linked_version == 3
        # the record was deleted meanwhile (purged here too): nothing to wait for, and the wait ends for good
        del rig.hub.records[(ALICE, bot.KIND)]
        await cache.purge(rig.context, ALICE, bot.KIND)
        assert await bridge._behind_link(rig.context, ALICE, found) is False
        assert ((await row(rig)).linked_version, (await row(rig)).linked_record) == (None, None)
        assert await bridge._behind_link(rig.context, ALICE, await row(rig)) is False
        # another record of the owner replaces the linked one (a link to a new record after a reconnect)
        found = await linked_to(rig, record_id, 5)
        found = await linked_to(rig, "01930000-0000-7000-8000-0000000000aa", 2)
        assert (found.linked_version, found.linked_record) == (2, "01930000-0000-7000-8000-0000000000aa")
        # nothing cached and the hub unreachable: the pass waits
        rig.hub.get_refusals = [(503, {"error": "unavailable"})]
        assert await bridge._behind_link(rig.context, ALICE, found) is True

    run(store_dsn, monkeypatch, body)


def test_a_disconnect_and_a_new_connection_after_a_link_poll_again(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """05-runner.md section 17.8 item 3: a link wrote version 2; the owner deletes the record and connects again (a new
    record at version 1): the next pass polls - the wait for version 2 belongs to the deleted record only."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        await open_link(rig)
        rig.bot.updates = [message(1, f"/start {CODE}", user=NEW_USER, chat=NEW_USER)]
        assert await poll(rig) == 0.0
        assert (await row(rig)).linked_version == 2
        assert await bot.version(rig.context, ALICE) == 2
        del rig.hub.records[(ALICE, bot.KIND)]
        await cache.purge(rig.context, ALICE, bot.KIND)  # the device's purge after the hint of the deletion
        await rig.record()  # a new record (another ID) at version 1
        calls = len(rig.bot.calls)
        rig.bot.updates = [message(2, "after the reconnect")]
        assert await poll(rig) == 0.0
        assert "getUpdates" in rig.bot.calls[calls:]
        assert ((await row(rig)).linked_version, (await row(rig)).linked_record) == (None, None)

    run(store_dsn, monkeypatch, body)


def test_a_failed_link_tells_the_sender_once(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The right code, but the record could not be written: the sender gets one fixed text (English and German) that
    the link failed and a new code is needed; the update is answered."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)

        async def broken(*_args: object, **_kwargs: object) -> int:
            raise linking.LinkFailed("hub_unreachable")

        monkeypatch.setattr(linking, "add_account", broken)
        request_id = await open_link(rig)
        rig.bot.updates = [message(1, f"/start {CODE}", user=NEW_USER, chat=NEW_USER)]
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(NEW_USER, texts.LINK_FAILED)]
        assert "Request a new code" in texts.LINK_FAILED
        assert "neuen Code" in texts.LINK_FAILED
        assert await states(rig) == {1: store.ANSWERED}
        assert rig.hub.bodies(request_id) == FAILED

    run(store_dsn, monkeypatch, body)


async def notices(rig: Rig) -> list[tuple[Any, ...]]:
    return await rig.rows("SELECT user_id FROM runner.telegram_notice")


def test_a_start_waits_while_the_bot_is_paused(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-706 section 6: while the bot's pause holds, a `/start` is not compared (its texts could not go): nothing is
    stored, no miss is counted, the request stays open, and after the pause the code links."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        request_id = await open_link(rig)
        current = await row(rig)
        start = message(1, f"/start {CODE}", user=NEW_USER, chat=NEW_USER)
        async with bot.opened(rig.context, ALICE) as (found, client):
            bot.pause_of(rig.context, ALICE, found.bot_id).hold(5)
            assert await inbound.handle(rig.context, current, found, client, start) == inbound.WAIT
        assert await states(rig) == {}
        assert rig.hub.bodies(request_id) == []
        assert linking.links(rig.context)[ALICE].misses == {}
        rig.env.clock.now += 5
        rig.bot.updates = [start]
        assert await poll(rig) == 0.0
        assert rig.hub.bodies(request_id) == [{"step": "done"}]
        assert rig.bot.sent == [(NEW_USER, texts.NOTICE)]

    run(store_dsn, monkeypatch, body)


def test_a_failed_link_text_refused_for_a_pause_goes_after_it(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The link failed and Telegram refused its text with `429` (nothing delivered): the update is kept, and at the
    next pass after the pause it is not compared again (the request was answered `failed`) but gets the text once -
    never counted `refused`."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)

        async def broken(*_args: object, **_kwargs: object) -> int:
            raise linking.LinkFailed("hub_unreachable")

        monkeypatch.setattr(linking, "add_account", broken)
        request_id = await open_link(rig)
        rig.bot.scripted["sendMessage"] = [refusal(429, retry_after=3)]
        rig.bot.updates = [message(1, f"/start {CODE}", user=NEW_USER, chat=NEW_USER)]
        assert await poll(rig) == bridge.HOLD_S
        assert rig.hub.bodies(request_id) == FAILED
        assert await states(rig) == {1: store.HELD}
        assert rig.bot.sent == []
        rig.env.clock.now += 3
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(NEW_USER, texts.LINK_FAILED)]
        assert await states(rig) == {1: store.ANSWERED}
        assert (await row(rig)).refused == 0

    run(store_dsn, monkeypatch, body)


def test_a_notice_refused_for_a_pause_goes_after_it(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The account is linked and Telegram refuses its notice with `429` (nothing delivered): the notice is not
    recorded, the update is kept (the batch waits), and the next pass after the pause - with the record that names the
    account - sends the notice once, records it and delivers the account's next text."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        request_id = await open_link(rig)
        rig.bot.scripted["sendMessage"] = [refusal(429, retry_after=3)]
        rig.bot.updates = [
            message(1, f"/start {CODE}", user=NEW_USER, chat=NEW_USER),
            message(2, "hello", user=NEW_USER, chat=NEW_USER),
        ]
        assert await poll(rig) == bridge.HOLD_S
        assert rig.hub.bodies(request_id) == [{"step": "done"}]
        assert await states(rig) == {1: store.HELD}
        assert await notices(rig) == []
        rig.env.clock.now += 3
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(NEW_USER, texts.NOTICE)]
        assert await notices(rig) == [(NEW_USER,)]
        found = await states(rig)
        assert (found[1], found[2]) == (store.ANSWERED, store.ACCEPTED)
        assert delivery.env.handed == [(MAIN, "hello")]

    run(store_dsn, monkeypatch, body)


def test_a_failed_re_link_of_a_linked_account_owes_the_link_failed_text(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owed text of a `/start` kept for a pause is what happened when it was kept, not what the record says at the
    next pass: an account that is linked (its notice recorded long ago) sends the right code again, the record cannot
    be written and Telegram refuses the "link failed" text with `429`. After the pause it gets that text - the notice
    recorded earlier does not swallow it, and no notice is sent instead. The pause is longer than `bridge.HOLD_S`: the
    pass waits for its end, not for `HOLD_S`."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        async with rig.env.pool.connection() as conn:
            await store.noticed(conn, ALICE, USER)

        async def broken(*_args: object, **_kwargs: object) -> int:
            raise linking.LinkFailed("hub_unreachable")

        monkeypatch.setattr(linking, "add_account", broken)
        request_id = await open_link(rig)
        rig.bot.scripted["sendMessage"] = [refusal(429, retry_after=30)]
        rig.bot.updates = [message(1, f"/start {CODE}")]  # the linked account `USER` in its chat
        assert await poll(rig) == 30.0
        assert rig.hub.bodies(request_id) == FAILED
        assert await rig.rows("SELECT state, owed FROM runner.telegram_update") == [(store.HELD, "link_failed")]
        assert rig.bot.sent == []
        rig.env.clock.now += 30
        assert await poll(rig) == 0.0
        assert rig.bot.sent == [(CHAT, texts.LINK_FAILED)]
        assert await states(rig) == {1: store.ANSWERED}
        assert (await row(rig)).refused == 0

    run(store_dsn, monkeypatch, body)


def test_a_link_unlinked_before_its_owed_notice_still_gets_the_notice(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The link was written and Telegram refused its notice with `429`; before the next pass the owner removed the
    account again (a new record without it). The `/start` still gets the notice of the link that happened - never a
    "link failed" text for a link that was written."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        request_id = await open_link(rig)
        rig.bot.scripted["sendMessage"] = [refusal(429, retry_after=3)]
        rig.bot.updates = [message(1, f"/start {CODE}", user=NEW_USER, chat=NEW_USER)]
        assert await poll(rig) == bridge.HOLD_S
        assert rig.hub.bodies(request_id) == [{"step": "done"}]
        assert await rig.rows("SELECT state, owed FROM runner.telegram_update") == [(store.HELD, "notice")]
        await rig.record(bot_body(), version=3)  # the owner's record without the new account
        rig.env.clock.now += 3
        for _ in range(3):
            await poll(rig)
        assert rig.bot.sent == [(NEW_USER, texts.NOTICE)]
        assert (await row(rig)).update_offset == 2  # settled and confirmed (its row is gone with the offset)
        assert await notices(rig) == [(NEW_USER,)]

    run(store_dsn, monkeypatch, body)


def test_an_owed_notice_goes_also_after_the_bot_got_another_username(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A `/start@<bot>` kept with its owed notice (`429`), then the owner gives the bot another username: the update no
    longer reads as a `/start` of this bot (and its sender is linked, so it would read as a prompt), but it takes the
    owed path all the same - the notice goes once, and the text is never handed to the orchestrator."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        request_id = await open_link(rig)
        rig.bot.scripted["sendMessage"] = [refusal(429, retry_after=3)]
        rig.bot.updates = [message(1, f"/start@fake_test_bot {CODE}", user=NEW_USER, chat=NEW_USER)]
        assert await poll(rig) == bridge.HOLD_S
        assert rig.hub.bodies(request_id) == [{"step": "done"}]
        assert await rig.rows("SELECT state, owed FROM runner.telegram_update") == [(store.HELD, "notice")]
        accounts = [
            {"user_id": USER, "chat_id": CHAT, "linked_at": LINKED_AT},
            {"user_id": NEW_USER, "chat_id": NEW_USER, "linked_at": LINKED_AT},
        ]
        await rig.record({**bot_body(accounts=accounts), "bot_username": "renamed_bot"}, version=3)
        rig.env.clock.now += 3
        for _ in range(3):
            await poll(rig)
        assert rig.bot.sent == [(NEW_USER, texts.NOTICE)]
        assert delivery.env.handed == []
        assert (await row(rig)).update_offset == 2
        assert await notices(rig) == [(NEW_USER,)]

    run(store_dsn, monkeypatch, body)


def test_a_kept_start_leads_no_group_and_joins_none(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """As above, with a forward and an own text right behind the kept `/start` and the hub's `forwarded_group` set
    (ADR-911 §2): the kept `/start` reads as a prompt after the rename, yet it neither leads a group nor joins one -
    its notice goes once, and the forward and the text behind it are one prompt of their own, handed over."""
    origin = {"type": "hidden_user", "date": 1794996400, "sender_user_name": "Hidden Tester"}

    async def body(rig: Rig) -> None:
        await ready(rig)
        delivery = guest(rig, monkeypatch)
        rig.hub.forwarded_group = dict(hub_routes.FORWARDED_GROUP)
        request_id = await open_link(rig)
        rig.bot.scripted["sendMessage"] = [refusal(429, retry_after=3)]
        rig.bot.updates = [
            message(1, f"/start@fake_test_bot {CODE}", user=NEW_USER, chat=NEW_USER),
            message(2, "the report", user=NEW_USER, chat=NEW_USER, extra={"forward_origin": origin}),
            message(3, "check this", user=NEW_USER, chat=NEW_USER),
        ]
        await poll(rig)  # the link ends the batch: the rest waits for the next pass
        assert rig.hub.bodies(request_id) == [{"step": "done"}]
        kept = "SELECT update_id, state, owed FROM runner.telegram_update"
        assert await rig.rows(kept) == [(1, store.HELD, "notice")]
        accounts = [
            {"user_id": USER, "chat_id": CHAT, "linked_at": LINKED_AT},
            {"user_id": NEW_USER, "chat_id": NEW_USER, "linked_at": LINKED_AT},
        ]
        await rig.record({**bot_body(accounts=accounts), "bot_username": "renamed_bot"}, version=3)
        rig.env.clock.now += 3
        sync = runtime(rig.context)  # after the link, whose request checks the wall clock: no wait of the hub's group
        assert sync is not None
        sync.wall = lambda: 1795000000 + 3600.0
        for _ in range(3):
            await poll(rig)
        assert rig.bot.sent == [(NEW_USER, texts.NOTICE)]
        [(_session, text)] = delivery.env.handed
        assert "<forwarded_message" in text
        assert text.endswith("\n\ncheck this")
        assert "/start" not in text
        assert (await row(rig)).update_offset == 4  # all three settled (their rows go with the confirmed offset)

    run(store_dsn, monkeypatch, body)


def test_a_notice_that_failed_is_not_recorded_and_goes_at_the_next_link(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The notice is recorded only after Telegram took it: a `403` leaves it unrecorded (the chat counted blocked), and
    the account's next link sends it and records it."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        await open_link(rig)
        rig.bot.scripted["sendMessage"] = [refusal(403, "Forbidden: bot was blocked")]
        rig.bot.updates = [message(1, f"/start {CODE}", user=NEW_USER, chat=NEW_USER)]
        assert await poll(rig) == 0.0
        assert await states(rig) == {1: store.ANSWERED}
        assert await notices(rig) == []
        assert (await row(rig)).blocked == 1
        assert rig.bot.sent == []
        request_id = await open_link(rig)
        rig.bot.updates = [message(2, f"/start {CODE}", user=NEW_USER, chat=NEW_USER + 1)]
        assert await poll(rig) == 0.0
        assert rig.hub.bodies(request_id) == [{"step": "done"}]
        assert rig.bot.sent == [(NEW_USER + 1, texts.NOTICE)]
        assert await notices(rig) == [(NEW_USER,)]

    run(store_dsn, monkeypatch, body)


def test_a_wrong_code_of_a_linked_account_is_no_refusal(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A linked account's `/start` with a wrong code while a link request is open: still a miss of that sender (the
    request counts it), settled without an answer and not counted `refused`; the request stays open."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        request_id = await open_link(rig)
        rig.bot.updates = [message(1, "/start WRONG234")]
        assert await poll(rig) == 0.0
        assert await states(rig) == {1: store.ANSWERED}
        assert (await row(rig)).refused == 0
        assert linking.links(rig.context)[ALICE].misses == {USER: 1}
        assert rig.hub.bodies(request_id) == []
        assert rig.bot.sent == []

    run(store_dsn, monkeypatch, body)


def test_a_start_is_linked_only_to_a_record_of_its_bot(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The owner stored another bot while the `/start` was on its way: the account is not added to that record."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        request_id = await open_link(rig)
        text = f"/start {CODE}"
        found = await linking.on_start(rig.context, ALICE, text, NEW_USER, NEW_USER, bot_id=bot_body()["bot_id"] + 1)
        assert found == linking.FAILED
        assert rig.hub.bodies(request_id) == FAILED
        assert "code=bot_changed" in rig.env.log()
        assert rig.hub.records[(ALICE, bot.KIND)]["header"]["version"] == 1
        request_id = await open_link(rig)
        found = await linking.on_start(rig.context, ALICE, text, NEW_USER, NEW_USER, bot_id=bot_body()["bot_id"])
        assert found == linking.LINKED

    run(store_dsn, monkeypatch, body)


STRANGER, OWNERS_ACCOUNT = 6001, 6002


def test_wrong_codes_bar_their_sender_and_never_end_the_request(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Misses are counted per Telegram account: a stranger's fifth wrong code bars that stranger (also with the right
    code afterwards), never the request, so the owner's own account still links with the code (ADR-706 section 3)."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        request_id = await open_link(rig)
        rig.bot.updates = [message(n, "/start WRONG234", user=STRANGER, chat=STRANGER) for n in range(1, 4)]
        rig.bot.updates += [message(4, "/start", user=STRANGER, chat=STRANGER)]  # no code at all: a miss as well
        rig.bot.updates += [message(5, "/start not-a-code!", user=STRANGER, chat=STRANGER)]
        rig.bot.updates += [message(6, f"/start {CODE}", user=STRANGER, chat=STRANGER)]  # barred: never compared
        # the owner's account: four misses of its own leave it its fifth attempt, which has the right code
        rig.bot.updates += [
            message(n, "/start WRONG234", user=OWNERS_ACCOUNT, chat=OWNERS_ACCOUNT) for n in range(7, 11)
        ]
        rig.bot.updates += [message(11, f"/start {CODE}", user=OWNERS_ACCOUNT, chat=OWNERS_ACCOUNT)]
        assert await poll(rig) == 0.0
        assert rig.hub.bodies(request_id) == [{"step": "done"}]
        assert rig.hub.records[(ALICE, bot.KIND)]["header"]["version"] == 2
        assert [a["user_id"] for a in accounts(rig)] == [USER, OWNERS_ACCOUNT]
        found = await states(rig)
        assert {found[n] for n in range(1, 11)} == {store.REFUSED}
        assert found[11] == store.ANSWERED
        assert (await row(rig)).refused == 10
        assert rig.bot.sent == [(OWNERS_ACCOUNT, texts.NOTICE)]

    run(store_dsn, monkeypatch, body)


def test_a_bare_start_of_a_linked_account_is_no_link_attempt(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A linked account's `/start` without a code (Telegram's client sends it when the chat is opened again), also one
    addressed to this bot, while a link request is open: settled without an answer, no wrong code of that account and
    not counted `refused`; the request stays open and the account's code still links. A stranger's bare `/start` stays
    a wrong code (`test_wrong_codes_bar_their_sender_and_never_end_the_request`)."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        request_id = await open_link(rig)
        rig.bot.updates = [message(1, "/start"), message(2, "/start@fake_test_bot  "), message(3, " /start ")]
        assert await poll(rig) == 0.0
        assert await states(rig) == {1: store.ANSWERED, 2: store.ANSWERED, 3: store.ANSWERED}
        assert (await row(rig)).refused == 0
        assert linking.links(rig.context)[ALICE].misses == {}
        assert rig.hub.bodies(request_id) == []  # the request stays open
        assert rig.bot.sent == []
        rig.bot.updates = [message(4, f"/start {CODE}", user=NEW_USER, chat=NEW_USER)]
        assert await poll(rig) == 0.0
        assert rig.hub.bodies(request_id) == [{"step": "done"}]

    run(store_dsn, monkeypatch, body)


def test_a_start_addressed_to_another_bot_is_no_link_attempt(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """`/start@<name>` is a link attempt only when `<name>` is the bot's username of the record (without case): one
    addressed to another bot is never compared, never a miss and gets no answer."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        request_id = await open_link(rig)
        others = [f"/start@other_test_bot {CODE}", "/start@other_test_bot WRONG234", "/start@ WRONG234"]
        rig.bot.updates = [message(n, text, user=STRANGER, chat=STRANGER) for n, text in enumerate(others * 2, start=1)]
        rig.bot.updates += [message(7, f"/start@FAKE_test_BOT  {CODE}", user=STRANGER, chat=STRANGER)]
        assert await poll(rig) == 0.0
        assert rig.hub.bodies(request_id) == [{"step": "done"}]
        assert [a["user_id"] for a in accounts(rig)] == [USER, STRANGER]
        found = await states(rig)
        assert {found[n] for n in range(1, 7)} == {store.REFUSED}
        assert found[7] == store.ANSWERED
        assert rig.bot.sent == [(STRANGER, texts.NOTICE)]  # nothing answered the commands of the other bot

    run(store_dsn, monkeypatch, body)


def test_the_start_command_of_this_bot() -> None:
    assert linking.start_argument("/start", None) == ""
    assert linking.start_argument("  /start   ABCD-2345 \n", None) == "ABCD-2345"
    assert linking.start_argument("/start@fake_test_bot ABCD2345", "Fake_Test_Bot") == "ABCD2345"
    assert linking.start_argument("/start@fake_test_bot ABCD2345", "other_test_bot") is None
    assert linking.start_argument("/start@fake_test_bot ABCD2345", None) is None
    assert linking.start_argument("/started", None) is None
    assert linking.start_argument("", None) is None


def test_on_start_ignores_a_start_of_another_bot(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig)
        await open_link(rig)
        text = f"/start@other_test_bot {CODE}"
        found = await linking.on_start(rig.context, ALICE, text, STRANGER, STRANGER, username="fake_test_bot")
        assert found == linking.IGNORED
        assert linking.links(rig.context)[ALICE].misses == {}

    run(store_dsn, monkeypatch, body)


def test_a_barred_sender_is_not_compared_any_more(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig)
        request_id = await open_link(rig)
        for _ in range(linking.MAX_MISSES):
            assert await linking.on_start(rig.context, ALICE, "/start WRONG234", STRANGER, STRANGER) == linking.MISSED
        assert await linking.on_start(rig.context, ALICE, f"/start {CODE}", STRANGER, STRANGER) == linking.BARRED
        assert linking.links(rig.context)[ALICE].misses == {STRANGER: linking.MAX_MISSES}
        assert rig.hub.bodies(request_id) == []  # the request stays open

    run(store_dsn, monkeypatch, body)


def test_a_request_counts_the_misses_of_a_bounded_number_of_senders(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`MAX_SENDERS` senders with a miss are counted; any further sender is barred at once (also with the right code),
    while a counted sender keeps its remaining attempts. The bound keeps the request's memory small."""
    monkeypatch.setattr(linking, "MAX_SENDERS", 2)

    async def body(rig: Rig) -> None:
        await ready(rig)
        request_id = await open_link(rig)
        for sender in (7001, 7002):
            assert await linking.on_start(rig.context, ALICE, "/start WRONG234", sender, sender) == linking.MISSED
        assert await linking.on_start(rig.context, ALICE, f"/start {CODE}", 7003, 7003) == linking.BARRED
        assert await linking.on_start(rig.context, ALICE, "/start WRONG234", 7001, 7001) == linking.MISSED
        assert linking.links(rig.context)[ALICE].misses == {7001: 2, 7002: 1}
        assert rig.hub.bodies(request_id) == []  # the request stays open
        assert await linking.on_start(rig.context, ALICE, f"/start {CODE}", 7002, 7002) == linking.LINKED

    run(store_dsn, monkeypatch, body)


def test_the_owners_linked_accounts_are_never_barred_by_the_sender_bound(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Strangers who fill `MAX_SENDERS` never bar the owner's own linked accounts: a linked account's `/start` is still
    compared (its miss counted), while a further stranger is barred - through the poller, which names the account
    linked."""
    monkeypatch.setattr(linking, "MAX_SENDERS", 2)

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        await open_link(rig)
        rig.bot.updates = [
            message(1, "/start WRONG234", user=7001, chat=7001),
            message(2, "/start WRONG234", user=7002, chat=7002),
            message(3, "/start WRONG234", user=7003, chat=7003),
            message(4, "/start WRONG234"),  # the linked account `USER` in its chat
        ]
        await poll(rig)
        assert linking.links(rig.context)[ALICE].misses == {7001: 1, 7002: 1, USER: 1}
        assert await linking.on_start(rig.context, ALICE, f"/start {CODE}", 7003, 7003) == linking.BARRED

    run(store_dsn, monkeypatch, body)


def test_without_an_open_request_nothing_is_linked(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """None open, one that expired (refused at intake), one the hub no longer lists (abandoned): no link; a linked
    sender's `/start` is answered with nothing, a stranger's is counted `refused`."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        await open_link(rig, ts=WALL - 601)  # older than the 10 minutes of the kind
        assert ALICE not in linking.links(rig.context)
        request_id = await open_link(rig)
        service = service_for(rig.context)
        assert service is not None
        service.listed([])
        service.listed([])  # twice not listed: abandoned
        for _ in range(500):  # the handler may be cancelled inside its record check (a database query): up to 5 s
            if ALICE not in linking.links(rig.context):
                break
            await asyncio.sleep(0.01)
        assert ALICE not in linking.links(rig.context)
        rig.bot.updates = [
            message(1, f"/start {CODE}", user=NEW_USER, chat=NEW_USER),
            message(2, "/start"),
        ]
        assert await poll(rig) == 0.0
        assert await states(rig) == {1: store.REFUSED, 2: store.ANSWERED}
        assert rig.bot.sent == []
        assert rig.hub.bodies(request_id) == []
        assert rig.hub.records[(ALICE, bot.KIND)]["header"]["version"] == 1

    run(store_dsn, monkeypatch, body)


def test_a_request_without_a_code_hash_is_refused(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig)
        for request in ({}, {"code_hash": "short"}, {"code_hash": "!" * 43}, {"code_hash": 7}):
            request_id = await open_link(rig, request)
            for _ in range(500):  # the answer goes through the real store and the hub double: up to 5 s, not 50 ticks
                if rig.hub.bodies(request_id):
                    break
                await asyncio.sleep(0.01)
            assert rig.hub.bodies(request_id) == [{"step": "failed", "code": "upstream_error"}]
        assert linking.links(rig.context) == {}

    run(store_dsn, monkeypatch, body)


async def attempt(rig: Rig, user: int = NEW_USER) -> tuple[str, list[dict[str, Any]], str]:
    """Open a request and send the right code directly to `on_start`: the outcome, the answers and the log."""
    request_id = await open_link(rig)
    outcome = await linking.on_start(rig.context, ALICE, f"/start {CODE}", user, user)
    return outcome, rig.hub.bodies(request_id), rig.env.log()


FAILED = [{"step": "failed", "code": "upstream_error"}]


def test_the_record_write_and_its_failures(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each failure of the write answers `upstream_error` and links nothing; a version conflict reads the record again
    and adds the account to the new body; a write lost in transport is sent again with the same bytes."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        hub = rig.hub
        # a conflict: another writer (the browser removed the account) - the account is added to the new body
        hub.records[(ALICE, bot.KIND)] = make_record(bot_body(accounts=[]), kind=bot.KIND, version=2)
        hub.put_refusals = [(409, {"error": "version_conflict", "detail": {"expected": 2}})]
        assert (await attempt(rig))[:2] == (linking.LINKED, [{"step": "done"}])
        assert [a["user_id"] for a in accounts(rig)] == [NEW_USER]
        # three conflicts in a row
        hub.put_refusals = [(409, {"error": "version_conflict", "detail": {"expected": 3}})] * 3
        outcome, answers, log = await attempt(rig, 6002)
        assert (outcome, answers) == (linking.FAILED, FAILED)
        assert "code=version_conflict" in log
        # a refusal of the hub
        hub.put_refusals = [(400, {"error": "epoch_stale"})]
        outcome, answers, log = await attempt(rig, 6002)
        assert (outcome, answers) == (linking.FAILED, FAILED)
        assert "code=epoch_stale" in log
        # an answer that names no version
        hub.put_refusals = [(200, {"version": "two"})]
        outcome, answers, log = await attempt(rig, 6002)
        assert (outcome, answers) == (linking.FAILED, FAILED)
        assert "code=response_invalid" in log
        # lost before the hub stored it, then after: sent again with the same bytes, one version
        hub.put_lost = ["before", "after"]
        assert (await attempt(rig, 6003))[:2] == (linking.LINKED, [{"step": "done"}])
        assert hub.records[(ALICE, bot.KIND)]["header"]["version"] == 4
        # never reached the hub (enough losses also for a client that sends a request on a reused connection twice)
        hub.put_lost = ["before"] * 8
        outcome, answers, log = await attempt(rig, 6004)
        assert (outcome, answers) == (linking.FAILED, FAILED)
        assert "code=hub_unreachable" in log
        assert 6004 not in [a["user_id"] for a in accounts(rig)]

    run(store_dsn, monkeypatch, body)


def test_the_write_names_the_stored_bot(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-706 section 2: the device's write carries the opened body's `bot_id`, which the hub requires equal to its
    stored mirror (`require_stored`; the hub double refuses as the hub does); a mirror of another bot refuses the write
    (`request_invalid`) and links nothing."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        sent: list[dict[str, Any]] = []
        original = rig.hub.put

        def put(owner: str, kind: str, written: Any) -> tuple[int, dict[str, Any]]:
            sent.append(dict(written))
            return original(owner, kind, written)

        monkeypatch.setattr(rig.hub, "put", put)
        assert (await attempt(rig))[:2] == (linking.LINKED, [{"step": "done"}])
        assert [item["bot_id"] for item in sent] == [rig.hub.bot_ids[ALICE]]
        rig.hub.bot_ids[ALICE] += 1  # the hub's mirror names another bot than the record's body
        outcome, answers, log = await attempt(rig, 6002)
        assert (outcome, answers) == (linking.FAILED, FAILED)
        assert "code=request_invalid" in log
        assert 6002 not in [a["user_id"] for a in accounts(rig)]

    run(store_dsn, monkeypatch, body)


def test_an_unexpected_error_of_the_write_answers_the_request(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-706 section 3: the request is taken before the write; an error other than `LinkFailed` still answers it
    `failed` (`upstream_error`) and ends it, so it never stays taken without an answer."""

    async def body(rig: Rig) -> None:
        await ready(rig)

        async def broken(*_args: object, **_kwargs: object) -> int:
            raise RuntimeError("unexpected")

        monkeypatch.setattr(linking, "add_account", broken)
        outcome, answers, log = await attempt(rig, 6020)
        assert (outcome, answers) == (linking.FAILED, FAILED)
        assert "link_failed owner=" in log
        assert "code=RuntimeError" in log
        assert ALICE not in linking.links(rig.context) or linking.links(rig.context)[ALICE].ended.is_set()

    run(store_dsn, monkeypatch, body)


def test_a_reconnect_between_the_fetch_and_the_opening_writes_the_opened_record(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-706 section 3: the owner disconnects and connects again (a new record, another ID, version
    1) after the link's fetch of the old record (version 3) and before the opening. ID, version and body of the write
    come from the one record that opened, never the fetched record's ID with the new record's version."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        hub = rig.hub
        old = make_record(bot_body(), kind=bot.KIND, version=3)
        hub.records[(ALICE, bot.KIND)] = old
        await cache.fetch(rig.context, ALICE, bot.KIND)
        new = make_record(bot_body(), kind=bot.KIND, version=1)
        assert new["header"]["id"] != old["header"]["id"]
        real_fetch = cache.fetch
        reconnected = False

        async def fetch(context: Any, owner: str, kind: str) -> dict[str, Any] | None:
            nonlocal reconnected
            found = await real_fetch(context, owner, kind)
            if not reconnected and kind == bot.KIND:
                # the disconnect (the device's purge after its hint) and the new connection land right after the link's
                # fetch: the cache holds the new record
                reconnected = True
                hub.records[(ALICE, bot.KIND)] = new
                await cache.purge(context, owner, kind)
                await real_fetch(context, owner, kind)
            return found

        written: list[dict[str, Any]] = []
        original = hub.put

        def put(owner: str, kind: str, sent: Any) -> tuple[int, dict[str, Any]]:
            written.append(dict(sent["record"]["header"]) | {"expected_version": sent["expected_version"]})
            return original(owner, kind, sent)

        monkeypatch.setattr(hub, "put", put)
        request_id = await open_link(rig)
        monkeypatch.setattr(cache, "fetch", fetch)
        outcome = await linking.on_start(rig.context, ALICE, f"/start {CODE}", NEW_USER, NEW_USER)
        assert (outcome, hub.bodies(request_id)) == (linking.LINKED, [{"step": "done"}])
        assert [(w["id"], w["version"], w["expected_version"]) for w in written] == [(new["header"]["id"], 2, 1)]
        assert [a["user_id"] for a in accounts(rig)] == [USER, NEW_USER]

    run(store_dsn, monkeypatch, body)


def test_the_record_read_and_its_failures(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig)
        hub = rig.hub
        hub.get_refusals = [(503, {"error": "unavailable"})]
        assert "code=unavailable" in (await attempt(rig))[2]
        hub.get_refusals = [(0, {})]  # an answer that does not verify
        assert "link_failed owner=" in (await attempt(rig))[2]
        assert (await attempt(rig))[1] == [{"step": "done"}]  # and then it works
        hub.records[(ALICE, bot.KIND)] = make_record(bot_body(), kind=bot.KIND, version=9, author="zed")
        outcome, answers, _log = await attempt(rig, 6010)
        assert (outcome, answers) == (linking.FAILED, FAILED)
        hub.records[(ALICE, bot.KIND)] = make_record(bot_body(bot_id=7), kind=bot.KIND, version=9)
        assert "code=invalid" in (await attempt(rig, 6011))[2]
        full = [{"user_id": n, "chat_id": n, "linked_at": LINKED_AT} for n in range(1, 11)]
        hub.records[(ALICE, bot.KIND)] = make_record(bot_body(accounts=full), kind=bot.KIND, version=10)
        assert "code=quota_exceeded" in (await attempt(rig, 6012))[2]
        del hub.records[(ALICE, bot.KIND)]
        assert "code=not_found" in (await attempt(rig, 6013))[2]

    run(store_dsn, monkeypatch, body)


def test_a_device_without_the_key_or_enrollment_links_nothing(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig)

        async def newest(_context: Any, _owner: str) -> int:
            return 9  # an epoch whose key this device does not hold

        monkeypatch.setattr(cache, "newest_epoch", newest)
        assert "code=key_missing" in (await attempt(rig))[2]
        request_id = await open_link(rig)
        monkeypatch.setattr(linking, "runtime", lambda _context: None)
        assert await linking.on_start(rig.context, ALICE, f"/start {CODE}", NEW_USER, NEW_USER) == linking.FAILED
        assert rig.hub.bodies(request_id) == FAILED
        assert "code=unenrolled" in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_an_answer_the_hub_no_longer_takes(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub closed the request meanwhile: the write is refused and the answer too; nothing is linked."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        request_id = await open_link(rig)
        rig.hub.stored_requests[request_id].closed = True
        outcome = await linking.on_start(rig.context, ALICE, f"/start {CODE}", NEW_USER, NEW_USER)
        assert outcome == linking.FAILED
        assert rig.hub.bodies(request_id) == []
        assert "code=forbidden" in rig.env.log()
        assert rig.hub.records[(ALICE, bot.KIND)]["header"]["version"] == 1
        # taken: until its handler ended, the request takes no second `/start`
        assert await linking.on_start(rig.context, ALICE, f"/start {CODE}", NEW_USER, NEW_USER) == linking.NO_REQUEST

    run(store_dsn, monkeypatch, body)


def test_a_newer_request_keeps_its_place_when_the_older_one_ends(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The handler of a replaced request does not remove the newer request of the same owner."""

    async def no_follow_up(_seconds: float) -> None:
        await asyncio.Event().wait()  # none comes: the handler waits for its link's end

    async def body(rig: Rig) -> None:
        await ready(rig)
        context = rig.context
        waits = {"context": context, "user": ALICE, "remaining": lambda: 600.0, "wait_follow_up": no_follow_up}
        older = SimpleNamespace(body={"code_hash": forms.code_hash(CODE)}, **waits)
        newer = SimpleNamespace(body={"code_hash": forms.code_hash("WXYZ6789")}, **waits)
        first = asyncio.create_task(linking.handle(older))  # type: ignore[arg-type]
        await asyncio.sleep(0)
        replaced = linking.links(context)[ALICE]
        second = asyncio.create_task(linking.handle(newer))  # type: ignore[arg-type]
        await asyncio.sleep(0)
        current = linking.links(context)[ALICE]
        assert current is not replaced
        assert current.code_hash == forms.code_hash("WXYZ6789")
        replaced.ended.set()
        await first
        assert linking.links(context)[ALICE] is current
        current.ended.set()
        await second
        assert linking.links(context) == {}

    run(store_dsn, monkeypatch, body)


class FakeFlow(SimpleNamespace):
    """A flow whose follow-ups the test hands over (`give`) and whose answers it records."""

    def __init__(self, context: Any, code: str) -> None:
        super().__init__(body={"code_hash": forms.code_hash(code)}, context=context, user=ALICE, id=code)
        self.queue: asyncio.Queue[Any] = asyncio.Queue()
        self.answers: list[dict[str, object]] = []

    def remaining(self) -> float:
        return 600.0

    async def wait_follow_up(self, _seconds: float) -> Any:
        return await self.queue.get()

    async def respond(self, body: dict[str, object], *, final: bool = False) -> None:
        self.answers.append(body)

    def give(self, body: object | None) -> None:
        """Hand over a follow-up with `body`, or None: the request's time is up without one."""
        self.queue.put_nowait(None if body is None else SimpleNamespace(request=SimpleNamespace(body=body)))


def test_after_the_request_time_the_handler_waits_for_the_flows_own_end(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No follow-up came within the request's time: the handler takes none any more and waits until the request is
    answered (the flow's own timeout, or a link that took it just before)."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        flow = FakeFlow(rig.context, CODE)
        task = asyncio.create_task(linking.handle(flow))  # type: ignore[arg-type]
        for _ in range(500):
            if ALICE in linking.links(rig.context):
                break
            await asyncio.sleep(0.01)
        link = linking.links(rig.context)[ALICE]
        flow.give(None)
        flow.give({"cancel": True})  # never taken: the handler no longer waits for follow-ups
        for _ in range(20):
            await asyncio.sleep(0)
        assert not task.done()
        assert flow.queue.qsize() == 1
        link.ended.set()
        await asyncio.wait_for(task, 5)
        assert flow.answers == []
        assert linking.links(rig.context) == {}

    run(store_dsn, monkeypatch, body)


def test_a_cancel_of_a_replaced_request_keeps_the_newer_one(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A newer request of the owner replaced the older one in the device's memory; the older one's cancel answers the
    older request only, and the newer request's code still links."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        older, newer = FakeFlow(rig.context, CODE), FakeFlow(rig.context, "WXYZ6789")
        first = asyncio.create_task(linking.handle(older))  # type: ignore[arg-type]
        for _ in range(500):
            if ALICE in linking.links(rig.context):
                break
            await asyncio.sleep(0.01)
        second = asyncio.create_task(linking.handle(newer))  # type: ignore[arg-type]
        for _ in range(500):
            if linking.links(rig.context)[ALICE].code_hash == newer.body["code_hash"]:
                break
            await asyncio.sleep(0.01)
        current = linking.links(rig.context)[ALICE]
        assert current.code_hash == forms.code_hash("WXYZ6789")
        older.give({"cancel": True})
        await asyncio.wait_for(first, 5)
        assert older.answers == [{"step": "failed", "code": "timeout"}]
        assert linking.links(rig.context)[ALICE] is current
        assert not current.taken
        current.ended.set()
        await asyncio.wait_for(second, 5)

    run(store_dsn, monkeypatch, body)


async def answered(rig: Rig, request_id: str) -> list[dict[str, Any]]:
    """The answers of a request once the device sent one (through the real store and the hub double: up to 5 s)."""
    for _ in range(500):
        if rig.hub.bodies(request_id):
            break
        await asyncio.sleep(0.01)
    return rig.hub.bodies(request_id)


async def follow_up(rig: Rig, root: str, body: dict[str, Any]) -> str:
    """Send the owner's follow-up of the request `root` and let the device's request service hand it over."""
    follow_id = rig.hub.add_request(seal_request(linking.KIND, body, follows=root))
    service = service_for(rig.context)
    assert service is not None
    await service.process(follow_id)
    return follow_id


async def logged(rig: Rig, text: str) -> str:
    """The device's log once it names `text` (the handler takes a follow-up in its own task: up to 5 s)."""
    for _ in range(500):
        if text in rig.env.log():
            break
        await asyncio.sleep(0.01)
    return rig.env.log()


EXPIRED = [{"step": "failed", "code": "timeout"}]


def test_a_cancel_ends_the_request_and_its_code_links_nothing(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-706 section 3: the user closed the link flow - the follow-up `{"cancel": true}` ends the request early with
    `failed` `timeout` and drops the code, so a later `/start` with it links nothing."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        request_id = await open_link(rig)
        assert ALICE in linking.links(rig.context)
        await follow_up(rig, request_id, {"cancel": True})
        assert await answered(rig, request_id) == EXPIRED
        assert "link_cancelled owner=" in await logged(rig, "link_cancelled")
        assert ALICE not in linking.links(rig.context)
        assert await linking.on_start(rig.context, ALICE, f"/start {CODE}", NEW_USER, NEW_USER) == linking.NO_REQUEST
        rig.bot.updates = [message(1, f"/start {CODE}", user=NEW_USER, chat=NEW_USER)]
        assert await poll(rig) == 0.0
        assert await states(rig) == {1: store.REFUSED}
        assert rig.hub.records[(ALICE, bot.KIND)]["header"]["version"] == 1
        assert rig.hub.bodies(request_id) == EXPIRED  # answered once

    run(store_dsn, monkeypatch, body)


def test_another_follow_up_is_ignored_and_the_code_still_links(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a body exactly `{"cancel": true}` ends the request: any other follow-up body is logged and ignored, the
    request stays open and its code links."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        request_id = await open_link(rig)
        others: list[dict[str, Any]] = [
            {"cancel": False},
            {"cancel": 1},  # equal to `True` for Python's `==`, never a cancel
            {"cancel": "true"},
            {"cancel": True, "code_hash": forms.code_hash(CODE)},
            {"code_hash": forms.code_hash("WXYZ6789")},
        ]
        for count, other in enumerate(others, start=1):
            await follow_up(rig, request_id, other)
            for _ in range(500):
                if rig.env.log().count("link_follow_up_ignored") >= count:
                    break
                await asyncio.sleep(0.01)
            assert rig.env.log().count(f"link_follow_up_ignored owner={ALICE} reason=body") == count
        assert rig.hub.bodies(request_id) == []
        assert linking.links(rig.context)[ALICE].flow.id == request_id
        assert await linking.on_start(rig.context, ALICE, f"/start {CODE}", NEW_USER, NEW_USER) == linking.LINKED
        assert rig.hub.bodies(request_id) == [{"step": "done"}]

    run(store_dsn, monkeypatch, body)


def test_a_cancel_while_the_link_is_written_leaves_the_answer_to_the_write(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A `/start` with the right code took the request and writes the record when the cancel arrives: the cancel is
    ignored (logged), and the write answers the request `done` - never a `timeout` next to a link."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        release = asyncio.Event()
        real = linking.add_account

        async def slow(*args: Any, **kwargs: Any) -> int:
            await release.wait()
            return await real(*args, **kwargs)

        monkeypatch.setattr(linking, "add_account", slow)
        request_id = await open_link(rig)
        start = asyncio.create_task(linking.on_start(rig.context, ALICE, f"/start {CODE}", NEW_USER, NEW_USER))
        for _ in range(50):
            if linking.links(rig.context)[ALICE].taken:
                break
            await asyncio.sleep(0)
        assert linking.links(rig.context)[ALICE].taken
        await follow_up(rig, request_id, {"cancel": True})
        log = await logged(rig, "link_follow_up_ignored")
        assert f"link_follow_up_ignored owner={ALICE} reason=taken" in log
        assert rig.hub.bodies(request_id) == []
        release.set()
        assert await start == linking.LINKED
        assert rig.hub.bodies(request_id) == [{"step": "done"}]
        assert "link_cancelled" not in rig.env.log()

    run(store_dsn, monkeypatch, body)


def test_an_owner_without_a_record_gets_credential_missing(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """05-runner.md section 17.8 item 3: no `telegram_bot` record cached and the hub answers `404` - the request is
    answered `failed` `credential_missing` at once instead of waiting for its expiry."""

    async def body(rig: Rig) -> None:
        request_id = await open_link(rig)
        assert await answered(rig, request_id) == [{"step": "failed", "code": "credential_missing"}]
        # the hub double holds the answer before the handler's `finally` drops the link: wait for the flow's end (up
        # to 5 s), then no link is left (a slow runner showed the link still open right after the answer)
        service = service_for(rig.context)
        assert service is not None
        for _ in range(500):
            if request_id not in service.flows:
                break
            await asyncio.sleep(0.01)
        assert request_id not in service.flows
        assert linking.links(rig.context) == {}

    run(store_dsn, monkeypatch, body)


def test_an_uncached_record_or_an_unsure_hub_keeps_the_request_open(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the hub's `404` proves that the owner has no record: a record the device has not cached yet is read and
    the request stays open; an unreachable hub or a refusal proves no absence and keeps it open as well."""

    async def body(rig: Rig) -> None:
        ended: list[bool] = []
        check_ended = asyncio.Event()
        real = linking._record_missing

        async def watched(context: Any, owner: str) -> bool:
            """The real record check; the test learns when it ended and what it found."""
            try:
                found = await real(context, owner)
                ended.append(found)
                return found
            finally:
                check_ended.set()

        monkeypatch.setattr(linking, "_record_missing", watched)
        rig.hub.records[(ALICE, bot.KIND)] = make_record(bot_body(), kind=bot.KIND, version=1)
        rig.hub.bot_ids[ALICE] = bot_body()["bot_id"]
        request_id = await open_link(rig)
        assert ALICE in linking.links(rig.context)
        await asyncio.wait_for(check_ended.wait(), 5)
        assert ended == [False]
        assert await bot.version(rig.context, ALICE) == 1  # read into the cache by the request's check
        assert rig.hub.bodies(request_id) == []
        async with rig.env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.credential_cache")
        rig.hub.get_refusals = [(503, {"error": "unavailable"})]
        check_ended.clear()
        request_id = await open_link(rig)
        await asyncio.wait_for(check_ended.wait(), 5)
        assert (ended, rig.hub.get_refusals) == ([False, False], [])  # the check met the refusal
        assert linking.links(rig.context)[ALICE].flow.id == request_id
        assert rig.hub.bodies(request_id) == []
        assert await linking.on_start(rig.context, ALICE, f"/start {CODE}", NEW_USER, NEW_USER) == linking.LINKED
        assert rig.hub.bodies(request_id) == [{"step": "done"}]

    run(store_dsn, monkeypatch, body)


def test_a_request_taken_during_the_check_is_answered_by_its_link(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A `/start` that took the request while the record was looked up answers it itself: the check does not answer
    `credential_missing` a second time."""

    async def body(rig: Rig) -> None:
        async def taken(context: Any, owner: str) -> bool:
            link = linking.links(context)[owner]
            link.taken = True
            asyncio.get_running_loop().call_soon(link.ended.set)
            return True

        monkeypatch.setattr(linking, "_record_missing", taken)
        request_id = await open_link(rig)
        for _ in range(50):
            if ALICE not in linking.links(rig.context):
                break
            await asyncio.sleep(0)
        assert ALICE not in linking.links(rig.context)
        assert {"step": "failed", "code": "credential_missing"} not in await answered(rig, request_id)

    run(store_dsn, monkeypatch, body)


@pytest.mark.parametrize("lost", ["answers", "cancelled"])
def test_a_link_write_the_device_did_not_learn_of_is_caught_up_by_the_status(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, lost: str
) -> None:
    """The hub stored the link's write, but the device never learned it: every answer lost (`linking._send` gives up),
    or a cancellation after the hub stored it - no `store.linked`, no re-read, and the hub sends the writing device no
    change notice. The next status names the former version and is refused (`409 version_conflict`,
    `record_outdated`); the bridge then fetches the record, and the pass after it checks and reports the hub's version
    and serves again."""

    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        assert await poll(rig) == 0.0
        assert (await row(rig)).served
        if lost == "answers":
            # the first write stored and its answer lost, every one sent again lost on the way (also a client's resend
            # on a reused connection): the device gives up without learning that the hub stored the first one
            rig.hub.put_lost = ["after"] + ["before"] * 8
            outcome, answers, log = await attempt(rig)
            assert (outcome, answers) == (linking.FAILED, FAILED)
            assert "code=hub_unreachable" in log
            rig.hub.put_lost = []
        else:
            original = linking._send

            async def stored_then_cancelled(*args: Any, **kwargs: Any) -> dict[str, Any]:
                await original(*args, **kwargs)
                raise asyncio.CancelledError

            monkeypatch.setattr(linking, "_send", stored_then_cancelled)
            request_id = await open_link(rig)
            with pytest.raises(asyncio.CancelledError):
                await linking.on_start(rig.context, ALICE, f"/start {CODE}", NEW_USER, NEW_USER)
            assert rig.hub.bodies(request_id) == FAILED
        assert rig.hub.records[(ALICE, bot.KIND)]["header"]["version"] == 2
        assert NEW_USER in [a["user_id"] for a in accounts(rig)]
        cached = await bot.cached(rig.context, ALICE)
        assert cached is not None
        assert cached[0] == 1  # the device still holds the former version
        if lost == "cancelled":  # a fetch that fails is logged, and the next refused status fetches again
            rig.hub.get_refusals.append((503, {"error": "unavailable"}))
            assert await poll(rig) == bridge.IDLE_S
            assert "record_fetch_failed owner=" in rig.env.log()
            cached = await bot.cached(rig.context, ALICE)
            assert cached is not None
            assert cached[0] == 1
        assert await poll(rig) == bridge.IDLE_S  # the status of version 1 is refused: the record is fetched
        assert "code=version_conflict" in rig.env.log()
        cached = await bot.cached(rig.context, ALICE)
        assert cached is not None
        assert cached[0] == 2
        assert not (await row(rig)).served
        assert await poll(rig) == 0.0  # checked with `getMe`, reported with version 2, served again
        found = await row(rig)
        assert (found.record_version, found.served, found.state) == (2, True, "ok")

    run(store_dsn, monkeypatch, body)


def test_a_cancelled_write_gives_the_request_back(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-706 section 3: a cancellation while the record is written answers the request `failed` (`upstream_error`)
    and is raised again; the request is never left taken without an answer."""

    async def body(rig: Rig) -> None:
        await ready(rig)

        async def cancelled(*_args: object, **_kwargs: object) -> int:
            raise asyncio.CancelledError

        monkeypatch.setattr(linking, "add_account", cancelled)
        request_id = await open_link(rig)
        with pytest.raises(asyncio.CancelledError):
            await linking.on_start(rig.context, ALICE, f"/start {CODE}", NEW_USER, NEW_USER)
        assert rig.hub.bodies(request_id) == FAILED
        assert "code=CancelledError" in rig.env.log()
        assert ALICE not in linking.links(rig.context) or linking.links(rig.context)[ALICE].ended.is_set()

    run(store_dsn, monkeypatch, body)
