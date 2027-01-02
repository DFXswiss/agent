"""`agent-platform mailbox signin` and `agent-platform vault telegram` in phases through a device (ADR-4749 section 4,
D15; the device requests `mailbox.signin` and `telegram.signin`) against the hub double and a scripted device: every
phase is one call, the values of a sign-in come from standard input and go to standard output or a file only where the
caller asked for them, the result is sealed as the sign-in in one process seals it, and a hub that cannot answer is
never reported as a refusal for rights."""

from __future__ import annotations

import json
import re
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_platform import devicereq
from agent_platform import hub as hub_client
from agent_platform.account import Account
from agent_platform.errors import PlatformError

from .conftest import Tool
from .fakes import mailboxes as mailbox_fake
from .fakes.mailboxes import add
from .fakes.relay import opened as opened_request
from .fakes.relay import relay, respond
from .fakes.vault import state_of as vault_state
from .hubfake import HubFake, Json, Request, User
from .seeding import assign_device
from .test_mailboxes import WG, body, sealed, stored
from .test_vault import opened as opened_item

SECRET = "OAUTHCANARY-client-secret"
REFRESH = "REFRESHCANARY-token-0123"
GRANT = "GRANTCANARY-code"
STATE = "STATECANARY-state"
AUTHORIZE = "https://login.example.org/authorize"
TOKEN = "https://login.example.org/token"
PAGE = f"{AUTHORIZE}?response_type=code&client_id=client-1&state={STATE}&code_challenge=CHALLENGECANARY"
CALLBACK = f"http://127.0.0.1:50123/?code={GRANT}&state={STATE}"
MAILBOX, TELEGRAM = "mailbox.signin", "telegram.signin"
REQUESTS = ("POST", "/v1/device-requests")

API_ID = "424242"
API_HASH = "0123456789abcdef0123456789abcdef"
PHONE = "+99966000001"
CODE = "24680"
PASSWORD = "PASSWORDCANARY horse battery"
SESSION = "1" + "B" * 352
APP = f"{API_ID}\n{API_HASH}\n{PHONE}\n"
IDS = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z")
"""IDs and times of an answer, which may hold the digits of a code by chance."""


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch, hub: HubFake) -> list[float]:
    monkeypatch.setattr(devicereq, "POLL_S", 0.01)
    mailbox_fake.install(hub)
    slept: list[float] = []
    monkeypatch.setattr(hub_client, "time", SimpleNamespace(sleep=slept.append))
    return slept


def _text(capsys: Any, *answers: object) -> str:
    """Everything a caller of the tool reads: its answers and its standard error."""
    return json.dumps(answers) + str(capsys.readouterr().err)


def _client(*more: str) -> list[str]:
    return [
        "--client-id",
        "client-1",
        "--client-secret-stdin",
        "--authorize-url",
        AUTHORIZE,
        "--token-url",
        TOKEN,
        "--scope",
        "imap offline_access",
        *more,
    ]


NEW = ("--name", "work", "--email", "owner@example.org", "--imap-host", "imap.example.org", "--wg", WG)


def _device_signs_in(hub: HubFake, seen: list[Any], *, refresh: str = REFRESH) -> None:
    """The device of a whole `mailbox.signin`: the page for the root, the refresh token for the redirected address."""

    def page(root: Any) -> Json:
        seen.append(root)
        return {"step": "authorize", "url": PAGE}

    def done(follow: Any) -> Json:
        seen.append(follow)
        return {"step": "done", "refresh_token": refresh, "client": seen[0]["client"], "mailbox": seen[0]["mailbox"]}

    relay(hub).script[MAILBOX] = [[(page, False)], [(done, True)]]


