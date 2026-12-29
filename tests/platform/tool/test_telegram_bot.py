"""`telegram status|connect|link|unlink|disconnect|test` against the hub double (ADR-706, rules E-04/E-19: the settings
section "Telegram" of the web): the record `telegram_bot` sealed under the user's `CK` with the plaintext `bot_id`, the
hub's state of the bot, the link of a Telegram account through `telegram.link` to the hosted orchestrator's device,
and the canary: the bot token never in an answer, an error, stderr, the command line or a request body in plaintext."""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from agent_platform import connector, credentials, devicereq, relay, telegrambot, upkeep
from agent_platform.account import Account
from agent_platform.commands import Context
from agent_platform.errors import PlatformError
from agent_runner.crypto.agent import CROCKFORD32
from agent_runner.crypto.credential import new_header, seal_credential
from agent_runner.crypto.encoding import body_json
from agent_runner.crypto.ids import uuid7
from agent_runner.telegram import forms

from .conftest import Tool, make_tool, pair_user
from .fakes import telegram as fake
from .fakes.relay import opened, respond
from .fakes.relay import relay as relay_of
from .hubfake import HubFake, User
from .seeding import assign_device

TOKEN = "123456789:FAKE-test-token-not-real-000000000000"
CANARY = "FAKE-test-token-not-real"
OTHER_TOKEN = "987654321:FAKE-other-token-not-real-0000000000"
LINKED_AT = "2026-12-07T12:00:00.000Z"


@pytest.fixture(autouse=True)
def routes(monkeypatch: pytest.MonkeyPatch, hub: HubFake) -> None:
    monkeypatch.setattr(devicereq, "POLL_S", 0.01)
    fake.install(hub)


@contextmanager
def opened_account(tool: Tool) -> Iterator[Account]:
    found = Context(tool.env, io.StringIO()).account(argparse.Namespace(platform_root_key=None))
    try:
        yield found
    finally:
        found.close()


def connect(tool: Tool, *extra: str, token: str = TOKEN) -> tuple[int, dict[str, Any]]:
    return tool.run("telegram", "connect", "--username", "my_orchestrator_bot", *extra, stdin=token + "\n")


def account_row(user_id: int) -> dict[str, Any]:
    return {"user_id": user_id, "chat_id": user_id, "linked_at": LINKED_AT}


def with_accounts(tool: Tool, hub: HubFake, device: str, *users: int) -> None:
    """The record as the device leaves it after links (`agent_runner.telegram.linking.add_account`): the accounts added,
    the next version under the newest `CK`, authored and signed by the device that answered the link, stored as the
    hub stores the device's write (`PUT /v1/device/credentials/{owner}/telegram_bot`)."""
    with opened_account(tool) as account:
        _record, body = credentials.read_record(account, telegrambot.KIND)
    assert body is not None
    write_body(tool, hub, device, {**body, "accounts": [*body["accounts"], *(account_row(user) for user in users)]})


def write_body(tool: Tool, hub: HubFake, device: str, new: dict[str, Any]) -> None:
    """The next version of the stored record with the body `new`, authored and signed by `device` (`with_accounts`)."""
    with opened_account(tool) as account:
        record, _body = credentials.read_record(account, telegrambot.KIND)
        assert record is not None
        epoch, key = account.cred_key()
        version = int(record["header"]["version"]) + 1
        header = new_header(
            id=record["header"]["id"],
            owner=account.user_id,
            kind=telegrambot.KIND,
            version=version,
            epoch=epoch,
            author=device,
            ts=LINKED_AT,
        )
        sealed = seal_credential(key, header, body_json(new), hub.platform_devices[device].sig)
    hub.credentials[(account.user_id, telegrambot.KIND)] = {"record": sealed, "version": version}


def no_token_anywhere(hub: HubFake, *documents: object) -> None:
    for document in documents:
        assert CANARY not in json.dumps(document)
    assert CANARY.encode() not in b"".join(hub.bodies)


# --- connect and status ---------------------------------------------------------------------------------------------


def test_connect_seals_the_bot_and_status_shows_it_without_the_token(
    tool: Tool, hub: HubFake, account: User, capfd: pytest.CaptureFixture[str]
) -> None:
    _org, _wg, device = assign_device(tool, hub, account)
    assert tool.run("telegram", "status")[1] == {"ok": True, "bot": None, "state": None}
    code, done = connect(tool, "--confirm-notice")
    assert code == 0, done
    assert done == {
        "ok": True,
        "stored": True,
        "version": 1,
        "bot_id": 123456789,
        "bot_username": "my_orchestrator_bot",
        "notice": telegrambot.NOTICE,
    }
    assert fake.state(hub).use == {account.id: 123456789}
    code, shown = tool.run("telegram", "status")
    assert code == 0, shown
    bot = shown["bot"]
    assert (bot["verified"], bot["version"], bot["bot_id"], bot["bot_username"], bot["accounts"]) == (
        True,
        1,
        123456789,
        "my_orchestrator_bot",
        [],
    )
    assert bot["notice_confirmed_at"].endswith("Z")
    assert shown["state"] == {"bot_id": 123456789, "state": "unchecked", "state_at": None, "refused": 0, "blocked": 0}
    # the record opens to the full body for the user's own client, and the hub holds ciphertext only
    with opened_account(tool) as opened_by:
        _record, body = credentials.read_record(opened_by, telegrambot.KIND)
    assert body is not None
    assert body["token"] == TOKEN
    assert credentials.valid_body(telegrambot.KIND, body)
    # a new connect replaces the stored record, as the web does: the same bot keeps its linked accounts
    with_accounts(tool, hub, device, 555)
    assert [row["user_id"] for row in tool.run("telegram", "status")[1]["bot"]["accounts"]] == [555]
    report = {"state": "ok", "state_at": LINKED_AT, "refused": 2, "blocked": 1}
    fake.state(hub).reports[account.id] = report
    fake.state(hub).claimed.add(account.id)
    # the same bot again: a new version, so the hub's mirror row is `unchecked` again from the write on, with the
    # counters and the claim kept (`agent_hub.telegram.store.mirror`), and the accounts stay
    code, same = connect(tool, "--confirm-notice")
    assert (code, same["version"]) == (0, 3)
    state_after = tool.run("telegram", "status")[1]["state"]
    assert state_after == {**state_after, "bot_id": 123456789, "state": "unchecked", "refused": 2, "blocked": 1}
    assert state_after["state_at"] > LINKED_AT
    assert account.id in fake.state(hub).claimed
    assert tool.run("telegram", "status")[1]["bot"]["accounts"] == [{"user_id": 555, "linked_at": LINKED_AT}]
    code, again = connect(tool, "--confirm-notice", token=OTHER_TOKEN)
    assert (code, again["version"], again["bot_id"]) == (0, 4, 987654321)
    code, after = tool.run("telegram", "status")
    assert after["bot"]["accounts"] == []
    # another bot starts its state again, as the hub's mirror does
    assert after["state"] == {"bot_id": 987654321, "state": "unchecked", "state_at": None, "refused": 0, "blocked": 0}
    assert fake.state(hub).use == {account.id: 987654321}
    captured = capfd.readouterr()
    no_token_anywhere(hub, done, shown, same, again, after, captured.out, captured.err)


