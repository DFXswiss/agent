"""U-RUN-vault-telegram (ADR-904 stage S2b, rows 2d and 2e, decisions 8 and 13): the executors of `telegram.find` and
`telegram.send` with the owner's Telegram account from the vault.

- the device asks the hub for the item with the tool `telegram` and the operation, opens it, checks its account before
  anything connects, waits while the hub holds a send for the owner's confirmation (the hub's schedule, rule E-76) and
  speaks MTProto itself; the session never sees the account;
- a refusal of the hub, an account of another form or a session address that is not public fails before anything
  connects; a failure before the message left says nothing was sent (retryable only for a connection), one after it
  left may have sent it and is never retried;
- every outcome after the item was opened writes `vault.telegram` (operation, scope, find or send, count, outcome) -
  never a chat, a name or a text.

Unit runs against the credential rig's hub (contract-checked use route), the MTProto double of `agent_doubles` with
the real client library, and a real store."""

from __future__ import annotations

import asyncio
import base64
import json
import struct
import sys
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from telethon import TelegramClient
from telethon.sessions import StringSession

from agent_doubles.mtproto.api import Account, Peer
from agent_doubles.mtproto.double import MtprotoDouble
from agent_hub.outbox.bodies import AuditBody
from agent_runner import registry
from agent_runner.operations.extensions import CheckFailed, OperationFailed
from agent_runner.vaultuse import address as address_rule
from agent_runner.vaultuse import executors, item, telegram, telegramform
from agent_runner.vaultuse.executors import telegram_find, telegram_send
from tests.platform.runner.credentials.kit import Env, kit_env
from tests.platform.runner.loki.kit import OpEnv, operation_context

from .kit import ITEM, record, serve_use, store_key, use_answer

PHONE = "+999 66 0000001"
NOW = {"held_until": None, "retry_after_seconds": None}
HELD = {"held_until": "2026-12-11T10:15:00.000Z", "retry_after_seconds": 1}


@dataclass
class Scene:
    """A started double with the owner's account, its chats and the item's body."""

    double: MtprotoDouble
    account: Account
    bob: Peer
    group: Peer
    news: Peer
    team: Peer

    def body(self, **fields: str) -> dict[str, Any]:
        found = {
            "api_id": str(self.double.api_id),
            "api_hash": self.double.api_hash,
            "session": self.double.session_string(self.account),
            **fields,
        }
        return {"name": "Telegram", "fields": found}


@pytest.fixture
def scene(monkeypatch: pytest.MonkeyPatch) -> Iterator[Scene]:
    monkeypatch.setattr(telegramform, "PUBLIC", lambda address: address == "127.0.0.1")  # the double's address only
    with MtprotoDouble() as double:
        account = double.add_account(
            user_id=4242, first_name="Alice", username="alice_example", phone=PHONE, code="24680"
        )
        bob = double.add_peer(account, "user", 5151, "Bob", "bob_example")
        group = double.add_peer(account, "chat", 6161, "Family")
        news = double.add_peer(account, "channel", 7171, "News", "news_example")
        team = double.add_peer(account, "supergroup", 8181, "Team")
        double.add_message(account, bob, "hello alice", from_id=5151)
        double.add_message(account, bob, "the invoice is attached", from_id=5151, media=True)
        double.add_message(account, bob, "thanks", out=True, from_id=4242, reply_to=2)
        double.add_message(account, group, "renamed", from_id=5151, service=True)
        double.add_message(account, group, "dinner at eight", from_id=5151)
        double.add_message(account, news, "x" * 5000)
        double.add_message(account, "me", "a note to self", out=True, from_id=4242)
        yield Scene(double, account, bob, group, news, team)


def run(dsn: str, body: Callable[[Env, OpEnv], Awaitable[None]]) -> None:
    async def main() -> None:
        async with kit_env(dsn) as env:
            await store_key(env, "wg")
            await body(env, OpEnv(env))

    asyncio.run(main())


