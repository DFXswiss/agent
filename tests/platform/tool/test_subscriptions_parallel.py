"""Subscriptions side by side against the hub double (KOR-73, ADR-100; rule E-33): `add` with an own mailbox, the use
for organizations and a registration (all of it with the login, no record before it completed, `slot`, `extended`),
`add-many`, the check for humans (`check`: picture, a person's click, `relay`), `mailbox` (set, clear, check) and the
parser of the new responses."""

from __future__ import annotations

import base64
import contextlib
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_platform import devicereq, refusals, signinpage, subscriptions
from agent_platform import relay as sessions
from agent_platform.account import Account
from agent_platform.credentials import put_record
from agent_platform.errors import PlatformError
from agent_platform.state import Home
from agent_runner.crypto.credential import open_credential
from agent_runner.crypto.encoding import parse_json
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.programs import BOTH, FIRST, Program, runs_both
from .fakes.relay import Picture, opened, relay, relay_picture, respond, verify
from .fakes.subscriptions import add, state_of
from .hubfake import HubFake, Json, User
from .seeding import assign_device
from .test_admit import team
from .test_subscriptions import completes, held, login_of, own_login, sealed, stored

ORG = "01930001-0000-7000-8000-0000000000aa"
JPEG = base64.b64encode(b"\xff\xd8\xff\xe0 picture").decode()
IMAGE: Json = {"width": 960, "height": 600, "data": JPEG}
VERIFY = Picture(1, IMAGE)
"""A check for humans as the device answers it: the picture into the hub's relay, then `verify {frame}` (ADR-100
amendment of 2026-12-12: the hub stores no pictures)."""
VERIFY_BODY = {"step": "verify", "frame": 1}
AUTHORIZE = FIRST.authorize
PASSWORD = "mailbox-password-of-the-test"
MAILBOX = ("--mailbox-host", "imap.example.com", "--mailbox-user", "sub@example.com")
MAILBOX_EMAIL = ("--mailbox-email", "sub@example.com")
BOX = {
    "imap_host": "imap.example.com",
    "imap_port": 993,
    "imap_user": "sub@example.com",
    "imap_password": PASSWORD,
    "email": "sub@example.com",
}


@pytest.fixture(autouse=True)
def fast_polls(monkeypatch: pytest.MonkeyPatch, hub: HubFake) -> None:
    monkeypatch.setattr(devicereq, "POLL_S", 0.01)
    state_of(hub).announce = True


def parallel_device(tool: Tool, hub: HubFake, account: User) -> str:
    _org, _wg, device = assign_device(tool, hub, account)
    runs_both(hub, device)
    return device


def slot_of(hub: HubFake, request_id: str) -> object:
    return relay(hub).requests[request_id]["slot"]


@BOTH
def test_add_sends_mailbox_and_registration_with_the_login_and_writes_nothing(
    tool: Tool, hub: HubFake, account: User, program: Program
) -> None:
    parallel_device(tool, hub, account)
    relay(hub).script[program.request] = [[(VERIFY, False)]]
    argv = ("subscriptions", "add", *program.flag, "--name", "Ada", "--note", "team", *MAILBOX, *MAILBOX_EMAIL)
    extra = ("--mailbox-password-stdin", "--org", ORG, "--org", ORG, "--register-name", "Ada Example")
    consents = ("--birth-date", "1990-04-01", "--consent", "terms", "--consent", "age", "--consent", "terms")
    code, added = tool.run(*argv, *extra, *consents, "--wait", "5", stdin=PASSWORD + "\n")
    assert code == 0, added
    assert added["step"] == "verify"
    assert added["frame"] == 1
    assert "image" not in added
    assert f"subscriptions check --request {added['request_id']} --out frame.jpg" in added["next"]
    record_id = added["subscription_id"]
    # no record before the login completed (ADR-1892 section 6e): the use follows it
    assert (state_of(hub).records, state_of(hub).puts) == ({}, [])
    assert added["then"].endswith(f"agent-platform subscriptions use --id {record_id} --org {ORG}")
    person = {"name": "Ada Example", "birth_date": "1990-04-01", "consents": ["terms", "age"]}
    root = program.root(record_id, mode="automatic", name="Ada", note="team", account=person, mailbox=BOX)
    assert opened(hub, added["request_id"]) == root
    assert slot_of(hub, added["request_id"]) == record_id
    assert PASSWORD not in json.dumps(added)
    assert tool.run("subscriptions", "list")[1]["subscriptions"] == []
    # an e-mail of an automatic login and the waiting state name their next step
    relay(hub).script[program.request] = [[({"step": "progress", "stage": "verified"}, False)]]
    options = ("--automatic", "--email", "b@example.com", "--org", ORG, "--wait", "0")
    waiting = tool.run("subscriptions", "add", *program.flag, "--name", "B", *options)
    assert waiting[1]["next"] == f"agent-platform subscriptions check --request {waiting[1]['request_id']}"
    assert cast(Json, opened(hub, waiting[1]["request_id"]))["email"] == "b@example.com"


@BOTH
@pytest.mark.parametrize("refused", [False, True])
def test_the_use_of_a_new_subscription_is_sealed_once_its_login_is_done(
    tool: Tool, hub: HubFake, account: User, program: Program, refused: bool
) -> None:
    """The device writes the record with the login; then the tool seals the use. A refused write names the command that
    sets the use, and the login stays, alike for `add` and `add-many`."""
    parallel_device(tool, hub, account)
    acme = team(tool, "Acme")
    relay(hub).script[program.request] = [[(completes(hub, account, kind=program.kind), True)]] * 2
    state_of(hub).refuse_put = refused
    code, added = tool.run("subscriptions", "add", *program.flag, "--name", "Seat", "--org", acme, "--wait", "5")
    [record_id] = state_of(hub).records
    command, use = "agent-platform subscriptions use --id", {"pool": False, "orgs": [acme]}
    if refused:
        assert (code, added["step"], added["then"]) == (1, "done", f"{command} {record_id} --org {acme}")
        assert (added["use_failed"]["error"], added["use_failed"]["hub_error"]) == ("hub_refused", "forbidden")
        assert [(item["step"], item["hub_error"]) for item in added["refused"]] == [("use", "forbidden")]
        entries = json.dumps([program.entry(name="Two", orgs=[acme])])
        many = tool.run("subscriptions", "add-many", "--file", "-", "--wait", "5", stdin=entries)[1]
        [row] = many["subscriptions"]
        assert (row["step"], row["use_failed"]["error"]) == ("done", "hub_refused")
        assert row["then"].startswith(command)
        return
    assert (code, added["step"], added["use"]) == (0, "done", use)
    assert stored(hub, account, record_id)["use"] == state_of(hub).puts[-1]["use"] == use
    assert "then" not in added