def test_a_new_mailbox_signs_in_in_two_calls_and_no_value_is_in_a_text(
    tool: Tool, hub: HubFake, account: User, capsys: Any
) -> None:
    _org, _wg, device = assign_device(tool, hub, account)
    seen: list[Any] = []
    _device_signs_in(hub, seen)
    code, first = tool.run("mailbox", "signin", *_client(*NEW), "--show-page", "--wait", "5", stdin=SECRET + "\n")
    assert code == 0, first
    assert (first["step"], first["device_id"], first["address"]) == ("authorize", device, PAGE)
    assert first["secret_fields"] == ["address"]
    assert first["waiting_for"] == "the account's owner, who signs in at the page's address"
    assert f"agent-platform mailbox signin --request {first['request_id']} --callback-stdin" in first["next"]
    assert "provider's redirect" in first["next"]
    assert "url" not in first
    assert [name for name, value in first.items() if isinstance(value, str) and STATE in value] == ["address"]
    client = seen[0]["client"]
    assert client == {
        "authorize_url": AUTHORIZE,
        "token_url": TOKEN,
        "client_id": "client-1",
        "scope": "imap offline_access",
        "redirect_host": "127.0.0.1",
        "client_secret": SECRET,
    }
    new = seen[0]["mailbox"]["new"]
    assert (new["name"], new["email"], new["imap_host"], new["use"]) == (
        "work",
        "owner@example.org",
        "imap.example.org",
        {"wgs": [WG]},
    )
    assert mailbox_fake.state_of(hub).puts == []  # nothing is stored before the provider signed the account in
    # the page once more, without sending anything
    code, again = tool.run("mailbox", "signin", "--request", first["request_id"], "--show-page", "--wait", "0")
    assert (code, again["address"], len(relay(hub).requests)) == (0, PAGE, 1), again
    code, done = tool.run(
        "mailbox", "signin", "--request", first["request_id"], "--callback-stdin", "--wait", "5", stdin=CALLBACK + "\n"
    )
    assert code == 0, done
    assert (done["name"], done["wgs"], done["sign_in"], done["request_id"]) == (
        "work",
        [WG],
        "provider",
        first["request_id"],
    )
    assert seen[1] == {"callback": CALLBACK}
    record = stored(hub, account, done["mailbox_id"])
    assert record.pop("oauth") == {
        "token_url": TOKEN,
        "authorize_url": AUTHORIZE,
        "client_id": "client-1",
        "client_secret": SECRET,
        "scope": "imap offline_access",
        "refresh_token": REFRESH,
    }
    assert "imap_password" not in record
    text = _text(capsys, done)
    for value in (SECRET, REFRESH, GRANT, STATE, CALLBACK):
        assert value not in text
    assert SECRET not in json.dumps([first, again])
    follow = next(row for row in relay(hub).requests.values() if row["follows"])
    assert follow["follows"] == first["request_id"]


def test_the_page_goes_to_a_file_of_its_owner_and_a_session_like_call_names_no_address(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, capsys: Any
) -> None:
    assign_device(tool, hub, account)
    relay(hub).script[MAILBOX] = [[({"step": "authorize", "url": PAGE}, False)]]
    out = tmp_path / "page.json"
    code, first = tool.run("mailbox", "signin", *_client(*NEW), "--out", str(out), "--wait", "5", stdin=SECRET)
    assert code == 0, first
    assert first["page"] == {"path": str(out), "fields": ["address"]}
    assert json.loads(out.read_text()) == {"address": PAGE}
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    text = _text(capsys, first)
    assert PAGE not in text
    assert STATE not in text
    assert SECRET not in text
    # both forms at once are refused before anything is sent
    code, refused = tool.run(
        "mailbox", "signin", *_client(*NEW), "--out", str(out), "--show-page", "--wait", "5", stdin=SECRET
    )
    assert (code, refused["error"], refused["reason"], len(relay(hub).requests)) == (1, "invalid_argument", "page", 1)