def _answer(
    scene: Scene, hold: dict[str, Any] = NOW, fields: dict[str, str] | None = None
) -> tuple[int, dict[str, Any]]:
    return 200, use_answer(record(scene.body(**(fields or {})), kind="telegram_account"), **hold)


def _audit(env: Env, op_env: OpEnv, scene: Scene) -> dict[str, Any]:
    """The one audit row of the operation, as the hub takes it from the outbox; never content of the account."""
    [row] = op_env.audits()
    env.hub.check("audit/vault.telegram.json", row["detail"])
    AuditBody.model_validate(row)
    text = json.dumps(row)
    for secret in (scene.double.api_hash, "bob_example", "Bob", "hello", "invoice", PHONE):
        assert secret not in text
    return row


async def _fails(work: Callable[[Any], Awaitable[Any]], env: Env, op_env: OpEnv, params: dict[str, Any]) -> Any:
    with pytest.raises(OperationFailed) as failed:
        await work(operation_context(env, op_env, params))
    return failed.value


def test_find_lists_the_dialogs_and_reads_a_chat(store_dsn: str, scene: Scene) -> None:
    async def body(env: Env, op_env: OpEnv) -> None:
        seen = serve_use(env.hub, [_answer(scene)] * 5)
        ctx = operation_context(env, op_env, {"item": ITEM})
        dialogs = await telegram_find(ctx)
        env.hub.check("ops/telegram.find.result.json", dialogs)
        assert seen[0] == (
            ITEM,
            {"session_id": ctx.operation.session_id, "tool": "telegram", "operation_id": ctx.operation.id},
        )
        kinds = {chat["title"]: chat["kind"] for chat in dialogs["chats"]}
        assert kinds == {"Bob": "user", "Family": "group", "News": "channel", "Team": "group", "Alice": "self"}
        assert dialogs["chat"] is None
        assert dialogs["messages"] == []
        assert dialogs["truncated"] is False
        bob = next(chat for chat in dialogs["chats"] if chat["title"] == "Bob")
        assert (bob["username"], bob["unread"] is not None, bob["last_date"] is not None) == ("bob_example", True, True)
        # a chat by its username: newest first, the reply, the media and the sender
        chat = await telegram_find(operation_context(env, op_env, {"item": ITEM, "chat": "@bob_example"}))
        env.hub.check("ops/telegram.find.result.json", chat)
        assert chat["chat"]["id"] == bob["id"]
        assert chat["chats"] == []
        [thanks, invoice, hello] = chat["messages"]
        assert (thanks["text"], thanks["out"], thanks["reply_to"], thanks["from_id"]) == ("thanks", True, 2, "4242")
        assert (invoice["media"], hello["media"], hello["reply_to"]) == (True, False, None)
        # a chat by its ID (the dialogs teach it), without its service message; a search
        group = next(chat for chat in dialogs["chats"] if chat["title"] == "Family")
        family = await telegram_find(operation_context(env, op_env, {"item": ITEM, "chat": group["id"]}))
        assert [message["text"] for message in family["messages"]] == ["dinner at eight"]
        found = await telegram_find(
            operation_context(env, op_env, {"item": ITEM, "chat": "@bob_example", "query": "INVOICE", "limit": 5})
        )
        assert [message["text"] for message in found["messages"]] == ["the invoice is attached"]
        # a long text is cut and says so
        news = await telegram_find(operation_context(env, op_env, {"item": ITEM, "chat": "@news_example"}))
        [post] = news["messages"]
        assert (len(post["text"]), news["truncated"]) == (telegramform.MAX_TEXT, True)
        rows = op_env.audits()
        assert [row["detail"]["count"] for row in rows] == [5, 3, 1, 1, 1]
        assert {row["detail"]["action"] for row in rows} == {"find"}

    run(store_dsn, body)


