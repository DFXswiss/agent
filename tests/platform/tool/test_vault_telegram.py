"""The owner's Telegram account in the agent tool (ADR-904 stage S2b, decisions 8 and 13): the one-time sign-in
(`vault telegram`) against the MTProto double with the real client library, stored as a sealed `telegram_account`
item; the owner's confirmation per message (`vault send`) and the held sends with their message (`vault held`,
`vault decide`) against the hub double. No output carries a field of the account."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from telethon.client.telegrambaseclient import DEFAULT_DC_ID, DEFAULT_IPV4_IP, DEFAULT_PORT
from telethon.crypto import rsa
from telethon.sessions import StringSession

from agent_doubles.mtproto.double import MtprotoDouble
from agent_platform import telegramlogin, vault
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.keys import Identity
from agent_runner.vaultuse import telegram, telegramform

from .conftest import Tool
from .fakes.vault import state_of
from .hubfake import HubFake, User
from .test_attention import World
from .test_vault import add, opened, seeded

PHONE = "+99966000001"
CODE = "24680"
PASSWORD = "correct horse battery"


@pytest.fixture
def double(monkeypatch: pytest.MonkeyPatch) -> Iterator[MtprotoDouble]:
    with MtprotoDouble() as started:
        rsa.add_key(started.rsa_public_pem(), old=False)
        # the sign-in runs as its own program (`vault.SIGN_IN_PROGRAM`): here one that first trusts the double's server
        # key, as the client library trusts Telegram's own keys, and then runs the real program
        trusting = (
            "import sys; from telethon.crypto import rsa; "
            f"rsa.add_key({started.rsa_public_pem()!r}, old=False); "
            "from agent_platform import telegramlogin; sys.exit(telegramlogin.main())"
        )
        monkeypatch.setattr(vault, "SIGN_IN_PROGRAM", (sys.executable, "-c", trusting))
        started.add_account(user_id=4242, first_name="Alice", username="alice_example", phone=PHONE, code=CODE)
        started.add_account(user_id=4343, first_name="Carol", phone="+99966000002", code="13579", password=PASSWORD)
        yield started


def _env(double: MtprotoDouble) -> dict[str, str]:
    return {telegramlogin.DC_ENV: f"{double.dc_id}:{double.host}:{double.port}"}


def _lines(double: MtprotoDouble, *rest: str, phone: str = PHONE, api_hash: str | None = None) -> str:
    return "\n".join([str(double.api_id), api_hash or double.api_hash, phone, *rest]) + "\n"


def _sign_in(tool: Tool, double: MtprotoDouble, *argv: str, stdin: str) -> tuple[int, dict[str, Any]]:
    return tool.run("vault", "telegram", *argv, stdin=stdin, env=_env(double))


def test_the_owner_signs_in_once_and_the_account_is_sealed(
    tool: Tool, hub: HubFake, account: User, double: MtprotoDouble
) -> None:
    code, added = _sign_in(tool, double, "--name", "telegram", "--purpose", "my chats", stdin=_lines(double, CODE))
    assert code == 0, added
    assert (added["kind"], added["scope"], added["version"]) == ("telegram_account", "cred", 1)
    body = opened(hub, account, added["item_id"])
    fields = body["fields"]
    assert (fields["api_id"], fields["api_hash"]) == (str(double.api_id), double.api_hash)
    assert telegramform.session_address(fields["session"]) == double.host
    assert (body["name"], body["purpose"]) == ("telegram", "my chats")
    assert fields["session"] not in json.dumps(added)
    assert double.api_hash not in json.dumps(added)
    # the account with a two-step password, into a workgroup's collection, with a tag
    code, added = _sign_in(
        tool,
        double,
        "--name",
        "carol",
        "--tag",
        "private",
        "--wg",
        World(tool, hub, account).wg,
        stdin=_lines(double, "13579", PASSWORD, phone="+99966000002"),
    )
    assert code == 0, added
    assert added["scope"] == "wg"
    # sign in again into the same item: its fields are replaced as a rotation does
    first = state_of(hub).items
    item = next(item_id for item_id, row in first.items() if row["scope"] == "cred")
    before = opened(hub, account, item)["fields"]["session"]
    code, again = _sign_in(tool, double, "--id", item, stdin=_lines(double, CODE))
    assert (code, again["version"]) == (0, 2), again
    after = opened(hub, account, item)
    assert after["fields"]["session"] != before
    assert after["name"] == "telegram"
    assert all(name in double.journal() for name in ("auth.sendCode", "auth.signIn", "auth.checkPassword"))


def test_a_sign_in_refused_by_telegram_or_by_its_form_stores_nothing(
    tool: Tool, hub: HubFake, account: User, double: MtprotoDouble
) -> None:
    item = add(tool)[1]["item_id"]  # an api_key item: no Telegram account to sign in again
    cases: list[tuple[tuple[str, ...], str, dict[str, str] | None, tuple[str, str | None]]] = [
        (("--name", "t"), _lines(double, "11111"), None, ("telegram_refused", "code")),
        (
            ("--name", "t"),
            _lines(double, "13579", "wrong", phone="+99966000002"),
            None,
            ("telegram_refused", "password"),
        ),
        (("--name", "t"), _lines(double, CODE, phone="+99966000099"), None, ("telegram_refused", "phone")),
        (("--name", "t"), _lines(double, CODE, api_hash="f" * 32), None, ("telegram_refused", "app")),
        (("--name", "t"), "x\n", None, ("invalid_argument", "api_id")),
        (("--name", "t"), f"{double.api_id}\nshort\n", None, ("invalid_argument", "api_hash")),
        (("--name", "t"), _lines(double, phone="0041"), None, ("invalid_argument", "phone")),
        (("--name", "t"), _lines(double, "12"), None, ("invalid_argument", "code")),
        (("--name", "t"), _lines(double, "13579", phone="+99966000002"), None, ("invalid_argument", "password")),
        (("--name", "t"), _lines(double, CODE), {telegramlogin.DC_ENV: "2:host:443"}, ("invalid_argument", "dc")),
        (("--name", "t"), _lines(double, CODE), {telegramlogin.DC_ENV: "2:999.1.1.1:443"}, ("invalid_argument", "dc")),
        (("--name", " "), _lines(double, CODE), None, ("invalid_argument", "item")),
        ((), _lines(double, CODE), None, ("invalid_argument", "telegram")),
        (("--name", "t", "--id", item), _lines(double, CODE), None, ("invalid_argument", "telegram")),
        (("--id", item, "--wg", uuid7()), _lines(double, CODE), None, ("invalid_argument", "telegram")),
        (("--id", item), _lines(double, CODE), None, ("invalid_argument", "kind")),
    ]
    before = len(state_of(hub).puts)
    for argv, stdin, env, expected in cases:
        code, refused = tool.run("vault", "telegram", *argv, stdin=stdin, env=env or _env(double))
        assert (code, refused["error"], refused.get("reason")) == (1, *expected), (argv, refused)
        assert double.api_hash not in json.dumps(refused)
    double.fail("auth.sendCode", "FLOOD_WAIT_60", 420)
    code, refused = _sign_in(tool, double, "--name", "t", stdin=_lines(double, CODE))
    assert (refused["error"], refused["reason"]) == ("telegram_refused", "flood")
    double.fail("auth.signIn", "PHONE_NUMBER_FLOOD", 400)
    code, refused = _sign_in(tool, double, "--name", "t", stdin=_lines(double, CODE))
    assert (refused["error"], refused["reason"]) == ("telegram_refused", "refused")
    double.refuse_connections(True)
    code, refused = _sign_in(tool, double, "--name", "t", stdin=_lines(double, CODE))
    assert refused["error"] == "telegram_unreachable"
    assert len(state_of(hub).puts) == before
    # without the variable: Telegram's own data centre, as the library names it
    assert telegramlogin.data_centre({}) == (
        DEFAULT_DC_ID,
        DEFAULT_IPV4_IP,
        DEFAULT_PORT,
    )


def test_a_number_of_another_data_centre_signs_in_at_its_home(
    tool: Tool, hub: HubFake, account: User, double: MtprotoDouble
) -> None:
    """Review 1 pass 2 of #991 (E2): Telegram answers the code request for a number of another data centre with
    `PHONE_MIGRATE_<dc>`; the sign-in moves there, asks again, signs in there (with the two-step password where the
    account has one) and the stored session holds the new home data centre. The executor's client still never
    moves."""
    double.add_dc(4)
    double.add_dc(5)
    double.fail("auth.sendCode", "PHONE_MIGRATE_4", 303)
    code, added = _sign_in(tool, double, "--name", "telegram", stdin=_lines(double, CODE))
    assert code == 0, added
    session = StringSession(opened(hub, account, added["item_id"])["fields"]["session"])
    assert (session.dc_id, session.server_address, session.port) == (4, double.host, double.port)
    assert double.journal().count("auth.sendCode") == 2
    # a move with the two-step password after it: the code and the password are asked at the home data centre
    double.fail("auth.sendCode", "PHONE_MIGRATE_5", 303)
    code, added = _sign_in(
        tool, double, "--name", "carol", stdin=_lines(double, "13579", PASSWORD, phone="+99966000002")
    )
    assert code == 0, added
    assert StringSession(opened(hub, account, added["item_id"])["fields"]["session"]).dc_id == 5
    assert "auth.checkPassword" in double.journal()
    assert telegram.SIGN_IN_OPTIONS["request_retries"] == 1
    assert telegram.CLIENT_OPTIONS["request_retries"] == 0
    assert type(telegram.new_client(StringSession(), 1, "0" * 32))._config is None


def test_a_broken_connection_or_a_transport_code_at_the_sign_in_is_named(
    tool: Tool, hub: HubFake, account: User, double: MtprotoDouble
) -> None:
    """Review 2 of #991 (D1): a clean close (`asyncio.IncompleteReadError`) at the first request, the code request or
    after the sign-in, and Telegram's transport codes -429, -404 and -444 at the sign-in answer `telegram_unreachable`
    or `telegram_refused` with their reason - never `internal` - and store nothing."""
    cases: list[tuple[Callable[[], None], tuple[str, str | None]]] = [
        (lambda: double.drop("help.getConfig", clean=True), ("telegram_unreachable", None)),
        (lambda: double.drop("auth.sendCode", clean=True), ("telegram_unreachable", None)),
        (lambda: double.drop_after("auth.signIn", clean=True), ("telegram_unreachable", None)),
        (lambda: double.transport_error("auth.sendCode", 429), ("telegram_refused", "flood")),
        (lambda: double.transport_error("auth.signIn", 404), ("telegram_refused", "refused")),
        (lambda: double.transport_error("auth.sendCode", 444), ("telegram_unreachable", None)),
    ]
    before = len(state_of(hub).puts)
    for setup, expected in cases:
        setup()
        code, refused = _sign_in(tool, double, "--name", "t", stdin=_lines(double, CODE))
        assert (code, refused["error"], refused.get("reason")) == (1, *expected), refused
    assert len(state_of(hub).puts) == before


def test_a_concurrent_write_and_an_item_that_does_not_open(
    tool: Tool, hub: HubFake, account: User, double: MtprotoDouble
) -> None:
    """A new item after a concurrent write is the hub's refusal; signing in again retries once, as `rotate` does; an
    item that does not open is never signed in to."""
    state_of(hub).conflicts = 1
    code, refused = _sign_in(tool, double, "--name", "telegram", stdin=_lines(double, CODE))
    assert (code, refused["error"], refused["hub_error"]) == (1, "hub_refused", "version_conflict")
    code, added = _sign_in(tool, double, "--name", "telegram", stdin=_lines(double, CODE))
    item = added["item_id"]
    state_of(hub).conflicts = 1
    assert _sign_in(tool, double, "--id", item, stdin=_lines(double, CODE))[1]["version"] == 2
    state_of(hub).conflicts = 2
    refused = _sign_in(tool, double, "--id", item, stdin=_lines(double, CODE))[1]
    assert (refused["error"], refused["hub_error"]) == ("hub_refused", "version_conflict")
    stranger = Identity.generate()
    alien = seeded(
        hub,
        account,
        "cred",
        account.id,
        {"name": "x", "fields": {}},
        key=account.cred_keys[1],
        signer=stranger,
        kind="telegram_account",
    )
    journal = len(double.journal())
    refused = _sign_in(tool, double, "--id", alien, stdin=_lines(double, CODE))[1]
    assert (refused["error"], refused["reason"]) == ("hub_refused", "signature_invalid")
    assert len(double.journal()) == journal


def test_the_owner_confirms_each_message_and_decides_the_held_ones(tool: Tool, hub: HubFake, account: User) -> None:
    world = World(tool, hub, account)
    item = add(tool)[1]["item_id"]
    code, switched = tool.run("vault", "send", "--id", item, "--confirm")
    assert (code, switched["send"]) == (0, {"confirm": True, "set_by": account.id})
    assert tool.run("vault", "send", "--id", item)[1]["send"] == {"confirm": False, "set_by": None}
    assert state_of(hub).sends == [{"confirm": True}, {"confirm": False}]
    refused = tool.run("vault", "send", "--id", uuid7())[1]
    assert (refused["error"], refused["hub_error"]) == ("hub_refused", "not_found")
    task = world.task("Answer Bob")
    first, second, unreadable, other = uuid7(), uuid7(), uuid7(), uuid7()
    message = {"item": item, "chat": "@bob_example", "text": "On my way", "reply_to": 12}
    world.params_event(task, first, {"operation_id": first, "type": "telegram.send", "params": message})
    world.params_event(
        task, second, {"operation_id": second, "type": "telegram.send", "params": {**message, "item": uuid7()}}
    )
    world.params_event(task, second, {"operation_id": second, "type": "telegram.find", "params": {"item": item}})
    world.params_event(task, unreadable, {"operation_id": unreadable, "type": "telegram.send", "params": "x"})
    world.params_event(task, other, {"operation_id": other, "type": "telegram.send", "params": message})

    def held(operation: str) -> dict[str, Any]:
        return {
            "operation_id": operation,
            "item_id": item,
            "task_id": task,
            "session_id": uuid7(),
            "org_id": world.org,
            "wg_id": world.wg,
            "asked_at": "2026-12-11T10:00:00.000Z",
            "until": "2026-12-11T10:15:00.000Z",
            "allow": None,
            "decided_at": None,
        }

    state_of(hub).held.extend(held(operation) for operation in (first, second, unreadable))
    code, listed = tool.run("vault", "held")
    assert code == 0, listed
    shown = {entry["operation_id"]: entry["message"] for entry in listed["confirmations"]}
    assert shown == {
        first: {"chat": "@bob_example", "text": "On my way", "reply_to": 12},
        second: None,  # the send of another item and the find are not this message
        unreadable: None,
    }
    code, decided = tool.run("vault", "decide", "--operation", first)
    assert (code, decided["confirmation"]["allow"], decided["message"]["text"]) == (0, True, "On my way")
    code, decided = tool.run("vault", "decide", "--operation", second, "--deny")
    assert (decided["confirmation"]["allow"], decided["message"]) == (False, None)
    assert [entry["operation_id"] for entry in tool.run("vault", "held")[1]["confirmations"]] == [unreadable]
    refused = tool.run("vault", "decide", "--operation", first)[1]
    assert refused["error"] == "not_found"