def test_signing_in_again_replaces_the_password_of_the_named_mailbox(
    tool: Tool, hub: HubFake, account: User, capsys: Any
) -> None:
    assign_device(tool, hub, account)
    login = add(hub, account.id, sealed(hub, account, body(name="login")))
    record_id = add(hub, account.id, sealed(hub, account, body(name="old", use={"wgs": [WG]})))
    code, refused = tool.run("mailbox", "signin", "--id", login, *_client(), "--show-page", stdin=SECRET)
    assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", "primary_mailbox")
    assert relay(hub).requests == {}
    seen: list[Any] = []
    _device_signs_in(hub, seen)
    code, first = tool.run("mailbox", "signin", "--id", record_id, *_client(), "--show-page", stdin=SECRET)
    assert code == 0, first
    assert seen[0]["mailbox"] == {"id": record_id}
    code, done = tool.run("mailbox", "signin", "--request", first["request_id"], "--callback-stdin", stdin=CALLBACK)
    assert (code, done["sign_in"], done["request_id"]) == (0, "provider", first["request_id"]), done
    after = stored(hub, account, record_id)
    assert "imap_password" not in after
    assert (after["name"], after["use"], after["oauth"]["refresh_token"]) == ("old", {"wgs": [WG]}, REFRESH)
    assert REFRESH not in _text(capsys, done)


def test_an_address_the_device_has_not_answered_yet_is_followed_by_its_own_request(
    tool: Tool, hub: HubFake, account: User
) -> None:
    assign_device(tool, hub, account)
    seen: list[Any] = []

    def page(root: Any) -> Json:
        seen.append(root)
        return {"step": "authorize", "url": PAGE}

    relay(hub).script[MAILBOX] = [[(page, False)], []]
    first = tool.run("mailbox", "signin", *_client(*NEW), "--show-page", "--wait", "5", stdin=SECRET)[1]
    root = first["request_id"]
    code, sent = tool.run("mailbox", "signin", "--request", root, "--callback-stdin", "--wait", "0", stdin=CALLBACK)
    assert code == 0, sent
    follow = sent["follow_up_id"]
    assert (sent["request_id"], sent["step"]) == (root, "waiting")
    assert sent["waiting_for"] == "the device, which exchanges the sign-in at the provider"
    assert sent["next"] == f"agent-platform mailbox signin --request {follow} --wait 60"
    assert CALLBACK not in json.dumps(sent)
    assert opened_request(hub, follow) == {"callback": CALLBACK}
    done = {"step": "done", "refresh_token": REFRESH, "client": seen[0]["client"], "mailbox": seen[0]["mailbox"]}
    respond(hub, follow, done, final=True)
    code, stored_now = tool.run(*sent["next"].split()[1:-2], "--wait", "5")
    assert (code, stored_now["sign_in"], stored_now["name"]) == (0, "provider", "work"), stored_now
    assert stored(hub, account, stored_now["mailbox_id"])["oauth"]["refresh_token"] == REFRESH


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        ({"code": "code_invalid", "reason": "state"}, ("sign_in_failed", "state", None)),
        ({"code": "code_invalid", "reason": "callback"}, ("sign_in_failed", "callback", None)),
        ({"code": "code_invalid", "reason": "denied"}, ("sign_in_failed", "denied", None)),
        ({"code": "token_refused", "reason": "token_refused"}, ("sign_in_failed", "token_refused", None)),
        ({"code": "token_invalid", "reason": "no_refresh_token"}, ("sign_in_failed", "no_refresh_token", None)),
        ({"code": "upstream_unreachable", "reason": "unreachable"}, ("sign_in_failed", "unreachable", None)),
        ({"code": "upstream_error", "reason": "address"}, ("device_request_failed", "address", "upstream_error")),
        ({"code": "timeout", "reason": "timeout"}, ("device_request_failed", "timeout", "timeout")),
        ({"code": "forbidden"}, ("device_request_failed", None, "forbidden")),
    ],
)
def test_a_sign_in_the_device_ends_stores_nothing_and_names_its_reason(  # noqa: PLR0917 - fixtures
    tool: Tool,
    hub: HubFake,
    account: User,
    capsys: Any,
    failure: dict[str, str],
    expected: tuple[str, str | None, str | None],
) -> None:
    assign_device(tool, hub, account)
    failed = {"step": "failed", **failure}
    relay(hub).script[MAILBOX] = [[({"step": "authorize", "url": PAGE}, False)], [(failed, True)]]
    first = tool.run("mailbox", "signin", *_client(*NEW), "--show-page", "--wait", "5", stdin=SECRET)[1]
    code, refused = tool.run(
        "mailbox", "signin", "--request", first["request_id"], "--callback-stdin", "--wait", "5", stdin=CALLBACK
    )
    assert code == 1, refused
    assert (refused["error"], refused.get("reason"), refused.get("failure")) == expected
    assert mailbox_fake.state_of(hub).puts == []
    text = _text(capsys, refused)
    for value in (SECRET, GRANT, STATE, CALLBACK):
        assert value not in text


