"""`subscriptions mailbox --from-kas` and `credentials set-kas` against the hub double and a mocked KAS API
(`agent_platform.kas_mailbox`, `agent_platform.kas`): the KAS login stored sealed, the match of each subscription's
address with the mail accounts, `--dry-run`, the new password set at the provider, stored as the own mailbox and
checked by a device, every failure per subscription, the flood delay, and that no secret ever reaches the output or a
log. No test reaches the provider."""

from __future__ import annotations

import json
import logging
import secrets
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from agent_platform import credentials, creds, devicereq, kas, kas_mailbox
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import uuid7
from tests.platform.kind_cases import body_of, each_kind, own_mailboxes

from .conftest import Tool
from .fakes import mailboxes as mailbox_routes
from .fakes.kas import LOGIN, PASSWORD, TOKEN, KasFake
from .fakes.kas import account as mail_account
from .fakes.mailboxes import add as add_box
from .fakes.relay import opened, relay
from .fakes.subscriptions import KIND, add, state_of
from .hubfake import HubFake, User
from .seeding import assign_device
from .test_mailboxes import body as box_body
from .test_mailboxes import sealed as sealed_box
from .test_subscriptions import body, reading, sealed, stored

ORG = "01930001-0000-7000-8000-0000000000aa"
TAKE = ("subscriptions", "mailbox", "--from-kas")
DONE = {"step": "done", "valid": True}
REFUSED = {"step": "done", "valid": False}


@pytest.fixture(autouse=True)
def mailboxes(hub: HubFake) -> None:
    """The mailbox records of the hub double (`mailbox list`), which the takeover reads for mail accounts in use."""
    mailbox_routes.install(hub)