def test_find_pages_and_bounds(store_dsn: str, scene: Scene) -> None:
    async def body(env: Env, op_env: OpEnv) -> None:
        serve_use(env.hub, [_answer(scene)] * 4)
        first = await telegram_find(operation_context(env, op_env, {"item": ITEM, "limit": 2}))
        assert (len(first["chats"]), first["truncated"]) == (2, True)
        page = await telegram_find(
            operation_context(env, op_env, {"item": ITEM, "chat": "@bob_example", "limit": 1, "before_id": 3})
        )
        assert ([message["id"] for message in page["messages"]], page["truncated"]) == ([2], True)
        # a user by an ID the client has not seen: the dialogs teach it
        by_id = await telegram_find(operation_context(env, op_env, {"item": ITEM, "chat": "5151", "limit": 1}))
        assert by_id["chat"]["username"] == "bob_example"
        me = await telegram_find(operation_context(env, op_env, {"item": ITEM, "chat": "me"}))
        assert (me["chat"]["kind"], [message["text"] for message in me["messages"]]) == ("self", ["a note to self"])

    run(store_dsn, body)


def test_send_sends_one_plain_message_as_the_owner(store_dsn: str, scene: Scene) -> None:
    async def body(env: Env, op_env: OpEnv) -> None:
        serve_use(env.hub, [_answer(scene)] * 2)
        ctx = operation_context(env, op_env, {"item": ITEM, "chat": "@bob_example", "text": "**not bold** https://x.y"})
        result = await telegram_send(ctx)
        env.hub.check("ops/telegram.send.result.json", result)
        assert result["chat"]["username"] == "bob_example"
        replied = await telegram_send(
            operation_context(env, op_env, {"item": ITEM, "chat": "@bob_example", "text": "ok", "reply_to": 2})
        )
        assert replied["message_id"] > result["message_id"]
        sent = scene.double.sent(scene.account)
        assert [(entry["text"], entry["reply_to"]) for entry in sent] == [("**not bold** https://x.y", None), ("ok", 2)]
        rows = op_env.audits()
        assert [(row["detail"]["action"], row["detail"]["count"], row["result"]) for row in rows] == [
            ("send", 1, "ok"),
            ("send", 1, "ok"),
        ]

    run(store_dsn, body)


def test_a_held_send_waits_for_the_hub(store_dsn: str, scene: Scene) -> None:
    """Decision 8: while the hub holds the send the device sends nothing and asks again after the hub's seconds; an
    answer without the hub's schedule is `decision_missing`."""

    async def body(env: Env, op_env: OpEnv) -> None:
        seen = serve_use(env.hub, [_answer(scene, HELD), _answer(scene, HELD), _answer(scene)])
        params = {"item": ITEM, "chat": "@bob_example", "text": "after the owner said yes"}
        await telegram_send(operation_context(env, op_env, params))
        assert len(seen) == 3
        assert [entry["text"] for entry in scene.double.sent(scene.account)] == [params["text"]]
        holds: list[dict[str, Any]] = [{"held_until": "2026-12-11T10:15:00.000Z", "retry_after_seconds": None}, {}]
        for hold in holds:
            serve_use(env.hub, [(200, use_answer(record(scene.body(), kind="telegram_account"), **hold))])
            failed = await _fails(telegram_send, env, op_env, params)
            assert (failed.code, failed.retryable) == ("upstream_error", False)
            assert "decision_missing" in failed.message
        assert len(scene.double.sent(scene.account)) == 1

    run(store_dsn, body)


def test_the_hubs_refusals_reach_the_session(store_dsn: str, scene: Scene) -> None:
    async def body(env: Env, op_env: OpEnv) -> None:
        params = {"item": ITEM, "chat": "me", "text": "hi"}
        cases: list[tuple[tuple[int, dict[str, Any]], str, bool]] = [
            ((403, {"error": "forbidden", "detail": {"reason": "rate"}}), "limit_exceeded", False),
            ((403, {"error": "forbidden", "detail": {"reason": "declined"}}), "rights_denied", False),
            ((403, {"error": "forbidden", "detail": {"reason": "tool"}}), "rights_denied", False),
            ((404, {"error": "not_found"}), "not_found", False),
            ((503, {"error": "unavailable"}), "hub_unreachable", True),
        ]
        messages = []
        for answer, code, retryable in cases:
            serve_use(env.hub, [answer])
            failed = await _fails(telegram_send, env, op_env, params)
            assert (failed.code, failed.retryable) == (code, retryable)
            messages.append(failed.message)
        words = executors.TELEGRAM_WORDS.reasons
        assert messages[:3] == [words["rate"], words["declined"], words["tool"]]
        # an item of another kind is refused before anything is opened
        serve_use(env.hub, [(200, use_answer(record({"name": "k", "fields": {"key": "x"}}), kind="api_key"))])
        failed = await _fails(telegram_find, env, op_env, {"item": ITEM})
        assert failed.code == "params_invalid"
        assert op_env.audits() == []
        assert scene.double.journal() == []

    run(store_dsn, body)


