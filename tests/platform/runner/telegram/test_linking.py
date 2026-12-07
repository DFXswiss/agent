"""ADR-706 I4: a Telegram account is linked by `/start <code>` while the owner's `telegram.link` request is open.

The request is sealed by the user and processed by the runner's real request service; the record's next version is
written to the credential hub (author signature, `expected_version`, the current `CK` epoch, an active request of the
owner) and opened again with the owner's `CK`, independently of the code under test.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.credentials import cache
from agent_runner.crypto import credential as credential_format
from agent_runner.crypto.encoding import parse_json
from agent_runner.requests.service import service_for
from agent_runner.sessions.records import time_text
from agent_runner.sync.backoff import Backoff
from agent_runner.telegram import bot, bridge, linking, store, texts

from ..credentials.kit import ALICE, WALL, ck, make_record, seal_request
from .support import CHAT, LINKED_AT, USER, Rig, bot_body, guest, message, run

CODE = "ABCD2345"
NEW_USER = 6001


async def ready(rig: Rig, body: dict[str, Any] | None = None) -> None:
    await rig.record(body)
    await rig.session()
    await bridge.targets(rig.context)


async def open_link(rig: Rig, body: dict[str, Any] | None = None, ts: float = WALL) -> str:
    """Send the owner's `telegram.link` and let the device's request service take it."""
    request_id = rig.hub.add_request(
        seal_request(linking.KIND, body if body is not None else {"code_hash": linking.code_hash(CODE)}, ts=ts)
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


async def states(rig: Rig) -> dict[int, str]:
    rows = await rig.rows("SELECT update_id, state FROM runner.telegram_update")
    return {int(r[0]): str(r[1]) for r in rows}


def test_the_right_code_links_once(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        request_id = await open_link(rig)
        rig.bot.updates = [
            message(1, f"/start {CODE[:4]}-{CODE[4:].lower()}", user=NEW_USER, chat=NEW_USER, chat_type="group"),
            message(2, f"/start {CODE}", user=NEW_USER, chat=NEW_USER, is_bot=True),
            message(3, f"/start {CODE[:4]}-{CODE[4:].lower()}", user=NEW_USER, chat=NEW_USER),
            message(4, f"/start {CODE}", user=NEW_USER, chat=NEW_USER),  # the same code again: links nothing
        ]
        assert await poll(rig) == 0.0
        assert rig.hub.bodies(request_id) == [{"step": "done"}]
        assert rig.hub.records[(ALICE, bot.KIND)]["header"]["version"] == 2
        assert accounts(rig) == [
            {"user_id": USER, "chat_id": CHAT, "linked_at": LINKED_AT},
            {"user_id": NEW_USER, "chat_id": NEW_USER, "linked_at": time_text(WALL)},
        ]
        assert rig.bot.sent == [(NEW_USER, texts.NOTICE)]
        # the same code again links nothing (the pass still reads the record it began with: a stranger's `/start`)
        assert await states(rig) == {1: store.REFUSED, 2: store.REFUSED, 3: store.ANSWERED, 4: store.REFUSED}
        assert ALICE not in linking.links(rig.context)
        # the new account writes to the orchestrator at once (the device's cache holds the new version)
        rig.bot.updates = [message(5, "now linked", user=NEW_USER, chat=NEW_USER)]
        assert await poll(rig) == 0.0
        assert (await states(rig))[5] == store.ACCEPTED
        # linked again (a new chat of the same account): the notice is not sent a second time
        request_id = await open_link(rig)
        rig.bot.updates = [message(6, f"/start {CODE}", user=NEW_USER, chat=NEW_USER + 1)]
        assert await poll(rig) == 0.0
        assert rig.hub.bodies(request_id) == [{"step": "done"}]
        assert [a["chat_id"] for a in accounts(rig) if a["user_id"] == NEW_USER] == [NEW_USER + 1]
        assert rig.bot.sent == [(NEW_USER, texts.NOTICE)]

    run(store_dsn, monkeypatch, body)


def test_five_wrong_codes_end_the_request(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        await ready(rig)
        guest(rig, monkeypatch)
        request_id = await open_link(rig)
        rig.bot.updates = [message(n, "/start WRONG234", user=NEW_USER, chat=NEW_USER) for n in range(1, 4)]
        rig.bot.updates += [message(4, "/start", user=NEW_USER, chat=NEW_USER)]  # no code at all: a miss as well
        rig.bot.updates += [message(5, "/start not-a-code!", user=NEW_USER, chat=NEW_USER)]
        rig.bot.updates += [message(6, f"/start {CODE}", user=NEW_USER, chat=NEW_USER)]  # too late
        assert await poll(rig) == 0.0
        assert rig.hub.bodies(request_id) == [{"step": "failed", "code": "code_invalid"}]
        assert rig.hub.records[(ALICE, bot.KIND)]["header"]["version"] == 1
        assert set((await states(rig)).values()) == {store.REFUSED}
        async with rig.env.pool.connection() as conn:
            found = await store.poll(conn, ALICE)
        assert found is not None
        assert found.refused == 6
        assert rig.bot.sent == []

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
        for _ in range(50):
            if ALICE not in linking.links(rig.context):
                break
            await asyncio.sleep(0)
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


def test_a_newer_request_keeps_its_place_when_the_older_one_ends() -> None:
    """The handler of a replaced request does not remove the newer request of the same owner."""

    async def main() -> None:
        context = SimpleNamespace()
        older = SimpleNamespace(body={"code_hash": linking.code_hash(CODE)}, context=context, user=ALICE)
        newer = SimpleNamespace(body={"code_hash": linking.code_hash("WXYZ6789")}, context=context, user=ALICE)
        first = asyncio.create_task(linking.handle(older))  # type: ignore[arg-type]
        await asyncio.sleep(0)
        replaced = linking.links(context)[ALICE]
        second = asyncio.create_task(linking.handle(newer))  # type: ignore[arg-type]
        await asyncio.sleep(0)
        current = linking.links(context)[ALICE]
        assert current is not replaced
        assert current.code_hash == linking.code_hash("WXYZ6789")
        replaced.ended.set()
        await first
        assert linking.links(context)[ALICE] is current
        current.ended.set()
        await second
        assert linking.links(context) == {}

    asyncio.run(main())