@pytest.fixture
def kas_api(monkeypatch: pytest.MonkeyPatch) -> KasFake:
    """The provider behind a mock transport, with a clock that the flood delay moves forward."""
    fake = KasFake()
    clock = {"now": 1000.0}

    def pause(seconds: float) -> None:
        fake.pauses.append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr(kas, "client", lambda: httpx.Client(transport=httpx.MockTransport(fake.handle)))
    monkeypatch.setattr(kas, "sleep", pause)
    monkeypatch.setattr(kas, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(devicereq, "POLL_S", 0.01)
    return fake


def store_kas(tool: Tool, login: str = LOGIN, password: str = PASSWORD) -> dict[str, Any]:
    code, answer = tool.run("credentials", "set-kas", "--login", login, stdin=password + "\n")
    assert code == 0, answer
    return answer


def subscription(hub: HubFake, user: User, email: str | None, week: float | None = None, **extra: Any) -> str:
    """A further subscription; `week` (its reading) fixes its place in the list, which sorts by the remaining quota."""
    content = body(token=None, email=email, name=extra.pop("name", "S"), **extra)
    return add(hub, user.id, sealed(hub, user, content), None if week is None else reading(week))


def device_for(tool: Tool, hub: HubFake, user: User) -> str:
    state_of(hub).announce = True
    _org, _wg, device = assign_device(tool, hub, user)
    state_of(hub).parallel.add(device)
    return device


def secrets_of(fake: KasFake) -> list[str]:
    return [PASSWORD, TOKEN, "KASCANARY", *fake.passwords.values()]


def assert_no_secret(fake: KasFake, *texts: str) -> None:
    for text in texts:
        for secret in secrets_of(fake):
            assert secret not in text, secret


BOX_HOST = f"{LOGIN}.kasserver.com"


# --- the KAS login as a credential ---


def test_the_kas_login_is_stored_sealed_and_listed_without_its_password(
    tool: Tool, hub: HubFake, account: User
) -> None:
    answer = store_kas(tool)
    assert answer == {"ok": True, "stored": True, "version": 1, "kind": "kas", "login": LOGIN}
    listed = tool.run("credentials", "list")[1]
    (row,) = [row for row in listed["credentials"] if row["kind"] == "kas"]
    assert (row["status"], row["login"]) == ("verified", LOGIN)
    assert PASSWORD not in json.dumps(listed)
    assert PASSWORD not in json.dumps(hub.credentials[(account.id, "kas")])  # sealed: the hub never sees it
    again = store_kas(tool, password="KASCANARY-second")
    assert again["version"] == 2
    assert tool.run("credentials", "delete", "--kind", "kas")[1] == {"ok": True, "kind": "kas", "deleted": True}


@pytest.mark.parametrize(
    ("login", "password"),
    [("W0000000", PASSWORD), ("w0 0", PASSWORD), ("w" * 33, PASSWORD), (LOGIN, ""), (LOGIN, "x" * 1025)],
)
def test_a_malformed_kas_login_is_refused_and_never_echoed(
    tool: Tool, account: User, login: str, password: str
) -> None:
    code, answer = tool.run("credentials", "set-kas", "--login", login, stdin=password)
    assert (code, answer["error"], answer["reason"]) == (1, "invalid_argument", "kas")
    if password:
        assert password not in json.dumps(answer)


def test_the_stored_kas_login_is_read_and_written_with_the_record_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    """`credentials.read_record` and `put_record`, which `set-kas` and `--from-kas` use: a refusal other than
    `not_found` is passed on, an answer without a record is `response_invalid`, a `version_conflict` is asked again
    once."""

    def refused(_method: str, _path: str, _body: object = None) -> dict[str, Any]:
        raise PlatformError("hub_refused", hub_error="forbidden")

    with pytest.raises(PlatformError) as passed_on:
        credentials.read_record(cast(Any, SimpleNamespace(call=refused)), "kas")
    assert passed_on.value.fields["hub_error"] == "forbidden"
    with pytest.raises(PlatformError) as invalid:
        credentials.read_record(cast(Any, SimpleNamespace(call=lambda *_args: {"record": "x"})), "kas")
    assert invalid.value.fields["reason"] == "response_invalid"
    calls: list[str] = []

    def put_once(_account: Any, kind: str, *_rest: Any, **_named: Any) -> dict[str, Any]:
        calls.append(kind)
        if len(calls) == 1:
            raise PlatformError("hub_refused", hub_error="version_conflict")
        return {"stored": True, "version": 2}

    monkeypatch.setattr(credentials, "_put", put_once)
    assert credentials.put_record(cast(Any, None), "kas", {}) == {"stored": True, "version": 2}
    assert calls == ["kas", "kas"]


@pytest.mark.parametrize(
    ("value", "valid"),
    [
        ({"login": LOGIN, "password": PASSWORD}, True),
        ({"login": LOGIN, "password": "with space and ü"}, True),
        ({"login": LOGIN}, False),
        ({"login": LOGIN, "password": PASSWORD, "token": "x"}, False),
        ({"login": "w-1", "password": PASSWORD}, False),
        ({"login": LOGIN, "password": 7}, False),
    ],
)
def test_kas_bodies_follow_the_contract(value: dict[str, Any], valid: bool) -> None:
    assert credentials.valid_body("kas", value) is valid
    if valid:
        assert creds.summary("kas", value) == {"login": LOGIN}


# --- the dry run ---


def test_the_dry_run_lists_every_match_and_changes_nothing(
    tool: Tool, hub: HubFake, account: User, kas_api: KasFake
) -> None:
    store_kas(tool)
    kas_api.accounts = [
        mail_account("m0000001", "ada@example.org", "alias@example.org"),
        mail_account("m0000002", "Ben@Example.org"),
        mail_account("m0000003", "twice@example.org"),
        mail_account("m0000004", "twice@example.org"),
        mail_account("m0000005", "nobody@example.org"),
    ]
    ada = subscription(hub, account, "ada@example.org", name="Ada")
    ben = subscription(hub, account, "ben@EXAMPLE.org", name="Ben")
    lost = subscription(hub, account, "lost@example.org", name="Lost")
    twice = subscription(hub, account, "twice@example.org", name="Twice")
    boxed = subscription(
        hub,
        account,
        "boxed@example.org",
        name="Boxed",
        mailbox={
            "imap_host": "imap.example.org",
            "imap_port": 993,
            "imap_user": "boxed",
            "imap_password": "KASCANARY-kept",
            "email": "boxed@example.org",
        },
    )
    none = subscription(hub, account, None, name="None")
    hub.credentials[(account.id, KIND)] = {"record": sealed(hub, account, body()), "version": 1}
    puts = len(state_of(hub).puts)
    code, answer = tool.run(*TAKE, "--all-missing", "--dry-run")
    assert code == 0, answer
    rows = {row["subscription_id"]: row for row in answer["subscriptions"]}
    assert (answer["dry_run"], answer["kas_login"]) == (True, LOGIN)
    assert rows[ada] == {
        "subscription_id": ada,
        "provider": "claude",
        "name": "Ada",
        "email": "ada@example.org",
        "result": "planned",
        "mail_login": "m0000001",
        "imap_host": BOX_HOST,
    }
    assert (rows[ben]["result"], rows[ben]["mail_login"]) == ("planned", "m0000002")
    assert (rows[lost]["result"], rows[lost]["reason"]) == ("unchanged", "no_match")
    assert (rows[twice]["result"], rows[twice]["reason"]) == ("unchanged", "ambiguous")
    assert (rows[boxed]["result"], rows[boxed]["reason"]) == ("unchanged", "mailbox_present")
    assert (rows[none]["result"], rows[none]["reason"]) == ("unchanged", "no_email")
    assert len(rows) == 6  # the primary subscription is not a candidate of --all-missing
    assert "unverifiable" not in answer
    assert kas_api.actions() == ["KasAuth", "get_mailaccounts"]
    assert kas_api.passwords == {}
    assert len(state_of(hub).puts) == puts
    assert relay(hub).requests == {}
    assert_no_secret(kas_api, json.dumps(answer))


# --- taking the mailboxes over ---


def test_each_match_gets_a_new_password_its_own_mailbox_and_a_check(
    tool: Tool,
    hub: HubFake,
    account: User,
    kas_api: KasFake,
    *,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    device = device_for(tool, hub, account)
    store_kas(tool)
    kas_api.accounts = [
        mail_account("m0000001", "ada@example.org", autologin="N"),
        mail_account("m0000002", "ben@example.org", autologin="Y"),
        mail_account("m0000003", "cy@example.org", autologin=None),
        mail_account("m0000009", "other@example.org"),
    ]
    ada = subscription(hub, account, "Ada@Example.org", 1.0, name="Ada", use={"pool": False, "orgs": [ORG]})
    ben = subscription(hub, account, "ben@example.org", 2.0, name="Ben")
    lost = subscription(hub, account, "lost@example.org", 3.0, name="Lost")
    # the list names no webmail_autologin: a password set without it would switch it to Y, so nothing is sent
    cy = subscription(hub, account, "cy@example.org", 4.0, name="Cy")
    relay(hub).script["mailbox.check"] = [[(DONE, True)], [(REFUSED, True)]]
    code, answer = tool.run(*TAKE, "--all-missing", "--wait", "5")
    assert code == 1
    assert (answer["error"], answer["failed"]) == ("kas_incomplete", 1)
    rows = {row["subscription_id"]: row for row in answer["subscriptions"]}
    assert rows[ada]["result"] == "set_checked"
    assert (rows[ben]["result"], rows[ben]["reason"], rows[ben]["valid"]) == ("failed", "check_failed", False)
    assert (rows[lost]["result"], rows[lost]["reason"]) == ("unchanged", "no_match")
    assert (rows[cy]["result"], rows[cy]["reason"]) == ("unchanged", "autologin_unknown")
    assert "mailbox" not in stored(hub, account, cy)
    # only the matched mail accounts got a new password; the others were never sent
    assert set(kas_api.passwords) == {"m0000001", "m0000002"}
    assert "m0000003" not in json.dumps([params for _method, params in kas_api.calls])
    assert all(len(value) == kas_mailbox.PASSWORD_LENGTH for value in kas_api.passwords.values())
    assert kas_api.passwords["m0000001"] != kas_api.passwords["m0000002"]
    assert "m0000009" not in json.dumps([params for _method, params in kas_api.calls])
    for record_id, login, email in ((ada, "m0000001", "Ada@Example.org"), (ben, "m0000002", "ben@example.org")):
        assert stored(hub, account, record_id)["mailbox"] == {
            "imap_host": BOX_HOST,
            "imap_port": 993,
            "imap_user": login,
            "imap_password": kas_api.passwords[login],
            "email": email,
        }
    assert stored(hub, account, ada)["use"] == {"pool": False, "orgs": [ORG]}  # the rest of the record stays
    assert "mailbox" not in stored(hub, account, lost)
    checks = [item for item in relay(hub).requests.values() if item["kind"] == "mailbox.check"]
    assert [opened(hub, item["request_id"]) for item in checks] == [{"subscription_id": ada}, {"subscription_id": ben}]
    assert {item["device_id"] for item in checks} == {device}
    # one call at a time, each after the flood delay of the one before
    assert kas_api.actions() == ["KasAuth", "get_mailaccounts", "update_mailaccount", "update_mailaccount"]
    assert kas_api.pauses == [0.5, 0.5]
    # no secret in the output, on stderr, in a log or in what the hub stores
    captured = capsys.readouterr()
    assert_no_secret(kas_api, json.dumps(answer), captured.out, captured.err, caplog.text)
    assert_no_secret(kas_api, json.dumps(state_of(hub).records), json.dumps(hub.credentials[(account.id, "kas")]))
    listed = tool.run("subscriptions", "list")[1]
    assert {item["id"]: item["mailbox"] for item in listed["subscriptions"]}[ada] == "Ada@Example.org"


def test_one_subscription_by_id_and_a_clean_run(tool: Tool, hub: HubFake, account: User, kas_api: KasFake) -> None:
    device_for(tool, hub, account)
    store_kas(tool)
    kas_api.accounts = [mail_account("m0000001", "ada@example.org"), mail_account("m0000002", "ben@example.org")]
    ada = subscription(hub, account, "ada@example.org", name="Ada")
    subscription(hub, account, "ben@example.org", name="Ben")
    relay(hub).script["mailbox.check"] = [[(DONE, True)]]
    code, answer = tool.run(*TAKE, "--id", ada, "--wait", "5")
    assert code == 0, answer
    assert answer["dry_run"] is False
    assert [(row["subscription_id"], row["result"]) for row in answer["subscriptions"]] == [(ada, "set_checked")]
    assert set(kas_api.passwords) == {"m0000001"}
    # the mailbox is there now: a second run changes nothing and needs no device
    code, again = tool.run(*TAKE, "--id", ada)
    assert code == 0, again
    assert again["subscriptions"][0]["reason"] == "mailbox_present"
    assert set(kas_api.passwords) == {"m0000001"}
    assert tool.run(*TAKE, "--id", str(uuid7()))[1]["error"] == "not_found"
    # the primary subscription is never a candidate, also when named
    primary = sealed(hub, account, body())
    hub.credentials[(account.id, KIND)] = {"record": primary, "version": 1}
    code, named = tool.run(*TAKE, "--id", primary["header"]["id"])
    assert (code, named["subscriptions"][0]["reason"]) == (1, "primary")
    assert (named["error"], named["refused"][0]["reason"]) == ("not_done", "primary")


def test_a_mail_account_in_use_or_matched_twice_is_never_changed(
    tool: Tool, hub: HubFake, account: User, kas_api: KasFake
) -> None:
    device_for(tool, hub, account)
    store_kas(tool)
    kas_api.accounts = [
        mail_account("m0000001", "ada@example.org", "alias@example.org"),
        mail_account("m0000002", "ben@example.org", "bot@example.org"),
    ]
    ada = subscription(hub, account, "ada@example.org", 1.0, name="Ada")
    alias = subscription(hub, account, "alias@example.org", 2.0, name="Alias")
    ben = subscription(hub, account, "ben@example.org", 3.0, name="Ben")
    box = ("--email", "Bot@Example.org", "--imap-host", "imap.example.org", "--imap-user", "bot")
    code, added = tool.run("mailbox", "add", "--name", "signup", *box, stdin="KASCANARY-box\n")
    assert code == 0, added
    code, answer = tool.run(*TAKE, "--all-missing")
    assert code == 0, answer
    rows = {row["subscription_id"]: row for row in answer["subscriptions"]}
    assert [(rows[item]["result"], rows[item]["reason"]) for item in (ada, alias, ben)] == [
        ("unchanged", "shared"),
        ("unchanged", "shared"),
        ("unchanged", "in_use"),  # the mail account of the stored mailbox record
    ]
    assert (rows[ada]["mail_login"], rows[alias]["mail_login"]) == ("m0000001", "m0000001")
    assert kas_api.passwords == {}
    # one of the two, named on its own, takes the mail account over; the other one then finds it in use
    relay(hub).script["mailbox.check"] = [[(DONE, True)]]
    code, one = tool.run(*TAKE, "--id", ada, "--wait", "5")
    assert (code, one["subscriptions"][0]["result"]) == (0, "set_checked"), one
    code, again = tool.run(*TAKE, "--all-missing", "--dry-run")
    assert code == 0, again
    rows = {row["subscription_id"]: row for row in again["subscriptions"]}
    assert (rows[ada]["reason"], rows[alias]["reason"], rows[ben]["reason"]) == ("mailbox_present", "in_use", "in_use")
    assert set(kas_api.passwords) == {"m0000001"}


def test_a_record_that_does_not_open_leaves_every_mail_account_unchanged(
    tool: Tool, hub: HubFake, account: User, kas_api: KasFake
) -> None:
    device_for(tool, hub, account)
    store_kas(tool)
    kas_api.accounts = [mail_account("m0000001", "ada@example.org")]
    ada = subscription(hub, account, "ada@example.org", 1.0, name="Ada")
    broken = add(hub, account.id, sealed(hub, account, body(), key=b"w" * 32), reading(2.0))
    # a subscription that does not open: its mailbox is unknown, so no mail account is known to be free
    code, answer = tool.run(*TAKE, "--all-missing", "--dry-run")
    assert code == 0, answer
    rows = {row["subscription_id"]: row for row in answer["subscriptions"]}
    assert (rows[ada]["result"], rows[ada]["reason"], rows[ada]["mail_login"]) == (
        "unchanged",
        "records_unverifiable",
        "m0000001",
    )
    assert (rows[broken]["result"], rows[broken]["reason"]) == ("unchanged", "unverifiable")
    assert answer["unverifiable"] == [broken]
    # the subscription among them names its provider (SUB-PROVIDER), also where the answer has no row of it
    assert answer["unverifiable_subscriptions"] == [{"id": broken, "provider": "claude"}]
    code, answer = tool.run(*TAKE, "--id", ada, "--dry-run")
    assert (code, [row["subscription_id"] for row in answer["subscriptions"]]) == (0, [ada])
    assert answer["unverifiable_subscriptions"] == [{"id": broken, "provider": "claude"}]
    # the same for a mailbox record that does not open, also without --dry-run and for one named subscription
    del state_of(hub).records[broken]
    box = add_box(hub, account.id, sealed_box(hub, account, box_body(), key=b"w" * 32))
    code, answer = tool.run(*TAKE, "--id", ada)
    assert (code, answer["error"], answer["refused"][0]["step"]) == (1, "not_done", "mailbox"), answer
    assert (answer["dry_run"], answer["subscriptions"][0]["reason"], answer["unverifiable"]) == (
        False,
        "records_unverifiable",
        [box],
    )
    assert "unverifiable_subscriptions" not in answer  # a mailbox record is no subscription
    assert kas_api.passwords == {}
    assert relay(hub).requests == {}


def test_a_failure_of_one_subscription_never_stops_the_others(
    tool: Tool, hub: HubFake, account: User, kas_api: KasFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    device_for(tool, hub, account)
    store_kas(tool)
    kas_api.accounts = [mail_account(f"m000000{n}", f"s{n}@example.org") for n in range(1, 6)]
    ids = [subscription(hub, account, f"s{n}@example.org", float(n), name=f"S{n}") for n in range(1, 6)]
    # 1: the provider refuses the password; 2: a check that fails on the device; 3: no answer within --wait;
    # 4: the device request cannot be sent; 5: done
    kas_api.faults["update_mailaccount"] = ["password_syntax_incorrect"]
    original = devicereq.submit
    sent: list[str] = []

    def submit(account_: Any, target: Any, kind: str, given: dict[str, Any], *rest: Any, **options: Any) -> Any:
        sent.append(given["subscription_id"])
        if given["subscription_id"] == ids[3]:
            raise PlatformError("hub_refused", hub_error="forbidden")
        return original(account_, target, kind, given, *rest, **options)

    monkeypatch.setattr(kas_mailbox, "submit", submit)
    relay(hub).script["mailbox.check"] = [[({"step": "failed", "code": "timeout"}, True)], [], [(DONE, True)]]
    code, answer = tool.run(*TAKE, "--all-missing", "--wait", "0")
    assert code == 1
    rows = {row["subscription_id"]: row for row in answer["subscriptions"]}
    assert (rows[ids[0]]["result"], rows[ids[0]]["reason"]) == ("failed", "kas_password_syntax_incorrect")
    assert rows[ids[0]]["password_replaced"] is False
    assert "mailbox" not in stored(hub, account, ids[0])
    assert (rows[ids[1]]["reason"], rows[ids[1]]["failure"]) == ("check_failed", "timeout")
    assert rows[ids[2]]["reason"] == "check_unfinished"
    assert rows[ids[2]]["request_id"] in relay(hub).requests
    assert (rows[ids[3]]["reason"], rows[ids[3]]["error"]) == ("check_failed", "hub_refused")
    assert rows[ids[4]]["result"] == "set_checked"
    assert answer["failed"] == 4
    assert set(kas_api.passwords) == {f"m000000{n}" for n in range(2, 6)}
    assert sent == ids[1:]
    assert_no_secret(kas_api, json.dumps(answer))


def test_an_answer_that_does_not_arrive_or_read_leaves_the_password_unknown(
    tool: Tool, hub: HubFake, account: User, kas_api: KasFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    device_for(tool, hub, account)
    store_kas(tool)
    kas_api.accounts = [mail_account("m0000001", "ada@example.org")]
    ada = subscription(hub, account, "ada@example.org", name="Ada")
    # a fault is an answer: the provider changed nothing, whatever the fault says
    kas_api.faults["update_mailaccount"] = ["in_progress"]
    (row,) = tool.run(*TAKE, "--id", ada)[1]["subscriptions"]
    assert (row["reason"], row["password_replaced"]) == ("kas_in_progress", False)
    # a fault the client does not know (free text, e.g. an error of the provider's server) may follow the change
    kas_api.faults["update_mailaccount"] = ["Uncaught Error: Call to a member function on null"]
    (row,) = tool.run(*TAKE, "--id", ada)[1]["subscriptions"]
    assert (row["reason"], row["password_replaced"]) == ("kas_fault", "unknown")
    kas_api.raw["update_mailaccount"] = [(200, b"<not-soap/>")]
    code, answer = tool.run(*TAKE, "--id", ada)
    assert code == 1
    (row,) = answer["subscriptions"]
    assert (row["reason"], row["password_replaced"]) == ("kas_response_invalid", "unknown")
    assert "mailbox" not in stored(hub, account, ada)
    handle = kas_api.handle

    def lost(request: httpx.Request) -> httpx.Response:
        if b"update_mailaccount" in request.content:
            raise httpx.ReadTimeout("no answer", request=request)
        return handle(request)

    monkeypatch.setattr(kas, "client", lambda: httpx.Client(transport=httpx.MockTransport(lost)))
    row = tool.run(*TAKE, "--id", ada)[1]["subscriptions"][0]
    assert (row["reason"], row["password_replaced"]) == ("kas_unreachable", "unknown")


def test_a_password_that_cannot_be_stored_is_reported_as_replaced(
    tool: Tool, hub: HubFake, account: User, kas_api: KasFake
) -> None:
    device_for(tool, hub, account)
    store_kas(tool)
    kas_api.accounts = [mail_account("m0000001", "ada@example.org")]
    ada = subscription(hub, account, "ada@example.org", name="Ada")
    state_of(hub).refuse_put = True
    code, answer = tool.run(*TAKE, "--id", ada)
    assert code == 1
    (row,) = answer["subscriptions"]
    assert (row["result"], row["reason"], row["error"], row["password_replaced"]) == (
        "failed",
        "store_failed",
        "hub_refused",
        True,
    )
    assert "m0000001" in kas_api.passwords
    assert [item for item in relay(hub).requests.values() if item["kind"] == "mailbox.check"] == []
    assert_no_secret(kas_api, json.dumps(answer))


def test_without_a_device_nothing_changes_at_the_provider(
    tool: Tool, hub: HubFake, account: User, kas_api: KasFake
) -> None:
    store_kas(tool)
    kas_api.accounts = [mail_account("m0000001", "ada@example.org")]
    subscription(hub, account, "ada@example.org", name="Ada")
    code, answer = tool.run(*TAKE, "--all-missing")
    assert (code, answer["error"]) == (1, "no_device")
    assert kas_api.passwords == {}
    # nothing matched: no device is needed and nothing is sent
    kas_api.accounts = []
    code, answer = tool.run(*TAKE, "--all-missing")
    assert code == 0, answer
    assert answer["subscriptions"][0]["reason"] == "no_match"


@each_kind()
def test_a_login_with_any_stored_mailbox_stops_no_other_takeover(
    tool: Tool, hub: HubFake, account: User, kas_api: KasFake, subscription_kind: str
) -> None:
    """Such a record opens, so its mailbox is known to be in use and the match beside it is planned. One that opens but
    that this version cannot write keeps its mail account's password: the new one could not be stored."""

    def held(email: str, **more: Any) -> str:
        content = {**body_of(subscription_kind), "token": "opaque-token", "email": email, **more}
        return add(hub, account.id, sealed(hub, account, content, kind=subscription_kind))

    device_for(tool, hub, account)
    store_kas(tool)
    ada, free = held("ada@example.org"), held("free@example.org")
    later = held("later@example.org", use={"pool": False, "orgs": [], "added_later": 1})
    boxed = [held(f"boxed{at}@example.org", mailbox=box) for at, box in enumerate(own_mailboxes().values())]
    kas_api.accounts = [
        mail_account("m0000001", "ada@example.org"),
        mail_account("m0000002", "free@example.org", own_mailboxes()["provider-sign-in"]["email"]),
        mail_account("m0000003", "later@example.org"),
    ]
    code, answer = tool.run(*TAKE, "--all-missing", "--dry-run")
    assert code == 0, answer
    rows = {row["subscription_id"]: (row["result"], row.get("reason")) for row in answer["subscriptions"]}
    assert "unverifiable" not in answer
    assert rows == {
        ada: ("planned", None),
        free: ("unchanged", "in_use"),
        later: ("unchanged", "shown_only"),
        **dict.fromkeys(boxed, ("unchanged", "mailbox_present")),
    }
    relay(hub).script["mailbox.check"] = [[(DONE, True)]]
    code, answer = tool.run(*TAKE, "--all-missing", "--wait", "5")
    assert code == 0, answer
    assert set(kas_api.passwords) == {"m0000001"}


# --- the KAS login itself ---


def test_a_refused_or_unreachable_kas_login_changes_nothing(
    tool: Tool, hub: HubFake, account: User, kas_api: KasFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    subscription(hub, account, "ada@example.org", name="Ada")
    assert tool.run(*TAKE, "--all-missing")[1]["reason"] == "kas_missing"
    store_kas(tool, password="KASCANARY-wrong")
    code, answer = tool.run(*TAKE, "--all-missing")
    assert (code, answer["error"], answer["reason"]) == (1, "kas_refused", "kas_password_incorrect")
    assert "KASCANARY" not in json.dumps(answer)

    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    monkeypatch.setattr(kas, "client", lambda: httpx.Client(transport=httpx.MockTransport(unreachable)))
    assert tool.run(*TAKE, "--all-missing")[1]["reason"] == "unreachable"


@pytest.mark.parametrize(
    "argv",
    [
        (),
        ("--all-missing", "--id", "01930001-0000-7000-8000-0000000000aa"),
        ("--all-missing", "--check"),
        ("--all-missing", "--clear"),
        ("--all-missing", "--mailbox-host", "imap.example.org"),
        ("--all-missing", "--mailbox-port", "993"),
        ("--all-missing", "--mailbox-password-stdin"),
    ],
)
def test_from_kas_takes_exactly_one_target(tool: Tool, account: User, argv: tuple[str, ...]) -> None:
    code, answer = tool.run(*TAKE, *argv)
    assert (code, answer["error"], answer["reason"]) == (1, "invalid_argument", "kas_target")


@pytest.mark.parametrize(
    ("argv", "reason"),
    [
        (("--all-missing",), "kas_target"),
        (("--dry-run", "--id", "01930001-0000-7000-8000-0000000000aa"), "kas_target"),
        (("--check",), "mailbox"),
    ],
)
def test_the_kas_options_need_from_kas(tool: Tool, account: User, argv: tuple[str, ...], reason: str) -> None:
    code, answer = tool.run("subscriptions", "mailbox", *argv)
    assert (code, answer["error"], answer["reason"]) == (1, "invalid_argument", reason)


def test_only_the_users_own_identity_takes_mailboxes_over() -> None:
    agent = SimpleNamespace(identity=None)
    args = SimpleNamespace(id=None, all_missing=True, dry_run=True, wait=0)
    with pytest.raises(PlatformError) as refused:
        kas_mailbox.from_kas(cast(Any, agent), args, cast(Any, None))
    assert refused.value.to_json()["reason"] == "owner_only"
    assert "own identity" in str(refused.value.to_json()["next"])


def test_new_passwords_are_long_random_and_mixed(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {kas_mailbox.new_password() for _ in range(50)}
    assert len(seen) == 50
    for value in seen:
        assert len(value) == kas_mailbox.PASSWORD_LENGTH
        assert any(c.islower() for c in value)
        assert any(c.isupper() for c in value)
        assert any(c.isdigit() for c in value)
    # a draw without one of the three kinds is drawn again
    length = kas_mailbox.PASSWORD_LENGTH
    draws = iter(["a"] * length + list("aB1" + "x" * (length - 3)))
    monkeypatch.setattr(secrets, "choice", lambda _alphabet: next(draws))
    assert kas_mailbox.new_password() == "aB1" + "x" * (length - 3)
    assert 10 <= length <= 30  # the provider's limits of a mailbox password