def test_an_account_of_another_form_or_address_never_connects(
    store_dsn: str, scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env, op_env: OpEnv) -> None:
        for fields in ({"api_hash": "X" * 32}, {"api_id": "0"}, {"session": "1" + "A" * 351 + "="}):
            serve_use(env.hub, [_answer(scene, fields=fields)])
            failed = await _fails(telegram_find, env, op_env, {"item": ITEM})
            assert (failed.code, failed.message) == ("not_found", telegramform.UNUSABLE)
        monkeypatch.setattr(telegramform, "PUBLIC", address_rule.public)  # the double's loopback address is not public
        serve_use(env.hub, [_answer(scene)])
        failed = await _fails(telegram_find, env, op_env, {"item": ITEM})
        assert (failed.code, failed.message) == ("rights_denied", telegramform.PRIVATE)
        assert scene.double.journal() == []
        assert op_env.audits() == []

    run(store_dsn, body)


def test_telegrams_refusals_and_broken_connections(store_dsn: str, scene: Scene) -> None:
    async def body(env: Env, op_env: OpEnv) -> None:
        double, account = scene.double, scene.account
        send = {"item": ITEM, "chat": "@bob_example", "text": "hi"}

        news = {"item": ITEM, "chat": "@news_example"}
        stale = double.session_string(account)  # revoked below: Telegram no longer accepts it

        def signed_out() -> None:
            double.refuse_connections(False)
            double.revoke(account)

        cases: list[tuple[str, Callable[[], object], Any, dict[str, Any], dict[str, str], tuple[str, bool, str]]] = [
            (
                "forbidden",
                lambda: double.fail("messages.sendMessage", "CHAT_WRITE_FORBIDDEN", 403),
                telegram_send,
                send,
                {},
                ("rights_denied", False, telegram.FORBIDDEN.format(code="CHAT_WRITE_FORBIDDEN")),
            ),
            (
                "flood",
                lambda: double.fail("messages.sendMessage", "FLOOD_WAIT_30", 420),
                telegram_send,
                send,
                {},
                ("limit_exceeded", False, telegram.FLOOD.format(seconds=30)),
            ),
            (
                "too long",
                lambda: double.fail("messages.sendMessage", "MESSAGE_TOO_LONG", 400),
                telegram_send,
                send,
                {},
                ("params_invalid", False, telegram.TEXT.format(code="MESSAGE_TOO_LONG")),
            ),
            (
                "other",
                lambda: double.fail("messages.sendMessage", "SOMETHING_NEW", 400),
                telegram_send,
                send,
                {},
                ("upstream_error", False, telegram.REFUSED.format(code="SOMETHING_NEW")),
            ),
            (
                "unknown user",
                lambda: None,
                telegram_send,
                {**send, "chat": "@nobody_here"},
                {},
                ("not_found", False, telegram.NO_CHAT),
            ),
            (
                "revoked meanwhile",
                lambda: double.fail("messages.sendMessage", "AUTH_KEY_UNREGISTERED", 401),
                telegram_send,
                send,
                {},
                ("rights_denied", False, telegram.SIGNED_OUT),
            ),
            (
                "reply unknown",
                lambda: None,
                telegram_send,
                {**send, "reply_to": 999},
                {},
                ("upstream_error", False, telegram.REFUSED.format(code="REPLY_MESSAGE_ID_INVALID")),
            ),
            (
                "resolve flood",
                lambda: double.fail("contacts.resolveUsername", "FLOOD_WAIT_7", 420),
                telegram_send,
                send,
                {},
                ("limit_exceeded", False, telegram.FLOOD.format(seconds=7)),
            ),
            (
                "resolve broken",
                lambda: double.drop("contacts.resolveUsername"),
                telegram_send,
                send,
                {},
                ("timeout", True, telegram.NOT_REACHED),
            ),
            (
                "broken after it left",
                lambda: double.drop_after("messages.sendMessage"),
                telegram_send,
                send,
                {},
                ("timeout", False, telegram.UNSURE),
            ),
            (
                "private channel",
                lambda: double.fail("messages.getHistory", "CHANNEL_PRIVATE", 400),
                telegram_find,
                news,
                {},
                ("not_found", False, telegram.NO_CHAT),
            ),
            (
                "history broken",
                lambda: double.drop("messages.getHistory"),
                telegram_find,
                news,
                {},
                ("timeout", True, telegram.SLOW),
            ),
            (
                "unknown channel",
                lambda: None,
                telegram_find,
                {"item": ITEM, "chat": "-1009999"},
                {},
                ("not_found", False, telegram.NO_CHAT),
            ),
            (
                "unknown group",
                lambda: None,
                telegram_find,
                {"item": ITEM, "chat": "-9999"},
                {},
                ("not_found", False, telegram.NO_CHAT),
            ),
            (
                "app refused",
                lambda: None,
                telegram_find,
                {"item": ITEM},
                {"api_id": "7"},
                ("upstream_error", False, telegram.REFUSED.format(code="API_ID_INVALID")),
            ),
            (
                "no connection",
                lambda: double.refuse_connections(True),
                telegram_send,
                send,
                {},
                ("timeout", True, telegram.NOT_REACHED),
            ),
            (
                "signed out",
                signed_out,
                telegram_send,
                send,
                {"session": stale},
                ("rights_denied", False, telegram.SIGNED_OUT),
            ),
        ]
        for label, setup, work, params, fields, expected in cases:
            setup()
            serve_use(env.hub, [_answer(scene, fields=fields)])
            with pytest.raises(OperationFailed) as caught:
                await work(operation_context(env, op_env, params))
            found = caught.value
            assert (found.code, found.retryable, found.message) == expected, label
        assert [entry["text"] for entry in double.sent(account)] == ["hi"]  # only the one that broke after it left
        results = [row["detail"]["result"] for row in op_env.audits()]
        assert results == [expected[0] for *_rest, expected in cases]
        for row in op_env.audits():
            AuditBody.model_validate(row)

    run(store_dsn, body)