def test_a_device_that_refuses_the_root_and_an_answer_out_of_form(tool: Tool, hub: HubFake, account: User) -> None:
    assign_device(tool, hub, account)
    relay(hub).script[MAILBOX] = [[({"step": "failed", "code": "forbidden"}, True)]]
    code, refused = tool.run("mailbox", "signin", *_client(*NEW), "--show-page", "--wait", "5", stdin=SECRET)
    assert (code, refused["error"], refused["failure"]) == (1, "device_request_failed", "forbidden")
    assert SECRET not in json.dumps(refused)
    # a reason outside the kind's fixed words is no answer of the device: the step stays unread
    assert devicereq.response_body(MAILBOX, {"step": "failed", "code": "code_invalid", "reason": GRANT}) is None
    assert devicereq.response_body(MAILBOX, {"step": "failed", "code": "code_invalid", "reason": "code"}) is None
    assert devicereq.response_body(TELEGRAM, {"step": "failed", "code": "code_invalid", "reason": "code"}) is not None
    assert devicereq.response_body("mailbox.check", {"step": "failed", "code": "timeout", "reason": "timeout"}) is None
    assert devicereq.response_body(MAILBOX, {"step": "authorize", "url": "http://login.example.org/a"}) is None
    spaced: dict[str, Any] = {"step": "done", "refresh_token": "a b", "client": {}, "mailbox": {}}
    assert devicereq.response_body(MAILBOX, spaced) is None
    assert devicereq.response_body(TELEGRAM, {"step": "code", "code": CODE}) is None
    assert devicereq.response_body(TELEGRAM, {"step": "done", "fields": {"session": SESSION}, "item": {}}) is None


def test_a_note_or_client_out_of_form_in_the_devices_answer_stores_nothing(
    tool: Tool, hub: HubFake, account: User, capsys: Any
) -> None:
    assign_device(tool, hub, account)
    for client, note in (({"token_url": "http://x/t", "client_id": "c"}, {"new": {}}), (None, {"other": 1})):
        seen: list[Any] = []

        def page(root: Any, seen: list[Any] = seen) -> Json:
            seen.append(root)
            return {"step": "authorize", "url": PAGE}

        def done(_follow: Any, seen: list[Any] = seen, client: Any = client, note: Any = note) -> Json:
            sent = seen[0]["client"] if client is None else client
            return {"step": "done", "refresh_token": REFRESH, "client": sent, "mailbox": note}

        relay(hub).script[MAILBOX] = [[(page, False)], [(done, True)]]
        first = tool.run("mailbox", "signin", *_client(*NEW), "--show-page", "--wait", "5", stdin=SECRET)[1]
        code, refused = tool.run(
            "mailbox", "signin", "--request", first["request_id"], "--callback-stdin", "--wait", "5", stdin=CALLBACK
        )
        assert (code, refused["error"], refused["reason"]) == (1, "hub_refused", "response_invalid"), refused
        assert REFRESH not in _text(capsys, refused)
    assert mailbox_fake.state_of(hub).puts == []


@pytest.mark.parametrize(
    "callback", ["", "not an address", "https://127.0.0.1:50123/?code=a", "http://h/ a", "x" * 9000]
)
def test_an_address_out_of_form_is_refused_before_anything_is_sent(
    tool: Tool, hub: HubFake, account: User, callback: str
) -> None:
    assign_device(tool, hub, account)
    relay(hub).script[MAILBOX] = [[({"step": "authorize", "url": PAGE}, False)]]
    first = tool.run("mailbox", "signin", *_client(*NEW), "--show-page", "--wait", "5", stdin=SECRET)[1]
    code, refused = tool.run("mailbox", "signin", "--request", first["request_id"], "--callback-stdin", stdin=callback)
    assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", "callback")
    assert len(relay(hub).requests) == 1
    assert callback == "" or callback not in json.dumps(refused)