@BOTH
@pytest.mark.parametrize("many", [False, True])
def test_the_use_of_a_new_subscription_keeps_the_own_sessions_chosen_meanwhile(
    tool: Tool, hub: HubFake, account: User, program: Program, many: bool
) -> None:
    """Between the login and the use another device gives the new record the own sessions: they stay beside the
    organization, whose address key alone is needed, alike for `add` and `add-many`."""
    parallel_device(tool, hub, account)
    acme, done = team(tool, "Acme"), completes(hub, account, kind=program.kind)

    def chosen(request: Json) -> Json:
        answer, record_id = done(request), request["subscription_id"]
        content = {**stored(hub, account, record_id), "use": {"pool": False, "orgs": [account.id]}}
        add(hub, account.id, sealed(hub, account, content, record_id=record_id, kind=program.kind, version=2))
        return answer

    relay(hub).script[program.request] = [[(chosen, True)]]
    if many:
        entries = json.dumps([program.entry(name="Seat", orgs=[acme])])
        [added] = tool.run("subscriptions", "add-many", "--file", "-", "--wait", "5", stdin=entries)[1]["subscriptions"]
    else:
        added = tool.run("subscriptions", "add", *program.flag, "--name", "Seat", "--org", acme, "--wait", "5")[1]
    assert (added["step"], added["use"]) == ("done", {"pool": False, "own": True, "orgs": [acme]})
    [record_id] = state_of(hub).records
    [put] = state_of(hub).puts
    assert stored(hub, account, record_id)["use"] == put["use"] == {"pool": False, "orgs": sorted([acme, account.id])}
    assert [item["org_id"] for item in put["addresses"]] == [acme]


@pytest.mark.parametrize(
    "argv",
    [
        (*MAILBOX, "--mailbox-password-stdin"),
        (*MAILBOX, *MAILBOX_EMAIL),
        ("--mailbox-password-stdin",),
        ("--consent", "terms"),
        ("--register-name", "Ada", "--birth-date", "1990-02-30"),
        ("--register-name", "Ada", "--birth-date", "01.04.1990"),
        ("--register-name", "x" * 101),
        ("--org", "not-an-org"),
        ("--mailbox-host", "bad host", "--mailbox-user", "u", *MAILBOX_EMAIL, "--mailbox-password-stdin"),
    ],
)
@BOTH
def test_add_refuses_malformed_options(
    tool: Tool, hub: HubFake, account: User, program: Program, argv: tuple[str, ...]
) -> None:
    parallel_device(tool, hub, account)
    found = tool.run("subscriptions", "add", *program.flag, "--name", "x", *argv, stdin=PASSWORD)[1]
    assert found["error"] == "invalid_argument", found
    assert relay(hub).requests == {}


@BOTH
def test_new_fields_need_a_device_that_runs_logins_side_by_side(
    tool: Tool, hub: HubFake, account: User, program: Program
) -> None:
    kind = program.kind
    _org, _wg, device = assign_device(tool, hub, account)
    runs_both(hub, device, side=False)
    found = tool.run("subscriptions", "add", *program.flag, "--name", "x", "--register-name", "Ada")[1]
    assert (found["error"], found["reason"]) == ("no_device", "device_outdated")
    # the new login of a stored record too, with a mailbox or without: one may be stored until the device writes
    boxed = add(hub, account.id, sealed(hub, account, login_of(kind, name="Boxed", mailbox=BOX), kind=kind))
    assert tool.run("subscriptions", "login", "--id", boxed)[1]["reason"] == "device_outdated"
    automatic = tool.run("subscriptions", "add", "--program", "--automatic")[1]  # the second program's needs it too
    assert automatic["reason"] == "device_outdated"
    plain = add(hub, account.id, sealed(hub, account, login_of(kind, name="Plain"), kind=kind))
    assert tool.run("subscriptions", "login", "--id", plain)[1]["reason"] == "device_outdated"
    assert relay(hub).requests == {}
    runs_both(hub, device)
    relay(hub).script[program.request] = [[(program.authorize, False)]] * 2
    again = tool.run("subscriptions", "login", "--id", plain, "--wait", "5")[1]
    assert opened(hub, again["request_id"]) == program.root(plain)
    boxed_again = tool.run("subscriptions", "login", "--id", boxed, "--automatic", "--wait", "5")[1]
    assert opened(hub, boxed_again["request_id"]) == program.root(boxed, mode="automatic")
    assert slot_of(hub, boxed_again["request_id"]) == boxed
    # what a record holds that does not open here is unknown, maybe a mailbox: the login writes it anew, on a device
    # that keeps one
    broken = add(hub, account.id, sealed(hub, account, login_of(kind), key=b"w" * 32, kind=kind))
    healed = tool.run("subscriptions", "login", "--id", broken, "--wait", "0")[1]
    assert opened(hub, healed["request_id"]) == program.root(broken)
    state_of(hub).parallel.clear()
    state_of(hub).options.clear()
    assert tool.run("subscriptions", "login", "--id", broken)[1]["reason"] == "device_outdated"


@BOTH
def test_a_login_the_device_did_not_store_names_the_own_account_only_for_a_stored_one(
    tool: Tool, hub: HubFake, account: User, program: Program
) -> None:
    parallel_device(tool, hub, account)
    relay(hub).script[program.request] = [[({"step": "failed", "code": "token_invalid"}, True)]] * 3
    login = {**login_of(program.kind), "mailbox": BOX}
    held = add(hub, account.id, sealed(hub, account, login, kind=program.kind))
    again = tool.run("subscriptions", "login", "--id", held, "--automatic", "--wait", "5")[1]
    # the device compares only an automatic login with the account the record had
    manual = tool.run("subscriptions", "login", "--id", held, "--wait", "5")[1]
    new = tool.run("subscriptions", "add", *program.flag, "--name", "x", "--wait", "5")[1]
    reasons = [found["reason"] for found in (again, manual, new)]
    assert reasons == ["login_not_stored", "login_not_usable", "login_not_usable"]


@pytest.mark.parametrize(("refusal", "code"), [("not_found", "not_found"), ("forbidden", "hub_refused")])
def test_a_login_of_a_record_the_hub_does_not_give_ends(refusal: str, code: str) -> None:
    def call(_method: str, _path: str, _body: object = None) -> Json:
        raise PlatformError("hub_refused", hub_error=refusal)

    args = SimpleNamespace(id=uuid7(), email=None, automatic=False, wait=0)
    with pytest.raises(PlatformError) as refused:
        subscriptions.login(cast(Any, SimpleNamespace(call=call)), args, PLAIN_CONTEXT)
    assert refused.value.code == code