def test_a_new_token_of_a_record_that_does_not_open_starts_without_accounts(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """ADR-706 section 2: only an opened record of the same bot hands its accounts on; one whose author the reader's
    rule does not admit is replaced without them."""
    _org, _wg, device = assign_device(tool, hub, account)
    assert connect(tool, "--confirm-notice")[0] == 0
    with_accounts(tool, hub, device, 555)
    hub.credentials[(account.id, telegrambot.KIND)]["record"]["header"]["author"] = uuid7()
    code, done = connect(tool, "--confirm-notice")
    assert (code, done["version"]) == (0, 3)
    assert tool.run("telegram", "status")[1]["bot"]["accounts"] == []


def test_connect_builds_again_on_a_record_that_changed_meanwhile(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A link the device wrote between the read and the write of a new token is never lost."""
    _org, _wg, device = assign_device(tool, hub, account)
    assert connect(tool, "--confirm-notice")[0] == 0
    real = credentials.read_record
    linked = iter((888, 999))

    def racing(account_: Account, kind: str) -> Any:
        found = real(account_, kind)
        user = next(linked, None)
        if user is not None:  # the device links an account right after this read
            with_accounts(tool, hub, device, user)
        return found

    monkeypatch.setattr(telegrambot, "read_record", racing)
    code, done = connect(tool, "--confirm-notice")
    # both attempts met a concurrent link: nothing written over it, the hub's conflict is reported
    assert (code, done["error"], done["hub_error"]) == (1, "hub_refused", "version_conflict")
    assert [row["user_id"] for row in tool.run("telegram", "status")[1]["bot"]["accounts"]] == [888, 999]
    linked = iter((111,))
    code, done = connect(tool, "--confirm-notice")
    assert (code, done["version"]) == (0, 5)
    assert [row["user_id"] for row in tool.run("telegram", "status")[1]["bot"]["accounts"]] == [888, 999, 111]


def test_kept_accounts() -> None:
    body = {
        "token": TOKEN,
        "bot_id": 123456789,
        "bot_username": None,
        "accounts": [account_row(555)],
        "notice_confirmed_at": LINKED_AT,
    }
    assert telegrambot.kept_accounts(body, 123456789) == [account_row(555)]
    assert telegrambot.kept_accounts(body, 987654321) == []
    assert telegrambot.kept_accounts(None, 123456789) == []
    assert telegrambot.kept_accounts({**body, "accounts": "x"}, 123456789) == []


def test_connect_needs_the_notice_and_a_token_and_username_of_the_form(
    tool: Tool, hub: HubFake, account: User, capfd: pytest.CaptureFixture[str]
) -> None:
    refusals = [
        (connect(tool), "notice_not_confirmed"),
        (connect(tool, "--confirm-notice", token="not-a-token " + CANARY), "invalid_token"),
        (connect(tool, "--confirm-notice", token="12:" + CANARY + "-0000000"), "invalid_token"),
        (connect(tool, "--confirm-notice", token="99999999999999999999:" + "A" * 30), "invalid_token"),
        # 16 and 17 digits: longer than the pattern's 15 (also 2^53, above the largest safe integer)
        (connect(tool, "--confirm-notice", token="1" * 17 + ":" + "A" * 30), "invalid_token"),
        (connect(tool, "--confirm-notice", token="1" * 16 + ":" + "A" * 30), "invalid_token"),
        (connect(tool, "--confirm-notice", token=f"{2**53}:" + "A" * 30), "invalid_token"),
        # the form, but the ID 0, which no bot has (the contract's `bot_id` is at least 1)
        (connect(tool, "--confirm-notice", token="0000000:" + "A" * 30), "invalid_token"),
        (tool.run("telegram", "connect", "--username", "1bad", "--confirm-notice", stdin=TOKEN), "invalid_username"),
    ]
    for (code, document), reason in refusals:
        assert (code, document["error"], document["reason"]) == (1, "invalid_argument", reason)
        assert CANARY not in json.dumps(document)
    assert hub.credentials.get((account.id, telegrambot.KIND)) is None
    for name, expected in (("@my_orchestrator_bot", "my_orchestrator_bot"), ("  ", None)):
        code, done = tool.run("telegram", "connect", "--username", name, "--confirm-notice", stdin=TOKEN)
        assert (code, done["bot_username"]) == (0, expected)
    code, done = tool.run("telegram", "connect", "--confirm-notice", stdin=TOKEN)
    assert (code, done["bot_username"]) == (0, None)
    # leading zeros: the same bot (the number before the colon), stored and read back as a valid record
    code, done = tool.run("telegram", "connect", "--confirm-notice", stdin="00" + TOKEN)
    assert (code, done["bot_id"]) == (0, 123456789)
    code, status = tool.run("telegram", "status")
    assert (code, status["bot"]["verified"], status["bot"]["bot_id"]) == (0, True, 123456789)
    captured = capfd.readouterr()
    no_token_anywhere(hub, captured.out, captured.err)


def test_the_connector_runs_connect_with_the_token_on_stdin(
    tool: Tool, hub: HubFake, account: User, capfd: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    """Owner rule of 2026-12-10: what the user can do on the platform, the user's own agent can do - also connect the
    bot through the connector's `run`, with the token its user gave it in any way as the call's `stdin`. The notice
    stays explicit (without `--confirm-notice` nothing is stored), and the token is in no answer, output, log or file
    and never in a plaintext body; a token among the `args` is refused without being repeated."""
    caplog.set_level(logging.DEBUG)
    assert not hasattr(connector, "USERS_OWN")
    assert ["telegram", "connect"] not in connector.REFUSED
    refused = connector.tool_run({"args": ["telegram", "connect"], "stdin": TOKEN}, tool.env)
    assert (refused["error"], refused["reason"]) == ("invalid_argument", "notice_not_confirmed")
    on_argv = connector.tool_run({"args": ["telegram", "connect", "--confirm-notice", TOKEN]}, tool.env)
    assert on_argv["error"] == "invalid_argument"
    assert hub.credentials.get((account.id, telegrambot.KIND)) is None
    argv = ["telegram", "connect", "--username", "my_orchestrator_bot", "--confirm-notice"]
    document = connector.tool_run({"args": argv, "stdin": TOKEN}, tool.env)
    assert (document["ok"], document["bot_id"], document["bot_username"]) == (True, 123456789, "my_orchestrator_bot")
    assert document["notice"] == telegrambot.NOTICE
    assert hub.credentials.get((account.id, telegrambot.KIND)) is not None
    status = connector.tool_run({"args": ["telegram", "status"]}, tool.env)
    assert (status["ok"], status["bot"]["verified"], status["bot"]["bot_id"]) == (True, True, 123456789)
    captured = capfd.readouterr()
    no_token_anywhere(hub, refused, on_argv, document, status, captured.out, captured.err, caplog.text)
    assert files_hold(tool.root, CANARY.encode()) == []


def test_a_bot_of_another_account_is_in_use(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    """Only a bot another account's row CLAIMS (its serving device reported `ok`) is in use; a bot it only names is
    not (as `agent_hub.telegram.store.mirror` decides)."""
    assert connect(tool, "--confirm-notice")[0] == 0
    other_user = hub.add_user()
    other = make_tool(tmp_path / "other")
    pair_user(other, hub, other_user)
    # named but not claimed yet: the other account may store it too
    assert connect(other, "--confirm-notice")[0] == 0
    assert other.run("telegram", "disconnect")[1] == {"ok": True, "status": "disconnected"}
    # the first account's device confirmed the bot: its row claims it
    fake.state(hub).claimed.add(account.id)
    code, refused = connect(other, "--confirm-notice")
    assert (code, refused["error"]) == (1, "bot_in_use")
    assert "@BotFather" in refused["next"]
    assert hub.credentials.get((other_user.id, telegrambot.KIND)) is None
    # once the first account disconnects, the bot is free
    assert tool.run("telegram", "disconnect")[1] == {"ok": True, "status": "disconnected"}
    assert connect(other, "--confirm-notice")[0] == 0
    no_token_anywhere(hub, refused)


def test_connect_clears_the_body_with_the_token_after_the_write(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As `credentials set-kas` clears its body: the dict that carried the token to the write is empty afterwards, also
    after a refusal."""
    real = credentials.put_record
    bodies: list[dict[str, Any]] = []

    def kept(account_: Account, kind: str, body: dict[str, Any], *rest: Any, **named: Any) -> Any:
        bodies.append(body)
        assert body["token"] == TOKEN
        return real(account_, kind, body, *rest, **named)

    monkeypatch.setattr(telegrambot, "put_record", kept)
    assert connect(tool, "--confirm-notice")[0] == 0
    hub.override("r_credential_put", lambda request, body, kind: (403, {"error": "forbidden"}))
    assert connect(tool, "--confirm-notice")[0] == 1
    assert len(bodies) == 2
    assert bodies == [{}, {}]


def test_unlink_clears_the_body_with_the_token_after_the_write(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As `connect`: the next version's body, which carries the token, is empty after the write, also after a
    refusal."""
    _org, _wg, device = assign_device(tool, hub, account)
    assert connect(tool, "--confirm-notice")[0] == 0
    with_accounts(tool, hub, device, 555, 777)
    real = credentials.put_record
    bodies: list[dict[str, Any]] = []

    def kept(account_: Account, kind: str, body: dict[str, Any], *rest: Any) -> Any:
        bodies.append(body)
        assert body["token"] == TOKEN
        return real(account_, kind, body, *rest)

    monkeypatch.setattr(telegrambot, "put_record", kept)
    assert tool.run("telegram", "unlink", "555")[0] == 0
    hub.override("r_credential_put", lambda request, body, kind: (403, {"error": "forbidden"}))
    assert tool.run("telegram", "unlink", "777")[0] == 1
    assert bodies == [{}, {}]


def test_another_refusal_of_the_write_stays_the_hubs(tool: Tool, hub: HubFake, account: User) -> None:
    hub.override("r_credential_put", lambda request, body, kind: (403, {"error": "forbidden"}))
    code, refused = connect(tool, "--confirm-notice")
    assert (code, refused["error"], refused["hub_error"]) == (1, "hub_refused", "forbidden")
    hub.override("r_credential_put", lambda request, body, kind: (409, {"error": "id_conflict"}))
    assert connect(tool, "--confirm-notice")[1]["hub_error"] == "id_conflict"


def dropped(_body: object, _request: object) -> None:
    """The hub double closes the connection without an answer: a network error of the tool's request."""
    raise ConnectionResetError("the test drops the connection")


FAILURES: dict[str, tuple[tuple[str, str], Any]] = {
    "read_500": (("GET", telegrambot.PATH), lambda _body, _request: (500, {"error": "internal"})),
    "read_dropped": (("GET", telegrambot.PATH), dropped),
    "write_500": (("PUT", telegrambot.PATH), lambda _body, _request: (500, {"error": "internal"})),
    "write_503": (("PUT", telegrambot.PATH), lambda _body, _request: (503, {"error": "unavailable"})),
    "write_400": (
        ("PUT", telegrambot.PATH),
        lambda _body, _request: (400, {"error": "request_invalid", "detail": {"pointers": ["/bot_id"]}}),
    ),
    "write_version_conflict": (("PUT", telegrambot.PATH), lambda _body, _request: (409, {"error": "version_conflict"})),
    "write_bot_in_use": (
        ("PUT", telegrambot.PATH),
        lambda _body, _request: (409, {"error": "id_conflict", "detail": {"reason": "bot_in_use"}}),
    ),
    "write_dropped": (("PUT", telegrambot.PATH), dropped),
}


def files_hold(root: Path, needle: bytes) -> list[Path]:
    return [path for path in root.rglob("*") if path.is_file() and needle in path.read_bytes()]


@pytest.mark.parametrize("failure", sorted(FAILURES))
def test_the_token_stays_out_of_every_failure_of_connect(
    *,
    tool: Tool,
    hub: HubFake,
    account: User,
    capfd: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    failure: str,
) -> None:
    """Every error path of `telegram connect`: the hub's refusals, its 5xx and a dropped connection, on the read of the
    stored record and on the write. The token is in no answer, exception, log, output, file or plaintext body."""
    caplog.set_level(logging.DEBUG)
    route, hook = FAILURES[failure]
    hub.hooks[route] = hook
    code, document = connect(tool, "--confirm-notice")
    assert code == 1, document
    if failure == "write_bot_in_use":
        assert document["error"] == "bot_in_use"
    del hub.hooks[route]
    # the same path called directly: the exception itself and its fields name no token
    hub.hooks[route] = hook
    args = argparse.Namespace(confirm_notice=True, username="my_orchestrator_bot")
    with opened_account(tool) as opened_by, pytest.raises(PlatformError) as raised:
        telegrambot.connect(opened_by, args, Context(tool.env, io.StringIO(TOKEN)))
    del hub.hooks[route]
    error = raised.value
    assert error.code == document["error"]
    for text in (str(error), repr(error), repr(error.args), json.dumps(error.fields), json.dumps(error.detail)):
        assert CANARY not in text
    assert error.__context__ is None or CANARY not in repr(error.__context__)
    captured = capfd.readouterr()
    no_token_anywhere(hub, document, captured.out, captured.err, caplog.text)
    assert files_hold(tool.root, CANARY.encode()) == []
    assert hub.credentials.get((account.id, telegrambot.KIND)) is None


@pytest.mark.parametrize(
    "argv",
    [
        ("telegram", "connect", "--confirm-notice", TOKEN),
        ("telegram", "connect", "--confirm-notice", f"--token={TOKEN}"),
        ("telegram", "connect", "--confirm-notice", "--username", TOKEN),
    ],
)
def test_a_token_given_on_the_command_line_is_refused_without_repeating_it(
    tool: Tool, hub: HubFake, account: User, capfd: pytest.CaptureFixture[str], argv: tuple[str, ...]
) -> None:
    """The token is read from stdin only: a token on the command line is not taken, and the refusal does not echo it."""
    code, document = tool.run(*argv)
    assert (code, document["error"]) == (1, "invalid_argument")
    captured = capfd.readouterr()
    no_token_anywhere(hub, document, captured.out, captured.err)
    assert hub.credentials.get((account.id, telegrambot.KIND)) is None


def test_status_of_a_record_that_does_not_open(tool: Tool, hub: HubFake, account: User) -> None:
    assert connect(tool, "--confirm-notice")[0] == 0
    header = hub.credentials[(account.id, telegrambot.KIND)]["record"]["header"]
    author = header["author"]
    header["author"] = uuid7()  # nobody the reader's rule admits
    assert tool.run("telegram", "status")[1]["bot"] == {"verified": False, "reason": "unverifiable"}
    header["author"], header["epoch"] = author, 99  # an admitted author, but the signature no longer verifies
    assert tool.run("telegram", "status")[1]["bot"] == {"verified": False, "reason": "unverifiable"}


def test_only_the_telegram_bot_record_opens_with_a_device_as_author(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-082 section 9.5 admits no device as the author of a record the tool opens; ADR-706 section 3 makes the
    `telegram_bot` record, whose next version the linking device writes, the one exception: a `personal_rules` record
    signed by a device entitled to the user's `CK` stays unopened."""
    _org, _wg, device = assign_device(tool, hub, account)
    with opened_account(tool) as opened_by:
        epoch, key = opened_by.cred_key()
        header = new_header(
            id=uuid7(),
            owner=opened_by.user_id,
            kind="personal_rules",
            version=1,
            epoch=epoch,
            author=device,
            ts=LINKED_AT,
        )
        sealed = seal_credential(key, header, body_json({"text": "Be brief."}), hub.platform_devices[device].sig)
    hub.credentials[(account.id, "personal_rules")] = {"record": sealed, "version": 1}
    with opened_account(tool) as opened_by:
        record, body = credentials.read_record(opened_by, "personal_rules")
        assert record is not None
        assert body is None
        assert credentials._reader_key(opened_by, device, "personal_rules") is None
        assert credentials._reader_key(opened_by, device, telegrambot.KIND) == hub.platform_devices[device].sig_public()
        # `credentials list` keeps its rule (ADR-082 section 9.5): an entitled device is an author there
        assert credentials.author_key(opened_by, device) == hub.platform_devices[device].sig_public()


def test_a_sealed_body_of_another_form_is_never_shown_linked_or_unlinked(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """A record that opens and verifies, but whose body breaks the contract's rules (`valid_telegram_bot`: here a
    `bot_id` that is not the number before the token's colon), is `params_invalid` for `status` and no bot for `link`
    and `unlink`; nothing is written on it."""
    _org, _wg, device = assign_device(tool, hub, account)
    assert connect(tool, "--confirm-notice")[0] == 0
    with opened_account(tool) as opened_by:
        _record, body = credentials.read_record(opened_by, telegrambot.KIND)
    assert body is not None
    write_body(tool, hub, device, {**body, "bot_id": 42, "accounts": [account_row(555)]})
    stored = hub.credentials[(account.id, telegrambot.KIND)]["version"]
    assert tool.run("telegram", "status")[1]["bot"] == {"verified": False, "reason": "params_invalid"}
    assert tool.run("telegram", "unlink", "555")[1]["reason"] == "no_telegram_bot"
    assert tool.run("telegram", "link")[1]["reason"] == "no_telegram_bot"
    assert hub.credentials[(account.id, telegrambot.KIND)]["version"] == stored


@pytest.mark.parametrize(
    "answer",
    [
        {},
        {"telegram": "x"},
        {"telegram": {"bot_id": "1", "state": "ok", "state_at": None, "refused": 0, "blocked": 0}},
        {"telegram": {"bot_id": 0, "state": "ok", "state_at": None, "refused": 0, "blocked": 0}},
        {"telegram": {"bot_id": 1, "state": "odd", "state_at": None, "refused": 0, "blocked": 0}},
        {"telegram": {"bot_id": 1, "state": "ok", "state_at": 5, "refused": 0, "blocked": 0}},
        {"telegram": {"bot_id": 1, "state": "ok", "refused": 0, "blocked": 0}},  # `state_at` missing: no `internal`
        {"telegram": {"bot_id": 1, "state": "ok", "state_at": "yesterday", "refused": 0, "blocked": 0}},
        {"telegram": {"bot_id": 1, "state": "ok", "state_at": None, "refused": 2**31, "blocked": 0}},
        {"telegram": {"bot_id": 1, "state": "ok", "state_at": None, "refused": 0, "blocked": 2**31}},
        {"telegram": {"bot_id": 1, "state": "ok", "state_at": None, "refused": -1, "blocked": 0}},
        {"telegram": {"bot_id": 1, "state": "ok", "state_at": None, "refused": 0, "blocked": True}},
    ],
)
def test_a_hub_state_of_another_shape_is_refused(tool: Tool, hub: HubFake, account: User, answer: object) -> None:
    fake.state(hub).raw[account.id] = answer
    code, document = tool.run("telegram", "status")
    assert (code, document["error"], document["reason"]) == (1, "hub_refused", "response_invalid")


def test_status_shows_the_reported_state_as_it_is(tool: Tool, hub: HubFake, account: User) -> None:
    assert connect(tool, "--confirm-notice")[0] == 0
    report = {"state": "token_revoked", "state_at": LINKED_AT, "refused": 3, "blocked": 1}
    fake.state(hub).reports[account.id] = report
    assert tool.run("telegram", "status")[1]["state"] == {"bot_id": 123456789, **report}


# --- unlink and disconnect ------------------------------------------------------------------------------------------


def test_unlink_writes_the_next_version_without_the_account(tool: Tool, hub: HubFake, account: User) -> None:
    _org, _wg, device = assign_device(tool, hub, account)
    assert tool.run("telegram", "unlink", "555")[1]["reason"] == "no_telegram_bot"
    assert connect(tool, "--confirm-notice")[0] == 0
    with_accounts(tool, hub, device, 555, 777)
    # the device that linked the accounts wrote the version the user's agent opens and builds on
    assert hub.credentials[(account.id, telegrambot.KIND)]["record"]["header"]["author"] == device
    code, done = tool.run("telegram", "unlink", "555")
    assert code == 0, done
    assert (done["version"], done["unlinked"]) == (3, 555)
    assert hub.credentials[(account.id, telegrambot.KIND)]["record"]["header"]["author"] != device
    assert [row["user_id"] for row in tool.run("telegram", "status")[1]["bot"]["accounts"]] == [777]
    refused = tool.run("telegram", "unlink", "555")[1]
    assert (refused["error"], refused["reason"]) == ("not_found", "account_not_linked")
    assert "agent-platform telegram status" in refused["next"]
    for bad in ("0", "abc", str(2**53)):
        assert tool.run("telegram", "unlink", bad)[1]["error"] == "invalid_argument"
    no_token_anywhere(hub, done)


def test_unlink_builds_again_on_a_record_that_changed_meanwhile(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A link the device wrote between the read and the write is never lost."""
    _org, _wg, device = assign_device(tool, hub, account)
    assert connect(tool, "--confirm-notice")[0] == 0
    with_accounts(tool, hub, device, 555)
    real = credentials.read_record
    linked = iter((888, 999))

    def racing(account_: Account, kind: str) -> Any:
        found = real(account_, kind)
        user = next(linked, None)
        if user is not None:  # the device links an account right after this read
            with_accounts(tool, hub, device, user)
        return found

    monkeypatch.setattr(telegrambot, "read_record", racing)
    code, done = tool.run("telegram", "unlink", "555")
    # both attempts met a concurrent link: nothing written over it, the hub's conflict is reported
    assert (code, done["error"], done["hub_error"]) == (1, "hub_refused", "version_conflict")
    assert [row["user_id"] for row in tool.run("telegram", "status")[1]["bot"]["accounts"]] == [555, 888, 999]
    linked = iter((111,))
    code, done = tool.run("telegram", "unlink", "555")
    assert code == 0, done
    assert [row["user_id"] for row in tool.run("telegram", "status")[1]["bot"]["accounts"]] == [888, 999, 111]


def test_unlink_of_a_bot_another_account_claimed_meanwhile_is_in_use(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path
) -> None:
    """The next version names the stored bot again: once another account's device confirmed the same bot (its row
    claims it, while this record only names it), the hub's `409 id_conflict` (`bot_in_use`) is `bot_in_use`, as for
    `connect`, and nothing is written."""
    _org, _wg, device = assign_device(tool, hub, account)
    assert connect(tool, "--confirm-notice")[0] == 0
    with_accounts(tool, hub, device, 555)
    other_user = hub.add_user()
    other = make_tool(tmp_path / "other")
    pair_user(other, hub, other_user)
    assert connect(other, "--confirm-notice")[0] == 0
    fake.state(hub).claimed.add(other_user.id)
    stored = hub.credentials[(account.id, telegrambot.KIND)]["version"]
    code, refused = tool.run("telegram", "unlink", "555")
    assert (code, refused["error"]) == (1, "bot_in_use")
    assert "@BotFather" in refused["next"]
    assert hub.credentials[(account.id, telegrambot.KIND)]["version"] == stored
    assert [row["user_id"] for row in tool.run("telegram", "status")[1]["bot"]["accounts"]] == [555]
    no_token_anywhere(hub, refused)


def test_disconnect_deletes_the_record_and_counts_a_missing_one_as_done(
    tool: Tool, hub: HubFake, account: User
) -> None:
    assert connect(tool, "--confirm-notice")[0] == 0
    assert tool.run("telegram", "disconnect")[1] == {"ok": True, "status": "disconnected"}
    assert hub.credentials.get((account.id, telegrambot.KIND)) is None
    assert tool.run("telegram", "status")[1] == {"ok": True, "bot": None, "state": None}
    assert tool.run("telegram", "disconnect")[1] == {"ok": True, "status": "disconnected"}


def test_disconnect_reports_another_refusal() -> None:
    class Refusing:
        def call(self, method: str, path: str) -> Any:
            raise PlatformError("hub_refused", hub_error="forbidden")

    with pytest.raises(PlatformError) as refused:
        telegrambot.disconnect(Refusing(), None, None)  # type: ignore[arg-type]
    assert refused.value.fields["hub_error"] == "forbidden"


class Answering:
    """An account whose hub answers `POST /v1/me/telegram/test` with `answer`, or refuses it."""

    def __init__(self, answer: dict[str, Any] | PlatformError) -> None:
        self.answer = answer
        self.calls: list[tuple[str, str, object]] = []

    def call(self, method: str, path: str, body: object = None) -> dict[str, Any]:
        self.calls.append((method, path, body))
        if isinstance(self.answer, PlatformError):
            raise self.answer
        return self.answer


def test_test_orders_one_test_message() -> None:
    """ADR-1495 section 4: `telegram test` is `POST /v1/me/telegram/test` with an empty body."""
    key = str(uuid7())
    account = Answering({"message_id": key, "ordered": True})
    assert telegrambot.test(account, None, None) == {"message_id": key, "ordered": True}  # type: ignore[arg-type]
    assert account.calls == [("POST", "/v1/me/telegram/test", {})]
    kept = Answering({"message_id": key, "ordered": False})
    assert telegrambot.test(kept, None, None)["ordered"] is False  # type: ignore[arg-type]


def test_test_without_an_orchestrator_and_other_refusals() -> None:
    conflict = PlatformError("hub_refused", hub_error="conflict")
    conflict.detail = {"reason": "no_orchestrator"}
    with pytest.raises(PlatformError) as refused:
        telegrambot.test(Answering(conflict), None, None)  # type: ignore[arg-type]
    assert (refused.value.code, refused.value.fields["reason"]) == ("no_device", "no_orchestrator")
    with pytest.raises(PlatformError) as other:
        telegrambot.test(Answering(PlatformError("hub_refused", hub_error="forbidden")), None, None)  # type: ignore[arg-type]
    assert other.value.fields["hub_error"] == "forbidden"
    with pytest.raises(PlatformError) as invalid:
        telegrambot.test(Answering({"message_id": 3}), None, None)  # type: ignore[arg-type]
    assert invalid.value.fields["reason"] == "response_invalid"


# --- link -----------------------------------------------------------------------------------------------------------


def hosted(hub: HubFake, user: User, device: str | None, phase: str = "running") -> None:
    """`GET /v1/me/orchestrator` as `agent_hub.agents.hosted.view` answers it (the fake checks the contract)."""
    session = None if device is None else {"session_id": uuid7(), "state": "idle", "device_id": device}
    fake.state(hub).hosted[user.id] = {
        "task_id": uuid7(),
        "number": 1,
        "org_id": uuid7(),
        "wg_id": uuid7(),
        "task_state": "open",
        "created_at": LINKED_AT,
        "session": session,
        "agent": None,
        "status": {
            "phase": phase,
            "step": None,
            "since": LINKED_AT,
            "reason": None,
            "until": None,
            "resumable": False,
            "prompt_waiting": False,
        },
    }


def expected_hash(code: str) -> str:
    digest = hashlib.sha256(b"telegram-link\x00" + code.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def test_link_sends_the_code_hash_to_the_orchestrators_device_and_follows_it(
    tool: Tool, hub: HubFake, account: User
) -> None:
    _org, _wg, device = assign_device(tool, hub, account)
    assert connect(tool, "--confirm-notice")[0] == 0
    hosted(hub, account, device)
    fake.state(hub).reports[account.id] = {"state": "ok", "state_at": LINKED_AT, "refused": 0, "blocked": 0}
    code, started = tool.run("telegram", "link")
    assert code == 0, started
    found = started["code"]
    assert len(found) == 8
    assert set(found) <= set(CROCKFORD32)
    assert started["send"] == f"/start {found}"
    assert started["link"] == f"https://t.me/my_orchestrator_bot?start={found}"
    assert (started["state"], started["device_id"]) == ("waiting", device)
    assert started["expires_at"]
    # the code, the line to send and the deep link are secrets of the answer (as the enrollment code of `devices`)
    assert started["secret_fields"] == ["code", "send", "link"]
    request = started["request_id"]
    stored = relay_of(hub).requests[request]
    assert (stored["kind"], stored["device_id"]) == ("telegram.link", device)
    # the device gets only the hash of the code, never the code
    assert opened(hub, request) == {"code_hash": expected_hash(found)}
    assert forms.code_hash(found) == expected_hash(found)
    assert found not in json.dumps(stored["envelope"])
    respond(hub, request, {"step": "done"}, final=True)
    assert tool.run("telegram", "link", "--request", request)[1] == {
        "ok": True,
        "request_id": request,
        "device_id": device,
        "state": "linked",
    }
    no_token_anywhere(hub, started)


def test_link_to_a_device_without_the_telegram_bridge_names_it(tool: Tool, hub: HubFake, account: User) -> None:
    """Production 2026-12-10: the device of the hosted orchestrator ran a runner without the bridge and answered each
    link `failed upstream_error` at once. The hub refuses such a link (`409 peer_outdated`, `agent_hub.requests.store`);
    the tool passes the refusal on with the device to update, and no request is stored (the guide's Telegram
    section)."""
    _org, _wg, device = assign_device(tool, hub, account)
    assert connect(tool, "--confirm-notice")[0] == 0
    hosted(hub, account, device)
    relay_of(hub).features[device] = ["log.admit", "task.model"]  # a runner of before the bridge
    code, refused = tool.run("telegram", "link")
    assert code == 1, refused
    assert (refused["error"], refused["hub_error"], refused["devices"]) == ("hub_refused", "peer_outdated", [device])
    assert relay_of(hub).requests == {}
    relay_of(hub).features[device] = ["log.admit", "task.model", "telegram"]
    code, started = tool.run("telegram", "link")
    assert (code, started["device_id"]) == (0, device)


def test_link_gives_the_deep_link_only_while_the_bot_is_ok(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-706 sections 3 and 7: the username is never checked against `getMe`, so the deep link waits for the state
    `ok`; in every other state the answer has `link` null and keeps the line to send."""
    _org, _wg, device = assign_device(tool, hub, account)
    assert connect(tool, "--confirm-notice")[0] == 0
    hosted(hub, account, device)
    for state in forms.STATES:
        fake.state(hub).reports[account.id] = {"state": state, "state_at": LINKED_AT, "refused": 0, "blocked": 0}
        code, started = tool.run("telegram", "link")
        assert code == 0, (state, started)
        assert started["send"] == f"/start {started['code']}", state
        expected = f"https://t.me/my_orchestrator_bot?start={started['code']}" if state == "ok" else None
        assert started["link"] == expected, state
    # a refused read of the state sends no request: no code is lost on its way
    fake.state(hub).raw[account.id] = {"other": True}
    pending = dict(relay_of(hub).requests)
    code, refused = tool.run("telegram", "link")
    assert (code, refused["error"], refused["reason"]) == (1, "hub_refused", "response_invalid")
    assert relay_of(hub).requests.keys() == pending.keys()


def test_link_runs_inside_the_upkeep_of_a_writing_command(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`telegram link` sends a request that leads to a credential write (as `github connect` and `claude login`): the
    owed rotations and the credential-key check run first (`upkeep.around`, `writes=True`)."""
    _org, _wg, device = assign_device(tool, hub, account)
    assert connect(tool, "--confirm-notice")[0] == 0
    hosted(hub, account, device)
    real = upkeep.around
    seen: list[str] = []

    def around(opened: Account, work: Any) -> Any:
        seen.append("before")
        return real(opened, work)

    monkeypatch.setattr(upkeep, "around", around)
    code, started = tool.run("telegram", "link")
    assert code == 0, started
    assert seen == ["before"]
    seen.clear()
    assert tool.run("telegram", "status")[0] == 0  # a read: no upkeep
    assert seen == []


def test_a_link_goes_only_to_the_newest_main_sessions_device(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-706 sections 3 and 10: the double answers as the hub (`agent_hub.requests.store._telegram_slot`): a new
    `telegram.link` ends the user's open one on any device, and a link to a device that is not the newest main
    session's is `403 device_not_assigned`."""
    _org, _wg, first = assign_device(tool, hub, account)
    _org, _wg, second = assign_device(tool, hub, account)
    assert connect(tool, "--confirm-notice")[0] == 0
    hosted(hub, account, first)
    earlier = tool.run("telegram", "link")[1]["request_id"]
    # the orchestrator moved: the new link goes to the second device and ends the one still open on the first
    hosted(hub, account, second)
    later = tool.run("telegram", "link")[1]
    assert later["device_id"] == second
    assert relay_of(hub).requests[earlier]["state"] == "failed"
    assert relay_of(hub).requests[later["request_id"]]["state"] == "pending"
    # a tool that still sees the first device: the hub refuses the link there
    hosted(hub, account, first)
    fake.state(hub).raw_hosted[account.id] = {"orchestrator": fake.state(hub).hosted[account.id], "orchestrators": []}
    hosted(hub, account, second)
    code, refused = tool.run("telegram", "link")
    assert code == 1
    assert "device_not_assigned" in json.dumps(refused)
    assert relay_of(hub).requests[later["request_id"]]["state"] == "pending"


def test_a_link_that_expired_or_failed(tool: Tool, hub: HubFake, account: User) -> None:
    """`timeout` is the state `expired`; every other failure of the device is `device_request_failed` - also
    `code_invalid`, which no device answers a link with any more (wrong codes bar their sender, never the request)."""
    _org, _wg, device = assign_device(tool, hub, account)
    assert tool.run("telegram", "connect", "--confirm-notice", stdin=TOKEN)[0] == 0
    hosted(hub, account, device, "paused")
    relay_of(hub).script["telegram.link"] = [[({"step": "failed", "code": "timeout"}, True)]]
    code, done = tool.run("telegram", "link")
    assert (code, done["state"], done["link"]) == (0, "expired", None)
    for failure in ("busy", "code_invalid"):
        relay_of(hub).script["telegram.link"] = [[({"step": "failed", "code": failure}, True)]]
        code, failed = tool.run("telegram", "link")
        assert (code, failed["error"], failed["failure"]) == (1, "device_request_failed", failure)


def test_link_answers_the_code_at_once_and_keeps_it_off_stderr(
    tool: Tool, hub: HubFake, account: User, capfd: pytest.CaptureFixture[str]
) -> None:
    """The link code is a bearer secret: in the answer under `secret_fields` only, never on stderr. A new link answers
    at once - a wait first would hold back the code the user must send -, so `--wait` without `--request` sends
    nothing; `--request <id> --wait N` follows the request."""
    _org, _wg, device = assign_device(tool, hub, account)
    assert connect(tool, "--confirm-notice")[0] == 0
    hosted(hub, account, device, "connecting")
    sent = len(hub.requests)
    code, refused = tool.run("telegram", "link", "--wait", "5")
    assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", "wait_needs_request")
    assert [found.path for found in hub.requests[sent:] if found.method != "GET"] == []  # nothing was sent
    code, started = tool.run("telegram", "link")
    assert (code, started["state"]) == (0, "waiting")
    err = capfd.readouterr().err
    assert started["code"] not in err
    assert started["secret_fields"] == ["code", "send", "link"]
    respond(hub, started["request_id"], {"step": "done"}, final=True)
    code, done = tool.run("telegram", "link", "--request", started["request_id"], "--wait", "5")
    assert (code, done["state"], done["request_id"]) == (0, "linked", started["request_id"])
    assert "code" not in done
    no_token_anywhere(hub, started)


def test_a_wait_out_of_range_sends_nothing(tool: Tool, hub: HubFake, account: User) -> None:
    """`--wait` is checked before the request is sent: a new request would replace the open link."""
    _org, _wg, device = assign_device(tool, hub, account)
    assert connect(tool, "--confirm-notice")[0] == 0
    hosted(hub, account, device)
    code, started = tool.run("telegram", "link")
    assert code == 0, started
    sent = len(hub.requests)
    before = json.dumps(relay_of(hub).requests, sort_keys=True, default=str)
    for seconds in (-1, devicereq.WAIT_MAX_S + 1):
        code, refused = tool.run("telegram", "link", f"--wait={seconds}")
        assert (code, refused["error"]) == (1, "invalid_argument"), seconds
        code, refused = tool.run("telegram", "link", "--request", started["request_id"], f"--wait={seconds}")
        assert (code, refused["error"]) == (1, "invalid_argument"), seconds
    assert json.dumps(relay_of(hub).requests, sort_keys=True, default=str) == before
    assert [found.path for found in hub.requests[sent:] if found.method != "GET"] == []  # nothing was written


def test_link_needs_the_bot_room_and_the_hosted_orchestrator_on_a_known_device(
    tool: Tool, hub: HubFake, account: User
) -> None:
    _org, _wg, device = assign_device(tool, hub, account)
    assert tool.run("telegram", "link")[1]["reason"] == "no_telegram_bot"
    assert connect(tool, "--confirm-notice")[0] == 0
    # every phase without a main session that takes a link, as the contract names them
    others = ("closed", "ended", "stopping", "waiting", "starting")
    for case in ("none", "no_session", "no_device", "no_status", *others):
        if case == "none":
            fake.state(hub).hosted.pop(account.id, None)
        elif case == "no_session":
            hosted(hub, account, None)
        elif case == "no_device":
            hosted(hub, account, device)
            fake.state(hub).hosted[account.id]["session"]["device_id"] = None
        elif case == "no_status":
            fake.state(hub).raw_hosted[account.id] = {"orchestrator": {"session": {"device_id": device}, "status": "x"}}
        else:
            hosted(hub, account, device, case)
        code, refused = tool.run("telegram", "link")
        assert (code, refused["error"], refused["reason"]) == (1, "no_device", "no_orchestrator"), case
        assert "hosted orchestrator" in refused["next"]
        fake.state(hub).raw_hosted.clear()
    hosted(hub, account, uuid7())  # a device the verified logs do not name
    assert tool.run("telegram", "link")[1]["reason"] == "device_not_assigned"
    hosted(hub, account, device)
    with_accounts(tool, hub, device, *range(1, credentials.MAX_TELEGRAM_ACCOUNTS + 1))
    assert tool.run("telegram", "link")[1]["reason"] == "accounts_full"
    assert relay_of(hub).requests == {}


def test_the_device_answer_of_a_link_is_checked() -> None:
    assert devicereq.response_body("telegram.link", {"step": "done"}) == {"step": "done"}
    assert devicereq.response_body("telegram.link", {"step": "done", "user_id": 5}) is None
    assert devicereq.response_body("telegram.link", {"step": "failed", "code": "upstream_error"}) is not None


# --- the hosted orchestrator ----------------------------------------------------------------------------------------


def test_the_hosted_orchestrator_runs_these_commands_for_its_user() -> None:
    """ADR-1528: the orchestrator runs every command its user may run, also its own Telegram channel's; only the
    guest's own command for a Telegram text stays the guest's."""
    for command in ("status", "connect", "link", "unlink", "disconnect", "test", "ask"):
        assert relay.refused_in_session(["telegram", command]) is False
    assert [refused for refused in relay.SESSION_REFUSED if refused[0].startswith("telegram")] == [("telegram-prompt",)]


def test_the_form_helpers() -> None:
    assert telegrambot.parse_token(f"  {TOKEN}\n") == (TOKEN, 123456789)
    longest = int("9" * 15)  # the longest bot ID the pattern takes: 15 digits, always below 2^53 - 1
    assert longest < forms.MAX_BOT_ID == 2**53 - 1
    largest = f"{longest}:" + "A" * 30
    assert telegrambot.parse_token(largest) == (largest, longest)
    body: dict[str, Any] = {"bot_username": None, "accounts": [], "notice_confirmed_at": LINKED_AT}
    assert credentials.valid_telegram_bot({**body, "token": largest, "bot_id": longest})
    assert not credentials.valid_telegram_bot({**body, "token": f"{2**53}:" + "A" * 30, "bot_id": 2**53})
    assert not credentials.valid_telegram_bot({**body, "token": largest, "bot_id": forms.MAX_BOT_ID + 1})
    assert telegrambot.parse_username(None) is None
    assert telegrambot.deep_link(None, "ABCDEFGH") is None
    assert telegrambot.deep_link("my_bot", "ABCDEFGH") == "https://t.me/my_bot?start=ABCDEFGH"
    assert len({telegrambot.new_link_code() for _ in range(20)}) == 20