def test_an_address_without_a_request_and_a_request_of_another_kind(tool: Tool, hub: HubFake, account: User) -> None:
    assign_device(tool, hub, account)
    code, refused = tool.run("mailbox", "signin", *_client(*NEW), "--callback-stdin", stdin=CALLBACK)
    assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", "callback")
    assert relay(hub).requests == {}
    other = tool.run("vault", "telegram", "--name", "telegram", "--code-stdin", stdin=CODE)[1]
    assert (other["error"], other["reason"]) == ("invalid_argument", "telegram")
    assert relay(hub).requests == {}
    first = _telegram_starts(tool, hub)
    code, refused = tool.run("mailbox", "signin", "--request", first["request_id"], "--callback-stdin", stdin=CALLBACK)
    assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", "request_kind")


def refused_hub(times: int, answer: tuple[Any, ...]) -> Any:
    """A hook that answers `answer` to the first `times` requests of its route, then lets the route run."""
    left = [times]

    def hook(_body: Json | None, _request: Request) -> tuple[Any, ...] | None:
        if left[0] == 0:
            return None
        left[0] -= 1
        return answer

    return hook


OVERLOADED = [
    (429, {"error": "rate_limited"}, {"Retry-After": "1"}),
    (500, {"error": "internal"}),
    (502, {"error": "unavailable"}),
    (503, {"error": "unavailable"}),
]


@pytest.mark.parametrize("answer", OVERLOADED, ids=lambda answer: str(answer[0]))
def test_a_hub_that_cannot_answer_is_never_a_refusal_for_rights(
    tool: Tool, hub: HubFake, account: User, answer: tuple[Any, ...]
) -> None:
    """`429` and `5xx` of the hub, when the request is sent and when it is read: the failure names the hub's state,
    never `forbidden` and never the device's refusal, for both sign-ins."""
    assign_device(tool, hub, account)

    def names_the_hub(failed: dict[str, Any]) -> None:
        assert failed["error"] in ("hub_refused", "hub_unreachable"), failed
        assert failed.get("hub_error") in (answer[1]["error"], None)
        text = json.dumps(failed)
        assert "forbidden" not in text
        assert "full access" not in text
        assert "device_request_failed" not in text

    hub.hooks[REQUESTS] = refused_hub(1000, answer)
    code, failed = tool.run("mailbox", "signin", *_client(*NEW), "--show-page", "--wait", "0", stdin=SECRET)
    assert code == 1
    names_the_hub(failed)
    assert SECRET not in json.dumps(failed)
    code, failed = tool.run("vault", "telegram", "--name", "telegram", "--device", _device(hub), stdin=APP)
    assert code == 1
    names_the_hub(failed)
    assert API_HASH not in json.dumps(failed)
    assert PHONE not in json.dumps(failed)
    del hub.hooks[REQUESTS]
    relay(hub).script[MAILBOX] = [[({"step": "authorize", "url": PAGE}, False)]]
    first = tool.run("mailbox", "signin", *_client(*NEW), "--show-page", "--wait", "5", stdin=SECRET)[1]
    started = _telegram_starts(tool, hub)
    for request, command in ((first, ("mailbox", "signin")), (started, ("vault", "telegram"))):
        route = ("GET", f"/v1/device-requests/{request['request_id']}")
        hub.hooks[route] = refused_hub(1000, answer)
        code, failed = tool.run(*command, "--request", request["request_id"], "--wait", "0")
        assert code == 1
        names_the_hub(failed)