PURPOSE = Path(__file__).resolve().parents[3] / "contracts/fixtures/api/me-devices.response/valid/purpose.json"
"""The answer the hub's test produces (`tests/platform/hub/requests/test_purposes.py`)."""
DEVICE, OTHER = "01930014-0000-7000-8000-000000000014", "01930015-0000-7000-8000-000000000015"
HOME = "01930002-0000-7000-8000-000000000002"


def test_the_login_goes_to_the_device_the_hub_prefers(monkeypatch: pytest.MonkeyPatch) -> None:
    """E-58: the device of the shared fixture the hub's test produces - its `preferred` device and its `can`."""
    answer: Json = json.loads(PURPOSE.read_text())
    asked: list[str] = []

    class Stub:
        def call(self, method: str, path: str) -> Json:
            asked.append(path)
            return answer

        def me(self) -> Json:
            return {"orgs": [{"org_id": ORG, "default_wg": HOME, "private": True}]}

    keys = (b"k" * 32, b"s" * 32)
    monkeypatch.setattr(devicereq, "device_keys", lambda _account, device: keys if device == DEVICE else None)
    stub: Any = Stub()
    assert subscriptions._device(stub, None) == (DEVICE, keys, True)
    assert asked == [f"/v1/me/devices?purpose=subscription_login&wg={HOME}"]
    assert subscriptions._device(stub, None, parallel=True)[0] == DEVICE
    assert asked[-1].startswith("/v1/me/devices?purpose=subscription_parallel&")
    assert subscriptions._device(stub, DEVICE) == (DEVICE, keys, True)
    # a named device that cannot serve the login: an older runner, an unknown one, one without a screen
    for named, screen in ((OTHER, False), (uuid7(), False), (DEVICE, True)):
        with pytest.raises(PlatformError) as refused:
            subscriptions._device(stub, named, screen=screen)
        assert refused.value.fields["reason"] == "device_outdated"
    assert asked[-1].startswith("/v1/me/devices?purpose=subscription_screen&")
    monkeypatch.setattr(devicereq, "device_keys", lambda _account, _device: None)  # the logs do not confirm it
    for given in (None, DEVICE):
        with pytest.raises(PlatformError) as unconfirmed:
            subscriptions._device(stub, given)
        assert unconfirmed.value.fields["reason"] == "device_not_assigned"
    monkeypatch.setattr(devicereq, "device_keys", lambda _account, device: keys if device == DEVICE else None)
    # a device can serve the login but is offline: the hub prefers none, as the web shows "no device"
    answer["devices"][0]["online"] = False
    answer["preferred"] = None
    with pytest.raises(PlatformError) as offline:
        subscriptions._device(stub, None)
    assert (offline.value.code, offline.value.fields["reason"]) == ("no_device", "device_offline")
    assert subscriptions._device(stub, DEVICE) == (DEVICE, keys, True)  # named, it is still asked
    with pytest.raises(PlatformError) as outdated:  # no device can serve a login with a screen
        subscriptions._device(stub, None, screen=True)
    assert outdated.value.fields["reason"] == "device_outdated"
    answer.update(devices=[], preferred=None)  # no device at all
    with pytest.raises(PlatformError) as missing:
        subscriptions._device(stub, None)
    assert (missing.value.code, missing.value.fields["reason"]) == ("no_device", "device_not_assigned")
    # a malformed `can` of the hub (the web refuses it as well): no TypeError, no match by substring or key
    for can in (5, "x", "subscription_login_x", [1], {"subscription_login": True}, None):
        answer.update(devices=[{"device_id": DEVICE, "online": True, "can": can}], preferred=DEVICE)
        with pytest.raises(PlatformError) as malformed:
            subscriptions._device(stub, None)
        assert malformed.value.fields["reason"] == "response_invalid"


@BOTH
def test_add_many_starts_every_login_then_follows_them(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, program: Program
) -> None:
    parallel_device(tool, hub, account)
    acme = team(tool, "Acme")
    entries: list[Json] = [
        {"name": "Done", "automatic": True, "orgs": [acme]},
        {"name": "Check", "mailbox": {k: v for k, v in BOX.items() if k != "imap_port"}, "orgs": [ORG]},
        {"name": "Link", "account": {"name": "Ann"}, "email": "ann@example.com"},
        {"name": "Slow", "note": "n"},
    ]
    entries = [program.entry(**entry) for entry in entries]
    relay(hub).script[program.request] = [
        [(completes(hub, account, kind=program.kind), True)],
        [(VERIFY, False)],
        [(program.authorize, False)],
        [({"step": "progress", "stage": "browser_started"}, False)],
    ]
    path = tmp_path / "subscriptions.json"
    path.write_text(json.dumps(entries), encoding="utf-8")
    code, found = tool.run("subscriptions", "add-many", "--file", str(path), "--wait", "1")
    assert code == 0, found
    rows = found["subscriptions"]
    assert [(row["name"], row["step"]) for row in rows] == [
        ("Done", "done"),
        ("Check", "verify"),
        ("Link", "authorize"),
        ("Slow", "progress"),
    ]
    assert [row["provider"] for row in rows] == ["claude" if program is FIRST else "openai"] * 4
    assert "next" not in rows[0]
    assert "check --request" in rows[1]["next"]
    assert program.follow(rows[2]["request_id"]) in rows[2]["next"]
    assert rows[3]["next"] == f"agent-platform subscriptions check --request {rows[3]['request_id']}"
    assert {slot_of(hub, row["request_id"]) for row in rows} == {row["subscription_id"] for row in rows}
    # only the completed login has a record, and its use followed it; the open one names the command that sets its use
    assert list(state_of(hub).records) == [rows[0]["subscription_id"]]
    assert rows[0]["use"] == stored(hub, account, rows[0]["subscription_id"])["use"] == {"pool": False, "orgs": [acme]}
    assert rows[1]["then"].endswith(f"subscriptions use --id {rows[1]['subscription_id']} --org {ORG}")
    assert cast(Json, opened(hub, rows[1]["request_id"]))["mailbox"] == BOX
    assert cast(Json, opened(hub, rows[2]["request_id"]))["account"] == {"name": "Ann"}
    slow = program.root(rows[3]["subscription_id"], name="Slow", note="n")
    assert opened(hub, rows[3]["request_id"]) == slow
    if program is not FIRST:
        return
    # a login that cannot start is reported with its error, the others still run (stdin as the file)
    refusals: list[tuple[int, Json]] = [(403, {"error": "forbidden"})]
    hub.hooks[("POST", "/v1/device-requests")] = lambda _body, _request: refusals.pop() if refusals else None
    relay(hub).script["claude.login"] = [[({"step": "failed", "code": "timeout"}, True)]]
    mixed = [{"name": "Refused", "orgs": [ORG]}, {"name": "Failed", "orgs": [ORG]}]
    rows = tool.run("subscriptions", "add-many", "--file", "-", "--wait", "5", stdin=json.dumps(mixed))[1]
    assert [(row["name"], row.get("error"), row.get("step")) for row in rows["subscriptions"]] == [
        ("Refused", "hub_refused", None),
        ("Failed", None, "failed"),
    ]
    assert rows["error"] == "not_done"
    assert [(item["step"], item["error"], item.get("code")) for item in rows["refused"]] == [
        ("login", "hub_refused", None),
        ("login", "device_request_failed", "timeout"),
    ]
    assert not any({"use", "then"} & set(row) for row in rows["subscriptions"])
    # also one whose login never started names its provider (SUB-PROVIDER)
    assert [row["provider"] for row in rows["subscriptions"]] == ["claude", "claude"]