def test_every_end_of_the_transport_and_every_server_error_is_mapped_and_audited(store_dsn: str, scene: Scene) -> None:
    """Review 1 of #991 (D1, D2): a clean close (FIN, `asyncio.IncompleteReadError`) and a reset, before or after the
    request left, and Telegram's 500 and -503: after a send left it may have been sent (never retried), before it
    nothing was sent, a read is retryable; every outcome writes its `vault.telegram` row."""

    async def body(env: Env, op_env: OpEnv) -> None:
        double, account = scene.double, scene.account
        send = {"item": ITEM, "chat": "@bob_example", "text": "hi"}
        news = {"item": ITEM, "chat": "@news_example"}
        cases: list[tuple[str, Callable[[], object], Any, dict[str, Any], tuple[str, bool, str]]] = [
            (
                "closed after it left",
                lambda: double.drop_after("messages.sendMessage", clean=True),
                telegram_send,
                send,
                ("timeout", False, telegram.UNSURE),
            ),
            (
                "closed before it left",
                lambda: double.drop("contacts.resolveUsername", clean=True),
                telegram_send,
                send,
                ("timeout", True, telegram.NOT_REACHED),
            ),
            (
                "closed while connecting",
                lambda: double.drop("users.getUsers", clean=True),
                telegram_send,
                send,
                ("timeout", True, telegram.NOT_REACHED),
            ),
            (
                "closed while reading",
                lambda: double.drop("messages.getHistory", clean=True),
                telegram_find,
                news,
                ("timeout", True, telegram.SLOW),
            ),
            (
                "server error after it left",
                lambda: double.fail("messages.sendMessage", "INTERNAL", 500),
                telegram_send,
                send,
                ("upstream_error", False, telegram.UNSURE_SERVER),
            ),
            (
                "server timeout after it left",
                lambda: double.fail("messages.sendMessage", "Timeout", -503),
                telegram_send,
                send,
                ("upstream_error", False, telegram.UNSURE_SERVER),
            ),
            (
                "server error before it left",
                lambda: double.fail("contacts.resolveUsername", "INTERNAL", 500),
                telegram_send,
                send,
                ("upstream_error", True, telegram.SERVER_FAILED),
            ),
            (
                "server error while reading",
                lambda: double.fail("messages.getHistory", "Timeout", -503),
                telegram_find,
                news,
                ("upstream_error", True, telegram.READ_SERVER_FAILED),
            ),
            (
                "moved to another data centre",
                lambda: double.fail("messages.sendMessage", "USER_MIGRATE_4", 303),
                telegram_send,
                send,
                ("upstream_error", False, telegram.MIGRATED),
            ),
        ]
        for label, setup, work, params, expected in cases:
            setup()
            serve_use(env.hub, [_answer(scene)])
            with pytest.raises(OperationFailed) as caught:
                await work(operation_context(env, op_env, params))
            found = caught.value
            assert (found.code, found.retryable, found.message) == expected, label
        assert [entry["text"] for entry in double.sent(account)] == ["hi"]  # only the one closed after it left
        results = [row["detail"]["result"] for row in op_env.audits()]
        assert results == [expected[0] for *_rest, expected in cases]

    run(store_dsn, body)