def test_a_hub_that_cannot_be_reached_is_named_as_that(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    assign_device(tool, hub, account)
    relay(hub).script[MAILBOX] = [[({"step": "authorize", "url": PAGE}, False)]]
    first = tool.run("mailbox", "signin", *_client(*NEW), "--show-page", "--wait", "5", stdin=SECRET)[1]
    started = _telegram_starts(tool, hub)
    call = Account.call

    def unreachable(self: Account, method: str, path: str, *args: Any, **more: Any) -> Any:
        if path.startswith("/v1/device-requests"):
            raise PlatformError("hub_unreachable")
        return call(self, method, path, *args, **more)

    monkeypatch.setattr(Account, "call", unreachable)
    for request, command, stdin in (
        (first, ("mailbox", "signin", "--callback-stdin"), CALLBACK),
        (started, ("vault", "telegram", "--code-stdin"), CODE),
    ):
        code, failed = tool.run(*command, "--request", request["request_id"], "--wait", "0", stdin=stdin)
        assert (code, failed["error"]) == (1, "hub_unreachable"), failed
        text = json.dumps(failed)
        assert "forbidden" not in text
        assert stdin not in IDS.sub("", text)


# --- vault telegram ---


def _device(hub: HubFake) -> str:
    """The device `assign_device` assigned."""
    ((candidate,),) = hub.candidates.values()
    return str(candidate["device_id"])


def _telegram_starts(tool: Tool, hub: HubFake, *argv: str, seen: list[Any] | None = None) -> dict[str, Any]:
    """Phase one of `vault telegram` through the device, which answers that it waits for the code."""

    def waits(root: Any) -> Json:
        if seen is not None:
            seen.append(root)
        return {"step": "code"}

    relay(hub).script.setdefault(TELEGRAM, []).insert(0, [(waits, False)])
    item = argv or ("--name", "telegram")
    code, first = tool.run("vault", "telegram", *item, "--device", _device(hub), "--wait", "5", stdin=APP)
    assert code == 0, first
    return first


def test_the_telegram_account_signs_in_in_three_calls_and_no_value_is_in_a_text(
    tool: Tool, hub: HubFake, account: User, capsys: Any
) -> None:
    _org, _wg, device = assign_device(tool, hub, account)
    seen: list[Any] = []

    def asks_password(follow: Any) -> Json:
        seen.append(follow)
        return {"step": "password"}

    def done(follow: Any) -> Json:
        seen.append(follow)
        fields = {"api_id": API_ID, "api_hash": API_HASH, "session": SESSION}
        return {"step": "done", "fields": fields, "item": seen[0]["item"]}

    relay(hub).script[TELEGRAM] = [[(asks_password, False)], [(done, True)]]
    first = _telegram_starts(tool, hub, "--name", "telegram", "--purpose", "my chats", "--tag", "private", seen=seen)
    root = first["request_id"]
    assert (first["step"], first["device_id"]) == ("code", device)
    assert "Telegram's condition" in first["waiting_for"]
    assert first["next"] == f"agent-platform vault telegram --request {root} --code-stdin (the code on stdin)"
    new = seen[0]["item"]["new"]
    assert seen[0] == {"api_id": API_ID, "api_hash": API_HASH, "phone": PHONE, "item": {"new": new}}
    assert (new["name"], new["purpose"], new["tags"], new["scope"]) == ("telegram", "my chats", ["private"], "cred")
    before = len(vault_state(hub).puts)
    code, second = tool.run("vault", "telegram", "--request", root, "--code-stdin", "--wait", "5", stdin=CODE + "\n")
    assert code == 0, second
    assert (second["step"], second["request_id"]) == ("password", root)
    assert second["follow_up_id"] != root
    assert "two-step password" in second["waiting_for"]
    assert second["next"] == f"agent-platform vault telegram --request {root} --password-stdin (the password on stdin)"
    assert seen[1] == {"code": CODE}
    assert len(vault_state(hub).puts) == before
    code, added = tool.run(
        "vault", "telegram", "--request", root, "--password-stdin", "--wait", "5", stdin=PASSWORD + "\n"
    )
    assert code == 0, added
    assert seen[2] == {"password": PASSWORD}
    kept = (added["kind"], added["name"], added["scope"], added["version"])
    assert kept == ("telegram_account", "telegram", "cred", 1)
    assert added["request_id"] == root
    item = opened_item(hub, account, added["item_id"])
    assert item["fields"] == {"api_id": API_ID, "api_hash": API_HASH, "session": SESSION}
    assert (item["name"], item["purpose"], item["tags"]) == ("telegram", "my chats", ["private"])
    text = IDS.sub("", _text(capsys, first, second, added))
    for value in (API_HASH, PHONE, CODE, PASSWORD, SESSION):
        assert value not in text
    # sign in again into the same item: its fields are replaced as a rotation does
    again: list[Any] = []

    def renewed(follow: Any) -> Json:
        fields = {"api_id": API_ID, "api_hash": API_HASH, "session": "1" + "C" * 352}
        return {"step": "done", "fields": fields, "item": again[0]["item"]}

    relay(hub).script[TELEGRAM] = [[(renewed, True)]]
    restart = _telegram_starts(tool, hub, "--id", added["item_id"], seen=again)
    assert again[0]["item"] == {"id": added["item_id"]}
    code, replaced = tool.run("vault", "telegram", "--request", restart["request_id"], "--code-stdin", stdin=CODE)
    assert (code, replaced["version"], replaced["request_id"]) == (0, 2, restart["request_id"]), replaced
    after = opened_item(hub, account, added["item_id"])
    assert (after["fields"]["session"], after["name"]) == ("1" + "C" * 352, "telegram")


def test_a_step_the_device_has_not_answered_yet_is_read_again_by_its_request(
    tool: Tool, hub: HubFake, account: User
) -> None:
    assign_device(tool, hub, account)
    seen: list[Any] = []
    relay(hub).script[TELEGRAM] = [[]]
    first = _telegram_starts(tool, hub, seen=seen)
    root = first["request_id"]
    code, read = tool.run("vault", "telegram", "--request", root, "--wait", "0")
    assert (code, read["step"], read["next"]) == (0, "code", first["next"]), read
    code, sent = tool.run("vault", "telegram", "--request", root, "--code-stdin", "--wait", "0", stdin=CODE)
    assert code == 0, sent
    follow = sent["follow_up_id"]
    assert (sent["step"], sent["request_id"]) == ("waiting", root)
    assert sent["next"] == f"agent-platform vault telegram --request {follow} --wait 60"
    fields = {"api_id": API_ID, "api_hash": API_HASH, "session": SESSION}
    respond(hub, follow, {"step": "done", "fields": fields, "item": seen[0]["item"]}, final=True)
    code, added = tool.run(*sent["next"].split()[1:-2], "--wait", "5")
    assert (code, added["kind"], added["request_id"]) == (0, "telegram_account", follow), added
    assert opened_item(hub, account, added["item_id"])["fields"]["session"] == SESSION


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        ({"code": "code_invalid", "reason": "code"}, ("telegram_refused", "code", None)),
        ({"code": "code_invalid", "reason": "password"}, ("telegram_refused", "password", None)),
        ({"code": "upstream_error", "reason": "flood"}, ("telegram_refused", "flood", None)),
        ({"code": "upstream_error", "reason": "refused"}, ("telegram_refused", "refused", None)),
        ({"code": "upstream_unreachable", "reason": "unreachable"}, ("telegram_unreachable", None, None)),
        ({"code": "timeout", "reason": "timeout"}, ("device_request_failed", "timeout", "timeout")),
        ({"code": "forbidden"}, ("device_request_failed", None, "forbidden")),
    ],
)
def test_a_telegram_sign_in_the_device_ends_stores_nothing(  # noqa: PLR0917 - fixtures
    tool: Tool,
    hub: HubFake,
    account: User,
    capsys: Any,
    failure: dict[str, str],
    expected: tuple[str, str | None, str | None],
) -> None:
    assign_device(tool, hub, account)
    relay(hub).script[TELEGRAM] = [[({"step": "failed", **failure}, True)]]
    first = _telegram_starts(tool, hub)
    before = len(vault_state(hub).puts)
    code, refused = tool.run("vault", "telegram", "--request", first["request_id"], "--code-stdin", stdin=CODE)
    assert code == 1, refused
    assert (refused["error"], refused.get("reason"), refused.get("failure")) == expected
    assert len(vault_state(hub).puts) == before
    assert CODE not in IDS.sub("", _text(capsys, refused))


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        ({"code": "flow_unavailable", "reason": "library_missing"}, ("device_request_failed", "library_missing")),
        ({"code": "upstream_error", "reason": "phone"}, ("telegram_refused", "phone")),
        ({"code": "upstream_error", "reason": "app"}, ("telegram_refused", "app")),
        ({"code": "upstream_error", "reason": "request"}, ("device_request_failed", "request")),
    ],
)
def test_a_device_that_cannot_ask_for_the_code_says_why(  # noqa: PLR0917 - fixtures
    tool: Tool, hub: HubFake, account: User, capsys: Any, failure: dict[str, str], expected: tuple[str, str]
) -> None:
    assign_device(tool, hub, account)
    relay(hub).script[TELEGRAM] = [[({"step": "failed", **failure}, True)]]
    code, refused = tool.run("vault", "telegram", "--name", "telegram", "--device", _device(hub), stdin=APP)
    assert (code, refused["error"], refused["reason"]) == (1, *expected), refused
    if failure["reason"] == "library_missing":
        assert refused["failure"] == "flow_unavailable"
        assert "client library" in refused["next"]
    text = _text(capsys, refused)
    assert API_HASH not in text
    assert PHONE not in text


