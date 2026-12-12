"""The MTProto double against the real Telethon 1.46.0 client with exactly the executor's options and calls."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from telethon import TelegramClient, errors, functions, types
from telethon.sessions import StringSession

from agent_doubles.mtproto.api import Account
from agent_doubles.mtproto.double import MtprotoDouble

from .conftest import CLIENT_OPTIONS, CODE, PHONE, World, run


async def _connected(world: World, session: str | None = None) -> Any:
    client = world.client(session)
    await client.connect()
    return client


def test_a_session_string_connects_signed_in(world: World) -> None:
    async def scenario() -> None:
        client = await _connected(world)
        me = await client.get_me()
        assert (me.id, me.username, me.first_name, me.phone, me.is_self) == (
            4242,
            "alice_example",
            "Alice",
            "999660000001",
            True,
        )
        assert await client.is_user_authorized()
        assert isinstance(await client.get_input_entity("me"), types.InputPeerSelf)
        await client.disconnect()

    run(scenario())
    journal = world.double.journal()
    # connect() sends getConfig, then get_me and, signed in, getState and getDifference; get_me sends getUsers again.
    assert journal == [
        "help.getConfig",
        "users.getUsers",
        "updates.getState",
        "updates.getDifference",
        "users.getUsers",
    ]
    first = world.double.records()[0]
    assert first["wrappers"] == ["invokeWithLayer", "invokeWithoutUpdates", "initConnection"]
    assert (first["method"], first["body"], first["status"], first["note"]) == ("MTPROTO", None, 0, None)


def test_dialogs_newest_first_with_paging_and_cached_entities(world: World) -> None:
    double, account = world.double, world.account
    double.add_message(account, world.bob, "hello bob", date=1_000)
    double.add_message(account, world.group, "club news", date=3_000, from_id=501)
    double.add_message(account, world.news, "post", date=2_000)
    double.add_message(account, world.team, "standup", date=4_000, from_id=777)
    double.add_message(account, "me", "note to self", date=5_000, out=True)
    double.add_peer(account, "user", 502, "Carol")  # no messages: listed last

    async def scenario() -> None:
        client = await _connected(world)
        dialogs = await client.get_dialogs(limit=4)
        assert [d.name for d in dialogs] == ["Alice", "Team", "Book club", "News"]
        assert dialogs.total == 6
        everything = await client.get_dialogs(limit=50)
        assert [(d.id, d.message.message if d.message else None) for d in everything] == [
            (4242, "note to self"),
            (-1000000000801, "standup"),
            (-601, "club news"),
            (-1000000000701, "post"),
            (501, "hello bob"),
            (502, None),
        ]
        small = await client.get_dialogs(limit=2)
        assert [d.name for d in small] == ["Alice", "Team"]
        assert isinstance(await client.get_input_entity(-601), types.InputPeerChat)
        channel = await client.get_input_entity(-1000000000701)
        assert (channel.channel_id, channel.access_hash) == (701, world.news.access_hash)
        user = await client.get_input_entity(501)
        assert (user.user_id, user.access_hash) == (501, world.bob.access_hash)
        # Telethon pages only beyond 100 dialogs; the next page after a peer, as it would ask for it:
        after = await client(functions.messages.GetDialogsRequest(None, 0, types.InputPeerChat(601), 2, 0))
        assert isinstance(after, types.messages.DialogsSlice)
        assert [d.peer for d in after.dialogs] == [types.PeerChannel(701), types.PeerUser(501)]
        tail = await client(
            functions.messages.GetDialogsRequest(None, 0, types.InputPeerUser(501, user.access_hash), 5, 0)
        )
        assert isinstance(tail, types.messages.Dialogs)
        assert [d.peer for d in tail.dialogs] == [types.PeerUser(502)]
        await client.disconnect()

    run(scenario())
    assert world.double.journal().count("messages.getDialogs") == 5


def test_history_paging_and_search(world: World) -> None:
    double, account = world.double, world.account
    ids = [double.add_message(account, world.bob, f"Line {n}", date=1_000 + n).id for n in range(6)]
    double.add_message(account, world.group, "elsewhere line")
    assert ids == [1, 2, 3, 4, 5, 6]

    async def scenario() -> None:
        client = await _connected(world)
        bob = await client.get_input_entity("bob_example")
        newest = await client.get_messages(bob, limit=2)
        assert [m.message for m in newest] == ["Line 5", "Line 4"]
        assert newest.total == 6
        older = await client.get_messages(bob, limit=2, offset_id=4)
        assert [m.id for m in older] == [3, 2]
        everything = await client.get_messages(bob, limit=10)
        assert [m.id for m in everything] == [6, 5, 4, 3, 2, 1]
        found = await client.get_messages(bob, limit=10, search="LINE 3")
        assert [m.message for m in found] == ["Line 3"]
        assert [m.id for m in await client.get_messages(bob, limit=2, search="line")] == [6, 5]
        assert list(await client.get_messages(bob, limit=5, search="absent")) == []
        await client.disconnect()

    run(scenario())


def test_history_date_bounds_and_group_senders(world: World) -> None:
    double, account = world.double, world.account
    double.add_message(account, world.team, "early", date=100, from_id=501)
    double.add_message(account, world.team, "late", date=300, from_id=4242, out=True)

    async def scenario() -> None:
        client = await _connected(world)
        team = types.InputPeerChannel(801, world.team.access_hash)
        history = await client(functions.messages.GetHistoryRequest(team, 0, 200, 0, 10, 0, 0, 0))
        assert [m.message for m in history.messages] == ["early"]
        assert {u.id for u in history.users} == {501}
        search = await client(
            functions.messages.SearchRequest(team, "", types.InputMessagesFilterEmpty(), 200, 300, 0, 0, 10, 0, 0, 0)
        )
        assert [m.message for m in search.messages] == ["late"]
        assert {u.id for u in search.users} == {4242}
        await client.disconnect()

    run(scenario())


def test_resolve_and_send(world: World) -> None:
    async def scenario() -> None:
        client = await _connected(world)
        news = await client.get_input_entity("NEWS_example")
        assert isinstance(news, types.InputPeerChannel)
        sent = await client.send_message(news, "Hello channel", link_preview=False, parse_mode=None)
        assert (sent.id, sent.message, sent.out) == (1, "Hello channel", True)
        bob = await client.get_input_entity("bob_example")
        to_bob = await client.send_message(bob, "Hello Bob", link_preview=False, parse_mode=None)
        assert to_bob.id == 1
        saved = await client.send_message("me", "x" * 3000, link_preview=False, parse_mode=None)  # gzip_packed
        assert saved.id == 2
        with pytest.raises(ValueError, match="No user has"):
            await client.get_input_entity("nobody_example")
        assert [m.message for m in await client.get_messages(bob, limit=1)] == ["Hello Bob"]
        await client.disconnect()

    run(scenario())
    sent = world.double.sent(world.account)
    assert [(s["peer"], s["text"]) for s in sent] == [
        (world.news, "Hello channel"),
        (world.bob, "Hello Bob"),
        (world.account.me, "x" * 3000),
    ]
    assert all(isinstance(s["random_id"], int) for s in sent)
    assert "contacts.resolveUsername" in world.double.journal()


def test_a_repeated_random_id_is_refused(world: World) -> None:
    peer = types.InputPeerUser(501, world.bob.access_hash)

    async def scenario() -> None:
        client = await _connected(world)
        await client(functions.messages.SendMessageRequest(peer, "once", random_id=77))
        with pytest.raises(errors.RandomIdDuplicateError):
            await client._sender.send(functions.messages.SendMessageRequest(peer, "twice", random_id=77))
        await client.disconnect()

    run(scenario())
    assert [s["text"] for s in world.double.sent(world.account)] == ["once"]


def test_bad_peers_and_users(world: World) -> None:
    async def scenario() -> None:
        client = await _connected(world)
        with pytest.raises(errors.PeerIdInvalidError):
            await client(functions.messages.GetHistoryRequest(types.InputPeerUser(501, 1), 0, 0, 0, 1, 0, 0, 0))
        with pytest.raises(errors.PeerIdInvalidError):
            await client(functions.messages.GetHistoryRequest(types.InputPeerEmpty(), 0, 0, 0, 1, 0, 0, 0))
        users = await client(
            functions.users.GetUsersRequest([types.InputUser(501, world.bob.access_hash), types.InputUser(9, 0)])
        )
        assert [u.id for u in users] == [501]
        # Without messages in Saved Messages the account's own chat is no dialog; an offset there ends the list.
        dialogs = await client.get_dialogs(limit=10)
        assert [d.name for d in dialogs] == ["Bob", "Book club", "News", "Team"]
        none = await client(functions.messages.GetDialogsRequest(None, 0, types.InputPeerSelf(), 5, 0))
        assert none.dialogs == []
        await client.disconnect()

    run(scenario())


def test_unserved_and_unreadable_requests_and_pings(world: World) -> None:
    async def scenario() -> None:
        client = await _connected(world)
        with pytest.raises(errors.MethodInvalidError):
            await client(functions.contacts.GetContactsRequest(hash=0))
        with pytest.raises(errors.MethodInvalidError):
            await client(functions.ReqPqMultiRequest(nonce=1))
        with pytest.raises(errors.BadRequestError, match="INPUT_REQUEST_INVALID"):
            # schedule_date is an argument the double does not serve
            await client.send_message(
                "bob_example", "later", schedule=datetime.now(UTC) + timedelta(hours=1), parse_mode=None
            )
        assert (await client(functions.PingRequest(5))).ping_id == 5
        assert (await client(functions.PingDelayDisconnectRequest(6, 75))).ping_id == 6
        bob = await client.get_input_entity("bob_example")
        many = await asyncio.gather(*(client.get_messages(bob, limit=1) for _ in range(4)))  # one msg_container
        assert len(many) == 4
        await client.disconnect()

    run(scenario())
    journal = world.double.journal()
    assert f"#{functions.contacts.GetContactsRequest.CONSTRUCTOR_ID:08x}" in journal
    assert {"ping", "ping_delay_disconnect", "req_pq_multi", "messages.sendMessage"} <= set(journal)


def test_fail_hooks_surface_as_telethon_errors(world: World) -> None:
    double = world.double
    double.fail("messages.sendMessage", "CHAT_WRITE_FORBIDDEN", code=403)
    double.fail("messages.sendMessage", "FLOOD_WAIT_30", code=420)
    double.fail("messages.getHistory", "AUTH_KEY_UNREGISTERED", code=401, times=2)
    double.fail("messages.getDialogs", "SESSION_REVOKED", code=401)

    async def scenario() -> None:
        client = await _connected(world)
        bob = await client.get_input_entity("bob_example")
        with pytest.raises(errors.ChatWriteForbiddenError):
            await client(functions.messages.SendMessageRequest(bob, "b"))
        # After a flood wait Telethon refuses the same request type locally until the wait is over, so it comes last.
        with pytest.raises(errors.FloodWaitError) as flood:
            await client.send_message(bob, "a", link_preview=False, parse_mode=None)
        assert flood.value.seconds == 30
        for _ in range(2):
            with pytest.raises(errors.AuthKeyUnregisteredError):
                await client.get_messages(bob, limit=1)
        assert list(await client.get_messages(bob, limit=1)) == []
        with pytest.raises(errors.SessionRevokedError):
            await client.get_dialogs(limit=1)
        await client.disconnect()

    run(scenario())
    assert world.double.sent(world.account) == []
    failed = [r for r in world.double.records() if r["status"]]
    assert [(r["path"], r["status"], r["note"]) for r in failed] == [
        ("messages.sendMessage", 403, "CHAT_WRITE_FORBIDDEN"),
        ("messages.sendMessage", 420, "FLOOD_WAIT_30"),
        ("messages.getHistory", 401, "AUTH_KEY_UNREGISTERED"),
        ("messages.getHistory", 401, "AUTH_KEY_UNREGISTERED"),
        ("messages.getDialogs", 401, "SESSION_REVOKED"),
    ]


def test_drop_resets_the_connection_without_executing(world: World) -> None:
    world.double.drop("messages.sendMessage")

    async def scenario() -> None:
        client = await _connected(world)
        with pytest.raises(ConnectionError):
            await client.send_message("bob_example", "lost", link_preview=False, parse_mode=None)
        await client.disconnect()

    run(scenario())
    assert world.double.sent(world.account) == []
    assert world.double.records()[-1]["note"] == "dropped"


def test_drop_after_executes_then_resets(world: World) -> None:
    world.double.drop_after("messages.sendMessage")

    async def scenario() -> None:
        client = await _connected(world)
        with pytest.raises(ConnectionError):
            await client.send_message("bob_example", "kept", link_preview=False, parse_mode=None)
        await client.disconnect()

    run(scenario())
    assert [s["text"] for s in world.double.sent(world.account)] == ["kept"]
    assert world.double.records()[-1]["note"] == "dropped after executing"


@pytest.mark.parametrize(("after", "note", "kept"), [(False, "closed", []), (True, "closed after executing", ["fin"])])
def test_a_clean_close_ends_the_stream_instead_of_resetting(
    world: World, after: bool, note: str, kept: list[str]
) -> None:
    """A clean close (FIN) reaches the client as the end of the stream, not as a reset (Review 1 of #991, D1)."""
    hook = world.double.drop_after if after else world.double.drop
    hook("messages.sendMessage", clean=True)

    async def scenario() -> None:
        client = await _connected(world)
        with pytest.raises((EOFError, ConnectionError)):
            await client.send_message("bob_example", "fin", link_preview=False, parse_mode=None)
        await client.disconnect()

    run(scenario())
    assert [s["text"] for s in world.double.sent(world.account)] == kept
    assert world.double.records()[-1]["note"] == note


@pytest.mark.parametrize(("code", "name"), [(500, "INTERNAL"), (-503, "Timeout")])
def test_telegrams_own_failures_reach_the_client_as_server_errors(world: World, code: int, name: str) -> None:
    """Telegram's 500 and -503 (Review 1 of #991, D2): with `raise_last_call_error` the client raises them as
    themselves."""
    world.double.fail("messages.sendMessage", name, code)

    async def scenario() -> None:
        client = TelegramClient(
            StringSession(world.double.session_string(world.account)),
            world.double.api_id,
            world.double.api_hash,
            **{**CLIENT_OPTIONS, "request_retries": 0, "raise_last_call_error": True},
        )
        await client.connect()
        with pytest.raises((errors.ServerError, errors.TimedOutError)):
            await client.send_message("bob_example", "x", link_preview=False, parse_mode=None)
        await client.disconnect()

    run(scenario())


def _strict(world: World, session: str) -> TelegramClient:
    """A client with the executor's options (one attempt, the last error raised as itself)."""
    options = {**CLIENT_OPTIONS, "request_retries": 0, "raise_last_call_error": True}
    return TelegramClient(StringSession(session), world.double.api_id, world.double.api_hash, **options)


@pytest.mark.parametrize(
    "case",
    [
        (429, False, False, errors.InvalidBufferError),
        (404, False, False, errors.InvalidBufferError),
        (444, True, False, errors.InvalidBufferError),
        (404, True, True, errors.AuthKeyNotFound),
        (444, False, True, errors.InvalidBufferError),
    ],
)
def test_transport_error_codes_reach_the_client_as_the_library_raises_them(
    world: World, case: tuple[int, bool, bool, type[Exception]]
) -> None:
    """Telegram's transport error codes (Review 1 pass 2 of #991, E1): as 12 raw bytes Telethon raises
    `InvalidBufferError` with the code, inside a packet -404 is `AuthKeyNotFound`; executed first with `after`."""
    number, after, framed, raised = case
    kept = ["code"] if after else []
    world.double.transport_error("messages.sendMessage", number, after=after, framed=framed)

    async def scenario() -> None:
        client = _strict(world, world.double.session_string(world.account))
        await client.connect()
        with pytest.raises(raised) as caught:
            await client.send_message("bob_example", "code", link_preview=False, parse_mode=None)
        assert getattr(caught.value, "code", number) == number
        await client.disconnect()

    run(scenario())
    assert [s["text"] for s in world.double.sent(world.account)] == kept
    note = f"transport error -{number}" + (" after executing" if after else "")
    assert world.double.records()[-1]["note"] == note


def test_a_further_data_centre_takes_a_client_told_to_move(world: World) -> None:
    """`add_dc` (Review 1 pass 2 of #991, E2): ``help.getConfig`` names the further data centre at the double's
    address, so a sign-in told `PHONE_MIGRATE_4` moves there and asks again."""
    world.double.add_dc(4)
    world.double.fail("auth.sendCode", "PHONE_MIGRATE_4", 303)

    class Moving(TelegramClient):  # type: ignore[misc]
        _config = None  # Telethon keeps the configuration on the class: this test's own

    async def scenario() -> str:
        session = StringSession()
        session.set_dc(world.double.dc_id, world.double.host, world.double.port)
        options = {**CLIENT_OPTIONS, "request_retries": 1, "raise_last_call_error": True}
        client = Moving(session, world.double.api_id, world.double.api_hash, **options)
        await client.connect()
        await client.send_code_request(PHONE)
        await client.sign_in(phone=PHONE, code=CODE)
        assert client.session.dc_id == 4
        text = str(client.session.save())
        await client.disconnect()
        return text

    assert StringSession(run(scenario())).dc_id == 4
    assert world.double.journal().count("auth.sendCode") == 2


def test_drop_after_on_a_ping(world: World) -> None:
    world.double.drop_after("ping")

    async def scenario() -> None:
        client = await _connected(world)
        with pytest.raises(ConnectionError):
            await client(functions.PingRequest(1))
        await client.disconnect()

    run(scenario())


def test_refused_connections_fail_connect(world: World) -> None:
    world.double.refuse_connections(True)

    async def scenario() -> None:
        client = world.client()
        with pytest.raises(ConnectionError):
            await client.connect()
        world.double.refuse_connections(False)
        client = world.client()
        await client.connect()
        assert await client.is_user_authorized()
        await client.disconnect()

    run(scenario())


def test_revoke_answers_auth_key_unregistered(world: World) -> None:
    session = world.double.session_string(world.account)
    world.double.revoke(world.account)

    async def scenario() -> None:
        client = await _connected(world, session)
        assert await client.get_me() is None
        assert not await client.is_user_authorized()
        with pytest.raises(errors.AuthKeyUnregisteredError):
            await client.get_dialogs(limit=1)
        await client.disconnect()

    run(scenario())


def test_wrong_api_id_is_refused_on_init_connection(world: World) -> None:
    async def scenario() -> None:
        client = world.client(api_id=world.double.api_id + 1)
        with pytest.raises(errors.ApiIdInvalidError):
            await client.connect()
        await client.disconnect()

    run(scenario())
    assert world.double.records()[0]["note"] == "API_ID_INVALID"


def _sign_in_client(world: World, account: Account, password: str | None) -> str:
    async def scenario() -> str:
        client = world.fresh_client()
        await client.connect()
        assert not await client.is_user_authorized()
        sent = await client.send_code_request(PHONE)
        assert isinstance(sent.type, types.auth.SentCodeTypeApp)
        assert sent.type.length == len(CODE)
        with pytest.raises(errors.PhoneCodeInvalidError):
            await client.sign_in(phone=PHONE, code="00000")
        if password is None:
            me = await client.sign_in(phone=PHONE, code=CODE)
        else:
            with pytest.raises(errors.SessionPasswordNeededError):
                await client.sign_in(phone=PHONE, code=CODE)
            with pytest.raises(errors.PasswordHashInvalidError):
                await client.sign_in(password="not the password")
            me = await client.sign_in(password=password)
        assert me.id == account.user_id
        text: str = client.session.save()
        await client.disconnect()
        return text

    return run(scenario())


def test_one_time_sign_in_without_2fa_and_reconnect(world: World) -> None:
    text = _sign_in_client(world, world.account, None)

    async def again() -> None:
        client = await _connected(world, text)
        assert (await client.get_me()).id == 4242
        await client.disconnect()

    run(again())
    journal = world.double.journal()
    assert journal[:3] == ["req_pq_multi", "req_DH_params", "set_client_DH_params"]
    assert "auth.signIn" in journal
    assert "account.getPassword" not in journal


def test_one_time_sign_in_with_2fa(double: MtprotoDouble) -> None:
    account = double.add_account(
        user_id=4343, first_name="Dana", phone=PHONE, code=CODE, password="correct horse battery staple"
    )
    world = World(double, account, account.me, account.me, account.me, account.me)
    text = _sign_in_client(world, account, "correct horse battery staple")

    async def again() -> None:
        client = await _connected(world, text)
        assert (await client.get_me()).first_name == "Dana"
        # Signed in, account.getPassword still answers with the 2FA settings.
        password = await client(functions.account.GetPasswordRequest())
        assert password.has_password
        await client.disconnect()

    run(again())
    names = double.journal()
    assert names.count("account.getPassword") == 3
    assert names.count("auth.checkPassword") == 2
    for record in double.records():
        assert record["body"] is None


def test_sign_in_refusals(world: World) -> None:
    async def scenario() -> None:
        client = world.fresh_client()
        await client.connect()
        with pytest.raises(errors.AuthKeyUnregisteredError):
            await client(functions.account.GetPasswordRequest())
        with pytest.raises(errors.PhoneNumberInvalidError):
            await client.send_code_request("+999 66 0000999")
        with pytest.raises(errors.PhoneCodeExpiredError):
            await client(functions.auth.SignInRequest(PHONE, "no-such-hash", CODE))
        with pytest.raises(errors.PasswordHashInvalidError):
            await client(
                functions.auth.CheckPasswordRequest(types.InputCheckPasswordSRP(1, b"\x01" * 256, b"\x00" * 32))
            )
        await client.disconnect()
        wrong = world.fresh_client(api_hash="f" * 32)
        await wrong.connect()
        with pytest.raises(errors.ApiIdInvalidError):
            await wrong.send_code_request(PHONE)
        await wrong.disconnect()

    run(scenario())


def test_signed_in_account_without_2fa_reads_its_password_settings(world: World) -> None:
    async def scenario() -> None:
        client = await _connected(world)
        password = await client(functions.account.GetPasswordRequest())
        assert not password.has_password
        assert isinstance(password.new_algo, types.PasswordKdfAlgoUnknown)
        await client.disconnect()

    run(scenario())