def test_every_transport_error_code_and_protocol_failure_is_mapped_by_its_phase(
    store_dsn: str, scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 pass 2 of #991 (E1): Telegram's transport error codes -404, -429 and -444 - as raw bytes
    (`InvalidBufferError`) or inside a packet (-404: `AuthKeyNotFound`) - and any other exception of the client: after
    a send left it may have been sent (never retried), before it nothing was read or sent; every outcome writes its
    `vault.telegram` row. The expected sentence is named (`telegram.<NAME>`)."""
    real_send, real_resolve, real_chats = telegram.send, telegram.resolve, telegram.find_chats

    async def send_then_break(*args: Any) -> dict[str, Any]:
        await real_send(*args)
        raise RuntimeError("the client broke after the request left")

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the client broke")

    def patch(name: str, replacement: Callable[..., Any]) -> Callable[[], None]:
        return lambda: monkeypatch.setattr(telegram, name, replacement)

    async def body(env: Env, op_env: OpEnv) -> None:
        double, account = scene.double, scene.account
        send = {"item": ITEM, "chat": "@bob_example", "text": "hi"}
        news = {"item": ITEM, "chat": "@news_example"}
        method = "messages.sendMessage"

        def code(name: str, number: int, **how: bool) -> Callable[[], None]:
            return lambda: double.transport_error(name, number, **how)

        cases: list[tuple[str, Callable[[], None], Any, dict[str, Any], tuple[str, bool, str]]] = [
            (
                "-429 after it left",
                code(method, 429, after=True),
                telegram_send,
                send,
                ("upstream_error", False, "UNSURE"),
            ),
            (
                "-404 after it left",
                code(method, 404, after=True),
                telegram_send,
                send,
                ("upstream_error", False, "UNSURE"),
            ),
            (
                "-444 after it left",
                code(method, 444, after=True),
                telegram_send,
                send,
                ("upstream_error", False, "UNSURE"),
            ),
            (
                "-404 in a packet after it left",
                code(method, 404, after=True, framed=True),
                telegram_send,
                send,
                ("upstream_error", False, "UNSURE"),
            ),
            (
                "-444 in a packet after it left",
                code(method, 444, after=True, framed=True),
                telegram_send,
                send,
                ("upstream_error", False, "UNSURE"),
            ),
            (
                "the client broke after it left",
                patch("send", send_then_break),
                telegram_send,
                send,
                ("upstream_error", False, "UNSURE"),
            ),
            (
                "-429 before it left",
                code("contacts.resolveUsername", 429),
                telegram_send,
                send,
                ("limit_exceeded", False, "TRANSPORT_FLOOD"),
            ),
            (
                "-404 before it left",
                code("contacts.resolveUsername", 404),
                telegram_send,
                send,
                ("rights_denied", False, "KEY_UNKNOWN"),
            ),
            (
                "-444 before it left",
                code("contacts.resolveUsername", 444),
                telegram_send,
                send,
                ("upstream_error", True, "PROTOCOL"),
            ),
            (
                "-404 in a packet while connecting",
                code("users.getUsers", 404, framed=True),
                telegram_send,
                send,
                ("rights_denied", False, "KEY_UNKNOWN"),
            ),
            (
                "-429 while reading",
                code("messages.getHistory", 429),
                telegram_find,
                news,
                ("limit_exceeded", False, "TRANSPORT_FLOOD"),
            ),
            (
                "-444 while reading",
                code("messages.getHistory", 444),
                telegram_find,
                news,
                ("upstream_error", True, "PROTOCOL"),
            ),
        ]
        for label, setup, work, params, expected in cases:
            setup()
            serve_use(env.hub, [_answer(scene)])
            with pytest.raises(OperationFailed) as caught:
                await work(operation_context(env, op_env, params))
            found, (kind, retryable, name) = caught.value, expected
            assert (found.code, found.retryable, found.message) == (kind, retryable, getattr(telegram, name)), label
            monkeypatch.setattr(telegram, "send", real_send)
        # the client broke before the send left, and while reading: nothing was read or sent
        broke = telegram.CLIENT_FAILED.format(name="RuntimeError")
        for name, work, params in (("resolve", telegram_send, send), ("find_chats", telegram_find, {"item": ITEM})):
            monkeypatch.setattr(telegram, name, broken)
            serve_use(env.hub, [_answer(scene)])
            with pytest.raises(OperationFailed) as caught:
                await work(operation_context(env, op_env, params))
            assert (caught.value.code, caught.value.retryable, caught.value.message) == ("upstream_error", False, broke)
            monkeypatch.setattr(telegram, name, real_resolve if name == "resolve" else real_chats)
        assert [entry["text"] for entry in double.sent(account)] == ["hi"] * 6  # the six that left
        results = [row["detail"]["result"] for row in op_env.audits()]
        assert results == [expected[0] for *_rest, expected in cases] + ["upstream_error"] * 2
        notes = [record.get("note") for record in double.records()]
        assert "transport error -429 after executing" in notes
        assert "transport error -404" in notes

    run(store_dsn, body)


def test_a_failing_disconnect_keeps_the_outcome_and_its_audit_row(
    store_dsn: str, scene: Scene, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Review 2 of #991: any exception of the client's disconnect after the outcome is known is logged by its class
    name only and dropped - the send's answer and its `vault.telegram` row stay."""

    async def broken_disconnect(self: Any) -> None:
        raise RuntimeError("secret detail of the disconnect")

    monkeypatch.setattr(telegram.ExecutorClient, "disconnect", broken_disconnect)

    async def body(env: Env, op_env: OpEnv) -> None:
        serve_use(env.hub, [_answer(scene)])
        sent = await telegram_send(operation_context(env, op_env, {"item": ITEM, "chat": "@bob_example", "text": "hi"}))
        assert sent["chat"]["username"] == "bob_example"
        assert _audit(env, op_env, scene)["detail"]["result"] == "ok"

    with caplog.at_level("WARNING", logger=telegram.__name__):
        run(store_dsn, body)
    assert [record.getMessage() for record in caplog.records if record.name == telegram.__name__] == [
        "telegram disconnect failed: RuntimeError"
    ]
    assert "secret detail" not in caplog.text


def test_every_connection_checks_its_address_and_no_client_shares_a_configuration(
    store_dsn: str, scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #991 (D3): the address of every connection the client opens is checked, not only the session's
    stored one (a later check refuses, nothing connects); each client has a configuration of its own."""
    answers = iter([True])

    def first_only(address: str) -> bool:  # the item's check passes, the connection's own check refuses
        return next(answers, False) and address == "127.0.0.1"

    async def body(env: Env, op_env: OpEnv) -> None:
        monkeypatch.setattr(telegramform, "PUBLIC", first_only)
        serve_use(env.hub, [_answer(scene)])
        with pytest.raises(OperationFailed) as caught:
            await telegram_find(operation_context(env, op_env, {"item": ITEM}))
        assert (caught.value.code, caught.value.message) == ("rights_denied", telegramform.PRIVATE)
        assert scene.double.journal() == []
        [row] = op_env.audits()
        assert row["detail"]["result"] == "rights_denied"

    run(store_dsn, body)
    first = telegram.executor_client(StringSession(), 1, "0" * 32)
    second = telegram.executor_client(StringSession(), 1, "0" * 32)
    type(first)._config = object()
    assert type(second)._config is None
    assert TelegramClient._config is None
    assert isinstance(first, telegram.ExecutorClient)


def test_the_executors_load_without_the_client_library(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #991 (D4): a device without telethon loads every executor; a Telegram operation then fails
    visibly."""
    monkeypatch.setitem(sys.modules, "telethon", None)
    for name in ("agent_runner.vaultuse.executors", "agent_runner.vaultuse.telegram"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    found = registry.executors()
    assert {"web.request", "telegram.find", "telegram.send"} <= set(found)
    loaded = sys.modules["agent_runner.vaultuse.executors"]
    with pytest.raises(OperationFailed) as caught:
        loaded._library()
    assert (caught.value.code, caught.value.message) == ("upstream_error", loaded.NO_LIBRARY)


def test_the_forms_and_the_hold_of_the_hub() -> None:
    """The pure parts: the formal checks, the session's form and the hold's answer."""
    with pytest.raises(CheckFailed) as refused:
        telegramform.find_check({"query": "x", "before_id": 3})
    assert refused.value.pointers == ["/params/query", "/params/before_id"]
    with pytest.raises(CheckFailed) as refused:
        telegramform.find_check({"chat": "me", "query": "a\tb"})
    assert refused.value.pointers == ["/params/query"]
    telegramform.find_check({"chat": "me", "query": "ok", "before_id": 3})
    telegramform.send_check({"text": "😀" * 2048})
    for text in ("😀" * 2049, "a\ud800"):
        with pytest.raises(CheckFailed):
            telegramform.send_check({"text": text})
    assert telegramform.utf16_length("a😀") == 3

    def session(layout: str, *values: Any) -> str:
        return "1" + base64.urlsafe_b64encode(struct.pack(layout, *values)).decode()

    assert telegramform.session_address(session(">B16sH256s", 2, bytes(15) + b"\1", 443, b"\1" * 256)) == "::1"
    zero_key = session(">B4sH256s", 2, bytes(4), 443, bytes(256))
    zero_port = session(">B4sH256s", 2, bytes(4), 0, b"\1" * 256)
    other_size = "1" + "A" * 344
    broken = "1" + "A" * 351 + "=="
    unpadded = "1" + "A" * 341  # no Base64 of whole groups
    for text in (zero_key, zero_port, other_size, broken, unpadded, "2" + "A" * 352):
        assert telegramform.session_address(text) is None
    assert telegramform.held(NOW) is None
    assert telegramform.held(HELD) == 1
    for answer in ({}, {"held_until": "x", "retry_after_seconds": 5}, {**HELD, "retry_after_seconds": 61}):
        with pytest.raises(CheckFailed):
            telegramform.held(answer)
    assert telegram.failure(ValueError("no such entity")).code == "not_found"
    assert telegram._more(object(), 0) is False
    assert item.FIELDS["telegram_account"] == (frozenset({"api_id", "api_hash", "session"}), frozenset())