def test_values_out_of_form_are_refused_before_anything_is_sent(tool: Tool, hub: HubFake, account: User) -> None:
    assign_device(tool, hub, account)
    device = _device(hub)
    cases: list[tuple[tuple[str, ...], str, str]] = [
        (("--name", "t"), f"{API_ID}\n{API_HASH}\n", "stdin"),
        (("--name", "t"), APP + "one more\n", "stdin"),
        (("--name", "t"), f"x\n{API_HASH}\n{PHONE}\n", "api_id"),
        (("--name", "t"), f"{API_ID}\nshort\n{PHONE}\n", "api_hash"),
        (("--name", "t"), f"{API_ID}\n{API_HASH}\n0041\n", "phone"),
        (("--name", " "), APP, "item"),
        ((), APP, "telegram"),
        (("--name", "t", "--id", "0190f000-0000-7000-8000-0000000000e1"), APP, "telegram"),
    ]
    for argv, stdin, reason in cases:
        code, refused = tool.run("vault", "telegram", *argv, "--device", device, stdin=stdin)
        assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", reason), (argv, refused)
        assert API_HASH not in json.dumps(refused)
    assert relay(hub).requests == {}
    first = _telegram_starts(tool, hub)
    root = first["request_id"]
    later: list[tuple[tuple[str, ...], str, str]] = [
        (("--code-stdin",), "12", "code"),
        (("--code-stdin",), "12a45", "code"),
        (("--password-stdin",), "", "password"),
        (("--password-stdin",), "p" * 257, "password"),
        (("--code-stdin", "--password-stdin"), CODE, "telegram"),
    ]
    for argv, stdin, reason in later:
        code, refused = tool.run("vault", "telegram", "--request", root, *argv, stdin=stdin)
        assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", reason), (argv, refused)
    assert len(relay(hub).requests) == 1