def test_add_many_takes_subscriptions_of_both_programs_in_one_file(tool: Tool, hub: HubFake, account: User) -> None:
    parallel_device(tool, hub, account)
    entries = json.dumps([{"name": "One"}, {"name": "Two", "program": True}])
    rows = tool.run("subscriptions", "add-many", "--file", "-", "--wait", "0", stdin=entries)[1]["subscriptions"]
    kinds = [relay(hub).requests[row["request_id"]]["kind"] for row in rows]
    assert kinds == ["claude.login", "program.login"]


def test_add_many_takes_two_hundred_and_paces_its_reads(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2026-12-04: one batch holds every subscription a user may hold (200; 201 entries are refused before anything is
    sent, below); the starts and the rounds that follow the open logins are spaced so that the requests stay within
    `REQUESTS_PER_MINUTE` (a start every 0.4 s; 200 open logins: one round every 40 s instead of every `POLL_S`)."""
    parallel_device(tool, hub, account)
    slept: list[float] = []
    monkeypatch.setattr(subscriptions, "time", SimpleNamespace(monotonic=time.monotonic, sleep=slept.append))
    content = json.dumps([{"name": f"sub-{index}"} for index in range(200)])
    code, found = tool.run("subscriptions", "add-many", "--file", "-", "--wait", "5", stdin=content)
    assert code == 0, found
    rows = found["subscriptions"]
    assert [row["name"] for row in rows] == [f"sub-{index}" for index in range(200)]
    assert {row["step"] for row in rows} == {"waiting"}
    assert len(relay(hub).requests) == 200
    per_minute = subscriptions.REQUESTS_PER_MINUTE
    assert slept[:199] == [subscriptions.START_REQUESTS * 60 / per_minute] * 199 == [0.4] * 199
    assert slept[199:]
    assert set(slept[199:]) == {200 * 60 / per_minute} == {40.0}
    # one entry: no pause before its start, and few open logins are read at the poll interval of before (2 s)
    monkeypatch.setattr(devicereq, "POLL_S", 2.0)
    slept.clear()
    tool.run("subscriptions", "add-many", "--file", "-", "--wait", "1", stdin=json.dumps([{"name": "one"}]))
    assert slept
    assert set(slept) == {2.0}


def test_add_many_paces_by_every_login_it_reads(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A login waiting for the person (`authorize`, `verify`) is read again each round like an open one, so the pause
    after a round counts every login read in it (review of 2026-12-04: two at `authorize` and one open login are three
    reads a round, 0.6 s apart, not 0.2 s)."""
    parallel_device(tool, hub, account)
    slept: list[float] = []
    monkeypatch.setattr(subscriptions, "time", SimpleNamespace(monotonic=time.monotonic, sleep=slept.append))
    relay(hub).script["claude.login"] = [
        [(AUTHORIZE, False)],
        [(VERIFY, False)],
        [({"step": "progress", "stage": "browser_started"}, False)],
    ]
    entries = json.dumps([{"name": "a"}, {"name": "b"}, {"name": "c"}])
    code, found = tool.run("subscriptions", "add-many", "--file", "-", "--wait", "1", stdin=entries)
    assert code == 0, found
    assert [row["step"] for row in found["subscriptions"]] == ["authorize", "verify", "progress"]
    assert slept[:2] == [0.4, 0.4]
    assert slept[2:]
    assert set(slept[2:]) == {3 * 60 / subscriptions.REQUESTS_PER_MINUTE} == {0.6}


def test_add_many_waits_when_the_hub_limits_its_rate(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read the hub refuses for the rate (`429 rate_limited`) waits as the hub says (`Retry-After`, else 1 s) and is
    read again in the next round; the other logins go on, and a login never read is shown waiting. Another refusal
    still ends the command."""
    parallel_device(tool, hub, account)
    slept: list[float] = []
    monkeypatch.setattr(subscriptions, "time", SimpleNamespace(monotonic=time.monotonic, sleep=slept.append))
    refusals: list[tuple[Any, ...]] = []
    handle = hub.handle

    def limited(method: str, target: str, headers: dict[str, str], raw: bytes) -> tuple[Any, ...]:
        found = handle(method, target, headers, raw)
        if method == "GET" and target.startswith("/v1/device-requests/") and refusals:
            status, answer, *extra = refusals.pop(0)
            return (status, answer, found[2], *extra)
        return found

    monkeypatch.setattr(hub, "handle", limited)
    done = ({"step": "done", "email": "x@example.com"}, True)
    relay(hub).script["claude.login"] = [[done], [done]]
    refusals[:] = [(429, {"error": "rate_limited"}), (429, {"error": "rate_limited"}, {"Retry-After": "3"})]
    entries = json.dumps([{"name": "one"}, {"name": "two"}])
    code, found = tool.run("subscriptions", "add-many", "--file", "-", "--wait", "5", stdin=entries)
    assert code == 0, found
    assert [row["step"] for row in found["subscriptions"]] == ["done", "done"]
    assert (slept.count(1.0), slept.count(3.0)) == (1, 1)
    # the deadline passes while the hub still refuses: the login is shown waiting, with the command that follows it
    refusals[:] = [(429, {"error": "rate_limited"})] * 1000
    found = tool.run("subscriptions", "add-many", "--file", "-", "--wait", "0", stdin=json.dumps([{"name": "x"}]))[1]
    [row] = found["subscriptions"]
    assert row["step"] == "waiting"
    assert row["next"] == f"agent-platform subscriptions check --request {row['request_id']}"
    # another refusal ends the command
    refusals[:] = [(403, {"error": "forbidden"})]
    failed = tool.run("subscriptions", "add-many", "--file", "-", "--wait", "5", stdin=json.dumps([{"name": "y"}]))[1]
    assert (failed["error"], failed["hub_error"]) == ("hub_refused", "forbidden")


@pytest.mark.parametrize(
    ("content", "entry"),
    [
        ("[]", None),
        ("{}", None),
        ("not json", None),
        # at most 200 entries (2026-12-04, the subscriptions a user may hold)
        ("[" + ",".join(['{"name": "x"}'] * 201) + "]", None),
        ('[{"name": "x"}, {"name": "x", "other": 1}]', 1),
        ('[{"name": ""}]', 0),
        ('[{"name": "x", "automatic": "yes"}]', 0),
        ('[{"name": "x", "program": "yes"}]', 0),
        (json.dumps([{"name": "x", "mailbox": {**BOX, "name": "more"}}]), 0),
        ('[{"name": "x", "mailbox": "box"}]', 0),
        ('[{"name": "x", "mailbox": {"imap_host": "h"}}]', 0),
        ('[{"name": "x", "account": "Ann"}]', 0),
        ('[{"name": "x", "account": {"name": "Ann", "other": 1}}]', 0),
        ('[{"name": "x", "account": {"name": "Ann", "consents": ["payment"]}}]', 0),
        ('[{"name": "x", "account": {"name": "Ann", "consents": ["age", "age"]}}]', 0),
        ('[{"name": "x", "orgs": "org"}]', 0),
        (json.dumps([{"name": "x", "orgs": [str(uuid7()) for _ in range(51)]}]), 0),
        ('[{"name": "x", "email": "bad"}]', 0),
        ('[{"name": "x", "automatic": true, "email": "bad"}]', 0),
        # the second program's login by hand names its account itself
        ('[{"name": "x"}, {"name": "x", "program": true, "email": "a@example.com"}]', 1),
    ],
)
def test_add_many_checks_every_entry_before_sending(
    tool: Tool, hub: HubFake, account: User, content: str, entry: int | None
) -> None:
    parallel_device(tool, hub, account)
    found = tool.run("subscriptions", "add-many", "--file", "-", stdin=content)[1]
    assert found["error"] == "invalid_argument", found
    assert found.get("entry") == entry
    assert relay(hub).requests == {}


def test_add_many_refuses_an_unreadable_or_too_large_file(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parallel_device(tool, hub, account)
    assert tool.run("subscriptions", "add-many", "--file", str(tmp_path / "missing"))[1]["reason"] == "file"
    monkeypatch.setattr(subscriptions, "MAX_FILE", 8)
    big = tmp_path / "big.json"
    big.write_text('[{"name": "x"}]', encoding="utf-8")
    assert tool.run("subscriptions", "add-many", "--file", str(big))[1]["reason"] == "file"
    assert tool.run("subscriptions", "add-many", "--file", str(big), "--wait", "700")[1]["error"] == "invalid_argument"


@BOTH
def test_check_writes_the_picture_and_sends_a_persons_click_or_the_relay(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, program: Program
) -> None:
    parallel_device(tool, hub, account)
    relay(hub).script[program.request] = [[(VERIFY, False)]]
    argv = ("subscriptions", "add", *program.flag, "--name", "C", "--automatic", "--wait", "5")
    root = tool.run(*argv)[1]["request_id"]
    out = tmp_path / "frame.jpg"
    code, seen = tool.run("subscriptions", "check", "--request", root, "--out", str(out))
    assert code == 0, seen
    assert seen["picture"] == {"path": str(out), "frame": 1, "width": 960, "height": 600}
    assert out.read_bytes() == base64.b64decode(JPEG)
    assert "check --request" in seen["next"]
    # the click: the device answers with a newer picture
    original = devicereq.submit

    def answering(account_: Any, target: Any, kind: str, body_: Json, *rest: Any, **options: Any) -> Json:
        prepared = original(account_, target, kind, body_, *rest, **options)
        verify(hub, root, 2, IMAGE)
        return prepared

    monkeypatch.setattr(subscriptions, "submit", answering)
    clicked = tool.run("subscriptions", "check", "--request", root, "--click", "0.25,0.5", "--out", str(out))[1]
    assert clicked["picture"]["frame"] == 2
    follow = [item for item in relay(hub).requests.values() if item["follows"] == root]
    assert [opened(hub, item["request_id"]) for item in follow] == [{"click": {"x": 0.25, "y": 0.5}}]
    assert {item["kind"] for item in follow} == {program.request}
    monkeypatch.setattr(subscriptions, "submit", original)
    # a `verify` whose picture has not reached the relay yet (or is of another frame): nothing is written
    respond(hub, root, {"step": "verify", "frame": 3})
    late = tmp_path / "late.jpg"
    waiting = tool.run("subscriptions", "check", "--request", root, "--out", str(late))[1]
    assert (waiting["step"], waiting["frame"], "picture" in waiting, late.exists()) == ("verify", 3, False, False)
    verify(hub, root, 2, IMAGE)  # back at frame 2, as the click test below expects
    # no newer picture: the click waits up to --wait
    unchanged = tool.run("subscriptions", "check", "--request", root, "--click", "0.5,0.5", "--wait", "1")[1]
    assert (unchanged["step"], unchanged["frame"]) == ("verify", 2)
    # relay: the device ends with the link; the wait ends at the new step
    relay(hub).script[program.request] = [[]]
    respond(hub, root, {**program.authorize, "automation": "failed", "reason": "human_check"})
    given_up = tool.run("subscriptions", "check", "--request", root, "--relay", "--wait", "5")[1]
    assert given_up["step"] == "authorize"
    assert given_up["reason"] == "human_check"
    assert program.follow(root) in given_up["next"]
    assert "picture" not in given_up
    # a click with --wait 0 returns after one read; a finished login has no next step
    respond(hub, root, {"step": "done"}, final=True)
    done = tool.run("subscriptions", "check", "--request", root, "--wait", "0", "--out", str(tmp_path / "x.jpg"))[1]
    assert done["step"] == "done"
    assert "next" not in done


def test_check_refuses_bad_clicks(tool: Tool, hub: HubFake, account: User) -> None:
    root = uuid7()
    for argv in (("--click", "0.1,0.2", "--relay"), ("--click", "a,b"), ("--click", "0.5"), ("--click", "1.5,0.5")):
        found = tool.run("subscriptions", "check", "--request", root, *argv)[1]
        assert found["error"] == "invalid_argument", argv


@pytest.mark.parametrize("step", [{"step": "verify", "frame": 1}, {"step": "needs_human", "vnc_available": False}])
def test_an_agents_click_is_answered_at_once_and_reaches_the_hub_that_tells_the_person(
    monkeypatch: pytest.MonkeyPatch, step: Json
) -> None:
    """ADR-4749 D15 and section 6: the provider's check asks for a human, so an agent's click is not carried out -
    and it is answered, never refused as a wrong argument and never dropped: the answer names the click as not done,
    why, the closest ways and the state of the login, at once and without waiting for the device. The click goes to
    the hub once as the agent's request - the hub tells the person of every request of an agent to a device
    (`tests/platform/hub/agents/test_actions.py`) - and a hub that does not take it never replaces the answer."""
    root = uuid7()
    prepared = {"id": root, "kind": "claude.login", "device": uuid7(), "keys": (b"", b""), "org": None}
    response = {"seq": 1, "status": "verified", "final": False, "body": step}
    view = {"state": "accepted", "expires_at": None, "picture": None, "responses": [response]}
    sent: list[Any] = []
    reads: list[Any] = []
    monkeypatch.setattr(subscriptions, "resume", lambda *_args, **_options: prepared)

    def read(*_args: Any) -> Json:
        reads.append(1)
        return view

    monkeypatch.setattr(subscriptions, "read", read)
    monkeypatch.setattr(subscriptions, "submit", lambda *args, **_options: sent.append(args))
    agent = SimpleNamespace(actor=uuid7(), user_id=uuid7())
    args = SimpleNamespace(wait=60, click="0.5,0.5", relay=False, request=root, out=None)
    with refusals.running() as ledger:
        found = subscriptions.check(cast(Any, agent), args, PLAIN_CONTEXT)
    # one request of the agent to the hub, a follow-up of the login: the hub records it and tells the person
    assert [(call[2], call[3], call[4]) for call in sent] == [("claude.login", {"click": {"x": 0.5, "y": 0.5}}, root)]
    assert len(reads) == 1  # answered at once: the device's answer is not waited for
    assert (found["request_id"], found["step"]) == (root, step["step"])
    assert "next" in found  # the state of the login and what it waits for
    assert ledger.act_missing is True
    [entry] = ledger.refused
    assert (entry["step"], entry["error"]) == ("click", "device_request_failed")
    assert (entry["reason"], entry["failure"], entry["request_id"]) == ("provider_asks_human", "human_check", root)
    for way in ("--relay", "--automatic", "API key"):
        assert way in entry["next"], way

    # a hub that does not answer is named as what it is, beside the answer to the agent and never instead of it
    def down(*_args: Any, **_options: Any) -> None:
        raise PlatformError("hub_unreachable")

    monkeypatch.setattr(subscriptions, "submit", down)
    with refusals.running() as ledger:
        found = subscriptions.check(cast(Any, agent), args, PLAIN_CONTEXT)
    assert found["step"] == step["step"]
    assert [(entry["step"], entry["error"]) for entry in ledger.refused] == [
        ("notice", "hub_unreachable"),
        ("click", "device_request_failed"),
    ]
    monkeypatch.setattr(subscriptions, "submit", lambda *args, **_options: sent.append(args))
    # the person's own identity sends the click as before
    sent.clear()
    args = SimpleNamespace(wait=0, click="0.5,0.5", relay=False, request=root, out=None)
    own = uuid7()
    person = SimpleNamespace(actor=own, user_id=own)
    with refusals.running() as ledger:
        subscriptions.check(cast(Any, person), args, PLAIN_CONTEXT)
    assert [(call[2], call[3]) for call in sent] == [("claude.login", {"click": {"x": 0.5, "y": 0.5}})]
    assert (ledger.act_missing, ledger.refused) == (False, [])


PLAIN_CONTEXT = cast(Any, SimpleNamespace(environ={}, read_stdin=lambda: ""))
PAGE_ADDRESS = "https://provider.example/device?state=s3cr3t-state"
PAGE_CODE = "WDJB-MJHT"
SESSION = {sessions.RELAY_ENV: "/run/agent-orch/relay.sock"}


def waiting_login(monkeypatch: pytest.MonkeyPatch, kind: str) -> Json:
    """A login of `kind` that waits at `authorize` with its page, as `check` and `add-many` read it."""
    root = uuid7()
    prepared = {"id": root, "kind": kind, "device": uuid7(), "keys": (b"", b""), "org": None}
    step = {"step": "authorize", "url": PAGE_ADDRESS, "automation": "failed", "reason": "human_check"}
    if kind == subscriptions.PROGRAM_LOGIN:
        step["user_code"] = PAGE_CODE
    response = {"seq": 1, "status": "verified", "final": False, "body": step}
    view = {"state": "accepted", "expires_at": None, "picture": None, "responses": [response]}
    monkeypatch.setattr(subscriptions, "resume", lambda *_args, **_options: prepared)
    monkeypatch.setattr(subscriptions, "read", lambda *_args: view)
    monkeypatch.setattr(subscriptions, "submit", lambda *_args, **_options: prepared)
    monkeypatch.setattr(subscriptions, "_send", lambda *_args: prepared)
    monkeypatch.setattr(subscriptions, "_device", lambda *_args, **_options: (prepared["device"], (b"", b""), True))
    monkeypatch.setattr(subscriptions, "_require_program", lambda _account: None)
    monkeypatch.setattr(signinpage, "show_in_browser", lambda *_args: pytest.fail("no browser is started"))
    return prepared


@pytest.mark.parametrize("kind", ["claude.login", subscriptions.PROGRAM_LOGIN])
@pytest.mark.parametrize("given_up", [False, True])
def test_check_gives_the_page_of_a_login_out_in_no_text_of_a_session(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], kind: str, *, given_up: bool
) -> None:
    """`subscriptions check`, also after `--relay`, takes no option that asks for the page: in a session its answer
    carries the page's address and code in no field and no text, says what the login waits for and names the command
    that answers them (ADR-4749 D15, `agent_platform.signinpage`)."""
    prepared = waiting_login(monkeypatch, kind)
    own = uuid7()
    person = cast(Any, SimpleNamespace(actor=own, user_id=own))
    args = SimpleNamespace(wait=0, click=None, relay=given_up, request=prepared["id"], out=None)
    with sessions.session_mode(SESSION):
        found = subscriptions.check(person, args, PLAIN_CONTEXT)
    whole = json.dumps(found)
    assert PAGE_ADDRESS not in whole
    assert PAGE_CODE not in whole
    assert not set(found) & set(signinpage.PAGE_FIELDS)
    assert (found["request_id"], found["step"], found["reason"]) == (prepared["id"], "authorize", "human_check")
    assert found["waiting_for"] == signinpage.WAITING["authorize"]
    assert f"subscriptions login --request {prepared['id']} --wait 0 --show-page" in found["next"]
    assert capsys.readouterr().err == ""
    # a person's computer reads the answer of before
    shown = subscriptions.check(person, args, PLAIN_CONTEXT)
    assert (shown["url"], "waiting_for" in shown) == (PAGE_ADDRESS, False)


@pytest.mark.parametrize("program", [False, True])
def test_add_many_gives_the_page_of_a_login_out_in_no_text_of_a_session(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *, program: bool
) -> None:
    """`subscriptions add-many` takes no option that asks for a page either: in a session the row of a login that
    waits at `authorize` carries neither address nor code, and its `next` names the command that answers them."""
    prepared = waiting_login(monkeypatch, subscriptions.PROGRAM_LOGIN if program else "claude.login")
    entry = subscriptions.entry_of({"name": "One", "program": program})
    monkeypatch.setattr(subscriptions, "_entries", lambda *_args: [entry])
    own = uuid7()

    class Person(SimpleNamespace):
        def rate_refusals(self) -> Any:
            return contextlib.nullcontext()  # the reads of the test are never refused for the rate

    args = SimpleNamespace(wait=0, device=None, file="-")
    with sessions.session_mode(SESSION):
        found = subscriptions.add_many(cast(Any, Person(actor=own, user_id=own)), args, PLAIN_CONTEXT)
    [row] = found["subscriptions"]
    whole = json.dumps(found)
    assert PAGE_ADDRESS not in whole
    assert PAGE_CODE not in whole
    assert not set(row) & set(signinpage.PAGE_FIELDS)
    assert (row["request_id"], row["step"], row["name"]) == (prepared["id"], "authorize", "One")
    assert row["waiting_for"] == signinpage.WAITING["authorize"]
    assert f"subscriptions login --request {prepared['id']} --wait 0 --show-page" in row["next"]
    assert capsys.readouterr().err == ""


@BOTH
def test_the_mailbox_check_of_an_organizations_subscription_names_its_owner(
    monkeypatch: pytest.MonkeyPatch, program: Program
) -> None:
    """`subscriptions mailbox --check` of a subscription the organization owns asks a device of that organization and
    names the owner in its request (ADR-1892)."""
    record_id, org = str(uuid7()), str(uuid7())
    seen: dict[str, Any] = {}

    def device(
        _account: object, chosen: object, *, parallel: bool, org: str | None, kind: str
    ) -> tuple[str, Json, None]:
        seen["device"] = (chosen, parallel, org, kind)
        return "device", {}, None

    def submit(_account: object, target: object, kind: str, request: Json, *, org: str | None) -> Json:
        seen["submit"] = (target, kind, request, org)
        return {"id": "request"}

    monkeypatch.setattr(
        subscriptions, "fetch", lambda _account, found: {"id": found, "record": {"header": {"kind": program.kind}}}
    )
    monkeypatch.setattr(subscriptions, "owner_keys", lambda _account, _answer: (org, {}))
    monkeypatch.setattr(subscriptions, "_device", device)
    monkeypatch.setattr(subscriptions, "submit", submit)
    monkeypatch.setattr(subscriptions, "wait", lambda _account, _prepared, _wait, _steps: {"step": "done"})
    monkeypatch.setattr(subscriptions, "finish", lambda _prepared, found: found)
    given = dict.fromkeys(("mailbox_host", "mailbox_port", "mailbox_user", "mailbox_email", "org", "device"))
    flags = dict.fromkeys(("from_kas", "all_missing", "dry_run", "mailbox_password_stdin", "clear"), False)
    args = SimpleNamespace(**given, **flags, id=record_id, check=True, wait=5)
    found = subscriptions.mailbox(cast(Any, None), args, PLAIN_CONTEXT)
    assert found == {"subscription_id": record_id, "step": "done"}
    assert seen["device"] == (None, True, org, program.kind)
    assert seen["submit"] == (("device", {}), "mailbox.check", {"subscription_id": record_id, "owner": org}, org)


@BOTH
def test_mailbox_sets_clears_and_checks_the_own_mailbox(
    tool: Tool, hub: HubFake, account: User, program: Program
) -> None:
    device = parallel_device(tool, hub, account)
    content = login_of(program.kind, name="Team", use={"pool": False, "orgs": [ORG]})
    record_id = add(hub, account.id, sealed(hub, account, content, kind=program.kind))
    argv = ("subscriptions", "mailbox", "--id", record_id, *MAILBOX, *MAILBOX_EMAIL, "--mailbox-password-stdin")
    code, done = tool.run(*argv, stdin=PASSWORD)
    assert code == 0, done
    assert (done["version"], done["mailbox"]) == (2, "sub@example.com")
    assert stored(hub, account, record_id)["mailbox"] == BOX
    assert stored(hub, account, record_id)["use"] == {"pool": False, "orgs": [ORG]}
    relay(hub).script["mailbox.check"] = [[({"step": "done", "valid": True}, True)]]
    checked = tool.run("subscriptions", "mailbox", "--id", record_id, "--check", "--wait", "5")[1]
    assert (checked["step"], checked["valid"], checked["device_id"]) == ("done", True, device)
    assert opened(hub, checked["request_id"]) == {"subscription_id": record_id}
    # a device whose login program is missing takes no mailbox check of a subscription either (it serves that login)
    state_of(hub).cli_missing.add(device)
    refused = tool.run("subscriptions", "mailbox", "--id", record_id, "--check", "--wait", "5")[1]
    assert (refused["error"], refused["reason"]) == ("no_device", "login_cli_missing")
    assert "mailbox check" in refused["next"]
    state_of(hub).cli_missing.clear()
    code, ported = tool.run(*argv, "--mailbox-port", "143", stdin=PASSWORD)
    assert code == 0, ported
    assert stored(hub, account, record_id)["mailbox"] == {**BOX, "imap_port": 143}
    cleared = tool.run("subscriptions", "mailbox", "--id", record_id, "--clear")[1]
    assert cleared["mailbox"] is None
    assert "mailbox" not in stored(hub, account, record_id)
    for options, stdin in (
        (("--check", "--clear"), ""),
        (("--check", *MAILBOX, *MAILBOX_EMAIL, "--mailbox-password-stdin"), PASSWORD),
        ((), ""),
        (("--clear", *MAILBOX, *MAILBOX_EMAIL, "--mailbox-password-stdin"), PASSWORD),
        (("--wait", "700"), ""),
    ):
        found = tool.run("subscriptions", "mailbox", "--id", record_id, *options, stdin=stdin)[1]
        assert found["error"] == "invalid_argument", options


@BOTH
def test_the_primary_record_of_either_provider_takes_an_own_mailbox(
    tool: Tool, hub: HubFake, account: User, program: Program
) -> None:
    """The user's primary record is written by its kind, without a use, and its login stays the stored one."""
    device = parallel_device(tool, hub, account)
    record_id = own_login(hub, account, program.kind, name="Seat", note="n")
    before = held(hub, account, program.kind)
    argv = ("subscriptions", "mailbox", "--id", record_id)
    code, done = tool.run(*argv, *MAILBOX, *MAILBOX_EMAIL, "--mailbox-password-stdin", stdin=PASSWORD)
    assert code == 0, done
    assert (done["version"], done["mailbox"]) == (2, "sub@example.com")
    assert held(hub, account, program.kind) == {**before, "mailbox": BOX}
    relay(hub).script["mailbox.check"] = [[({"step": "done", "valid": True}, True)]]
    checked = tool.run(*argv, "--check", "--wait", "5")[1]
    assert (checked["step"], checked["valid"], checked["device_id"]) == ("done", True, device)
    assert opened(hub, checked["request_id"]) == {"subscription_id": record_id}
    assert tool.run(*argv, "--clear")[1]["mailbox"] is None
    assert held(hub, account, program.kind) == before
    puts = state_of(hub).kind_puts
    assert [(put["same_login"], "use" in put, "address" in put) for put in puts] == [(True, False, False)] * 2
    assert state_of(hub).puts == []


@BOTH
def test_the_new_responses_are_parsed(program: Program) -> None:
    def parse(body_: Json) -> Json | None:
        return devicereq.response_body(program.request, body_)

    link = program.authorize
    assert parse(VERIFY_BODY) == VERIFY_BODY
    assert parse({"step": "needs_human", "vnc_available": True}) is not None
    assert parse({"step": "done", "email": "x@example.com"}) is not None
    assert parse({**link, "automation": "failed", "reason": "consent_missing"}) is not None
    off = parse({**link, "automation": "failed", "reason": "device_code_off"})
    assert (off is not None) == (program is not FIRST)  # only the second program's page has that setting
    for stage in ("mail_code_received", "registered", "verified"):
        assert parse({"step": "progress", "stage": stage}) is not None
    for broken in (
        {**link, "automation": "failed", "reason": "solved"},
        {**link, "automation": "done"},
        {**VERIFY_BODY, "frame": 0},
        {**VERIFY_BODY, "frame": True},
        {**VERIFY_BODY, "frame": 101},
        {**VERIFY_BODY, "image": IMAGE},  # a stored response never carries the picture (ADR-100, 2026-12-12)
    ):
        assert parse(broken) is None, broken


@BOTH
def test_the_relayed_picture_is_shown_only_when_it_verifies(
    tool: Tool, hub: HubFake, account: User, program: Program
) -> None:
    """`devicereq.picture`: the view's relayed picture is checked like a response with `seq` = its frame, not final,
    and opened; anything else is no picture (ADR-100 amendment of 2026-12-12: the hub stores no pictures)."""
    parallel_device(tool, hub, account)
    relay(hub).script[program.request] = [[(VERIFY, False)]]
    argv = ("subscriptions", "add", *program.flag, "--name", "P", "--automatic", "--wait", "5")
    root = tool.run(*argv)[1]["request_id"]
    account_ = Account.open(Home.from_env(tool.env))
    prepared = devicereq.resume(account_, root, devicereq.LOGIN_KINDS)
    assert devicereq.read(account_, prepared)["picture"] == {"frame": 1, "image": IMAGE}
    for body_, options in (
        ({"frame": 1, "image": IMAGE}, {"seq": 2}),  # listed under another frame
        ({"frame": 1, "image": IMAGE}, {"final": True}),
        ({"frame": 2, "image": IMAGE}, {}),  # its body names another frame
        ({"frame": 1, "image": {**IMAGE, "width": 0}}, {}),
        ({"frame": 1, "image": {**IMAGE, "height": 5000}}, {}),
        ({"frame": 1, "image": {**IMAGE, "data": "not base64!"}}, {}),
        ({"frame": 1, "image": {**IMAGE, "data": "AA"}}, {}),
        ({"frame": 1, "image": {**IMAGE, "data": 7}}, {}),
        ({"frame": 1, "image": {**IMAGE, "other": 1}}, {}),
        ({"frame": 1, "image": "jpeg"}, {}),
        ({"frame": 1}, {}),
        (["not", "an", "object"], {}),
    ):
        relay_picture(hub, root, body_, frame=1, **options)
        assert devicereq.read(account_, prepared)["picture"] is None, (body_, options)
    relay_picture(hub, root, {"frame": 101, "image": IMAGE}, frame=101)
    assert devicereq.read(account_, prepared)["picture"] is None  # beyond the frames of a login
    pictured = {**prepared, "kind": "github.connect"}
    assert devicereq.picture(account_, pictured, {"frame": 1, "envelope": {}}) is None  # only a login has one
    for item in (None, "junk", {"frame": 1}, {"frame": 1, "envelope": {"header": {}}}):
        assert devicereq.picture(account_, prepared, item) is None, item


def _open_account(tool: Tool) -> Account:
    return Account.open(Home.from_env(tool.env))


@BOTH
def test_a_new_token_keeps_the_words_and_the_mailbox_of_the_login_it_replaces(
    tool: Tool, hub: HubFake, account: User, program: Program
) -> None:
    kind = program.kind
    use = {"pool": False, "orgs": [account.id]}
    old = {**login_of(kind), "name": "Seat", "note": "team", "use": use, "mailbox": BOX}
    hub.credentials[(account.id, kind)] = {"record": sealed(hub, account, old, kind=kind), "version": 1}
    new = {**login_of(kind), "token": "another-token", "email": "new@example.com"}
    user = _open_account(tool)
    try:
        assert put_record(user, kind, dict(new))["version"] == 2
    finally:
        user.close()
    record = hub.credentials[(account.id, kind)]["record"]
    assert parse_json(open_credential(account.cred_keys[1], record, account.identity.sig_public())) == {
        **new,
        "name": "Seat",
        "note": "team",
        "use": use,
        "mailbox": BOX,
    }


@BOTH
@pytest.mark.parametrize("older", [False, True])
def test_a_new_token_never_replaces_another_login_that_took_the_place(
    tool: Tool, hub: HubFake, account: User, program: Program, older: bool
) -> None:
    """The login that was read is deleted and another one stored before the write. The hub refuses it at the ID and the
    tool does not ask again; a hub that compares the version first is asked once more, and the tool finds another ID."""
    kind = program.kind
    slot = (account.id, kind)
    hub.credentials[slot] = {"record": sealed(hub, account, login_of(kind), kind=kind), "version": 1}
    another = {"record": sealed(hub, account, {**login_of(kind), "name": "another"}, kind=kind), "version": 1}
    puts: list[int] = []

    def replaced(_body: Any, _request: Any) -> tuple[int, Any] | None:
        puts.append(1)
        hub.credentials[slot] = another
        return (409, {"error": "version_conflict", "detail": {"expected": 1}}) if older else None

    hub.hooks[("PUT", f"/v1/me/credentials/{kind}")] = replaced
    user = _open_account(tool)
    try:
        with pytest.raises(PlatformError) as refused:
            put_record(user, kind, {**login_of(kind), "token": "another-token", "email": "new@example.com"})
    finally:
        user.close()
    assert refused.value.fields["hub_error"] == ("version_conflict" if older else "request_invalid")
    assert (len(puts), hub.credentials[slot]) == (1, another)