def test_fields_or_a_note_out_of_form_in_the_devices_answer_store_nothing(
    tool: Tool, hub: HubFake, account: User, capsys: Any
) -> None:
    assign_device(tool, hub, account)
    fields = {"api_id": API_ID, "api_hash": API_HASH, "session": SESSION}
    answers: list[tuple[dict[str, Any], str]] = [
        ({"step": "done", "fields": fields, "item": {"other": 1}}, "hub_refused"),
        ({"step": "done", "fields": fields, "item": {"new": {"name": "t"}}}, "hub_refused"),
        ({"step": "done", "fields": {**fields, "session": "no session"}, "item": None}, "invalid_argument"),
    ]
    for answer, error in answers:
        seen: list[Any] = []

        def done(_follow: Any, answer: dict[str, Any] = answer, seen: list[Any] = seen) -> Json:
            return {**answer, "item": answer["item"] or seen[0]["item"]}

        relay(hub).script[TELEGRAM] = [[(done, True)]]
        first = _telegram_starts(tool, hub, seen=seen)
        before = len(vault_state(hub).puts)
        code, refused = tool.run("vault", "telegram", "--request", first["request_id"], "--code-stdin", stdin=CODE)
        assert (code, refused["error"]) == (1, error), refused
        assert len(vault_state(hub).puts) == before
        assert SESSION not in _text(capsys, refused)
