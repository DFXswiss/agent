"""Subscriptions side by side against the hub double (KOR-73, ADR-100; rule E-33): `add` with an own mailbox, the use
for organizations and a registration (all of it with the login, no record before it completed, `slot`, `extended`),
`add-many`, the check for humans (`check`: picture, a person's click, `relay`), `mailbox` (set, clear, check) and the
parser of the new responses."""

from __future__ import annotations

import base64
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_platform import devicereq, subscriptions
from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_platform.state import Home
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.relay import Picture, opened, relay, relay_picture, respond, verify
from .fakes.subscriptions import add, state_of
from .hubfake import HubFake, Json, User
from .seeding import assign_device
from .test_admit import team
from .test_subscriptions import body, completes, sealed, stored

ORG = "01930001-0000-7000-8000-0000000000aa"
JPEG = base64.b64encode(b"\xff\xd8\xff\xe0 picture").decode()
IMAGE: Json = {"width": 960, "height": 600, "data": JPEG}
VERIFY = Picture(1, IMAGE)
"""A check for humans as the device answers it: the picture into the hub's relay, then `verify {frame}` (ADR-100
amendment of 2026-12-12: the hub stores no pictures)."""
VERIFY_BODY = {"step": "verify", "frame": 1}
AUTHORIZE = {"step": "authorize", "url": "https://claude.ai/oauth/authorize?x=1"}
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
    state_of(hub).parallel.add(device)
    return device


def slot_of(hub: HubFake, request_id: str) -> object:
    return relay(hub).requests[request_id]["slot"]


def test_add_sends_mailbox_and_registration_with_the_login_and_writes_nothing(
    tool: Tool, hub: HubFake, account: User
) -> None:
    parallel_device(tool, hub, account)
    relay(hub).script["claude.login"] = [[(VERIFY, False)]]
    argv = ("subscriptions", "add", "--name", "Ada", "--note", "team", *MAILBOX, *MAILBOX_EMAIL)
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
    assert opened(hub, added["request_id"]) == {
        "mode": "automatic",
        "subscription_id": record_id,
        "extended": True,
        "name": "Ada",
        "note": "team",
        "account": {"name": "Ada Example", "birth_date": "1990-04-01", "consents": ["terms", "age"]},
        "mailbox": BOX,
    }
    assert slot_of(hub, added["request_id"]) == record_id
    assert PASSWORD not in json.dumps(added)
    assert tool.run("subscriptions", "list")[1]["subscriptions"] == []
    # an e-mail of an automatic login and the waiting state name their next step
    relay(hub).script["claude.login"] = [[({"step": "progress", "stage": "verified"}, False)]]
    waiting = tool.run(
        "subscriptions", "add", "--name", "B", "--automatic", "--email", "b@example.com", "--org", ORG, "--wait", "0"
    )
    assert waiting[1]["next"] == f"agent-platform subscriptions check --request {waiting[1]['request_id']}"
    assert cast(Json, opened(hub, waiting[1]["request_id"]))["email"] == "b@example.com"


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
def test_add_refuses_malformed_options(tool: Tool, hub: HubFake, account: User, argv: tuple[str, ...]) -> None:
    parallel_device(tool, hub, account)
    found = tool.run("subscriptions", "add", "--name", "x", *argv, stdin=PASSWORD)[1]
    assert found["error"] == "invalid_argument", found
    assert relay(hub).requests == {}


def test_new_fields_need_a_device_that_runs_logins_side_by_side(tool: Tool, hub: HubFake, account: User) -> None:
    _org, _wg, device = assign_device(tool, hub, account)
    found = tool.run("subscriptions", "add", "--name", "x", "--register-name", "Ada")[1]
    assert (found["error"], found["reason"]) == ("no_device", "device_outdated")
    # the new login of a record with its own mailbox too; without one the device from before is fine
    boxed = add(hub, account.id, sealed(hub, account, body(token=None, name="Boxed", mailbox=BOX)))
    assert tool.run("subscriptions", "login", "--id", boxed)[1]["reason"] == "device_outdated"
    relay(hub).script["claude.login"] = [[(AUTHORIZE, False)]]
    plain = add(hub, account.id, sealed(hub, account, body(token=None, name="Plain")))
    again = tool.run("subscriptions", "login", "--id", plain, "--wait", "5")[1]
    assert opened(hub, again["request_id"]) == {"mode": "manual", "subscription_id": plain}
    assert slot_of(hub, again["request_id"]) is None
    state_of(hub).parallel.add(device)
    relay(hub).script["claude.login"] = [[(AUTHORIZE, False)]]
    boxed_again = tool.run("subscriptions", "login", "--id", boxed, "--automatic", "--wait", "5")[1]
    assert opened(hub, boxed_again["request_id"]) == {
        "mode": "automatic",
        "subscription_id": boxed,
        "extended": True,
    }
    assert slot_of(hub, boxed_again["request_id"]) == boxed
    # a record that does not open, or went between the list and its read
    broken = add(hub, account.id, sealed(hub, account, body(), key=b"w" * 32))
    assert tool.run("subscriptions", "login", "--id", broken)[1]["reason"] == "decrypt_failed"
    with pytest.raises(PlatformError) as gone:
        subscriptions._login_form(cast(Any, SimpleNamespace(call=_not_found)), uuid7())
    assert gone.value.code == "not_found"
    with pytest.raises(PlatformError) as refused:
        subscriptions._login_form(cast(Any, SimpleNamespace(call=_forbidden)), uuid7())
    assert refused.value.fields["hub_error"] == "forbidden"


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


def _forbidden(_method: str, _path: str, _body: object = None) -> Json:
    raise PlatformError("hub_refused", hub_error="forbidden")


def _not_found(_method: str, _path: str, _body: object = None) -> Json:
    raise PlatformError("hub_refused", hub_error="not_found")


def test_add_many_starts_every_login_then_follows_them(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    parallel_device(tool, hub, account)
    acme = team(tool, "Acme")
    entries = [
        {"name": "Done", "automatic": True, "orgs": [acme], "own": True},
        {"name": "Check", "mailbox": {k: v for k, v in BOX.items() if k != "imap_port"}, "orgs": [ORG]},
        {"name": "Link", "account": {"name": "Ann"}, "email": "ann@example.com"},
        {"name": "Slow", "note": "n"},
    ]
    relay(hub).script["claude.login"] = [
        [(completes(hub, account), True)],
        [(VERIFY, False)],
        [(AUTHORIZE, False)],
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
    assert [row["provider"] for row in rows] == ["claude"] * 4
    assert "next" not in rows[0]
    assert "check --request" in rows[1]["next"]
    assert "claude login --request" in rows[2]["next"]
    assert rows[3]["next"] == f"agent-platform subscriptions check --request {rows[3]['request_id']}"
    assert {slot_of(hub, row["request_id"]) for row in rows} == {row["subscription_id"] for row in rows}
    # only the completed login has a record, and its use followed it; the open one names the command that sets its use
    assert list(state_of(hub).records) == [rows[0]["subscription_id"]]
    assert rows[0]["use"] == stored(hub, account, rows[0]["subscription_id"])["use"] == {"pool": False, "orgs": [acme]}
    assert (rows[0]["own_sessions"], state_of(hub).puts[-1]["use"]["own"]) == (True, True)
    assert rows[1]["then"].endswith(f"subscriptions use --id {rows[1]['subscription_id']} --org {ORG}")
    assert cast(Json, opened(hub, rows[1]["request_id"]))["mailbox"] == BOX
    assert cast(Json, opened(hub, rows[2]["request_id"]))["account"] == {"name": "Ann"}
    assert opened(hub, rows[3]["request_id"]) == {
        "mode": "manual",
        "subscription_id": rows[3]["subscription_id"],
        "extended": True,
        "name": "Slow",
        "note": "n",
    }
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
    assert not any({"use", "then"} & set(row) for row in rows["subscriptions"])
    # also one whose login never started names its provider (SUB-PROVIDER)
    assert [row["provider"] for row in rows["subscriptions"]] == ["claude", "claude"]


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


def test_check_writes_the_picture_and_sends_a_persons_click_or_the_relay(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parallel_device(tool, hub, account)
    relay(hub).script["claude.login"] = [[(VERIFY, False)]]
    root = tool.run("subscriptions", "add", "--name", "C", "--automatic", "--wait", "5")[1]["request_id"]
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
    relay(hub).script["claude.login"] = [[]]
    respond(hub, root, {**AUTHORIZE, "automation": "failed", "reason": "human_check"})
    given_up = tool.run("subscriptions", "check", "--request", root, "--relay", "--wait", "5")[1]
    assert given_up["step"] == "authorize"
    assert given_up["reason"] == "human_check"
    assert "claude login --request" in given_up["next"]
    assert "picture" not in given_up
    # a click with --wait 0 returns after one read; a finished login has no next step
    respond(hub, root, {"step": "done"}, final=True)
    done = tool.run("subscriptions", "check", "--request", root, "--wait", "0", "--out", str(tmp_path / "x.jpg"))[1]
    assert done["step"] == "done"
    assert "next" not in done


def test_check_refuses_bad_clicks_and_a_click_of_an_agent(tool: Tool, hub: HubFake, account: User) -> None:
    root = uuid7()
    for argv in (("--click", "0.1,0.2", "--relay"), ("--click", "a,b"), ("--click", "0.5"), ("--click", "1.5,0.5")):
        found = tool.run("subscriptions", "check", "--request", root, *argv)[1]
        assert found["error"] == "invalid_argument", argv
    agent = SimpleNamespace(actor=uuid7(), user_id=uuid7())
    args = SimpleNamespace(wait=0, click="0.5,0.5", relay=False, request=root, out=None)
    with pytest.raises(PlatformError) as refused:
        subscriptions.check(cast(Any, agent), args, cast(Any, None))
    assert (refused.value.code, refused.value.fields["reason"]) == ("invalid_argument", "human_only")


def test_the_mailbox_check_of_an_organizations_subscription_names_its_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    """`subscriptions mailbox --check` of a subscription the organization owns asks a device of that organization and
    names the owner in its request (ADR-1892)."""
    record_id, org = str(uuid7()), str(uuid7())
    seen: dict[str, Any] = {}

    def device(_account: object, chosen: object, *, parallel: bool, org: str | None) -> tuple[str, Json, None]:
        seen["device"] = (chosen, parallel, org)
        return "device", {}, None

    def submit(_account: object, target: object, kind: str, request: Json, *, org: str | None) -> Json:
        seen["submit"] = (target, kind, request, org)
        return {"id": "request"}

    monkeypatch.setattr(subscriptions, "fetch", lambda _account, found: {"id": found})
    monkeypatch.setattr(subscriptions, "owner_keys", lambda _account, _answer: (org, {}))
    monkeypatch.setattr(subscriptions, "_device", device)
    monkeypatch.setattr(subscriptions, "submit", submit)
    monkeypatch.setattr(subscriptions, "wait", lambda _account, _prepared, _wait, _steps: {"step": "done"})
    monkeypatch.setattr(subscriptions, "finish", lambda _prepared, found: found)
    given = dict.fromkeys(("mailbox_host", "mailbox_port", "mailbox_user", "mailbox_email", "org", "device"))
    flags = dict.fromkeys(("from_kas", "all_missing", "dry_run", "mailbox_password_stdin", "clear"), False)
    args = SimpleNamespace(**given, **flags, id=record_id, check=True, wait=5)
    found = subscriptions.mailbox(cast(Any, None), args, cast(Any, None))
    assert found == {"subscription_id": record_id, "step": "done"}
    assert seen["device"] == (None, True, org)
    assert seen["submit"] == (("device", {}), "mailbox.check", {"subscription_id": record_id, "owner": org}, org)


def test_mailbox_sets_clears_and_checks_the_own_mailbox(tool: Tool, hub: HubFake, account: User) -> None:
    device = parallel_device(tool, hub, account)
    record_id = add(hub, account.id, sealed(hub, account, body(name="Team", use={"pool": False, "orgs": [ORG]})))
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


def test_the_new_responses_are_parsed() -> None:
    parse = devicereq.response_body
    assert parse("claude.login", VERIFY_BODY) == VERIFY_BODY
    assert parse("claude.login", {**AUTHORIZE, "automation": "failed", "reason": "consent_missing"}) is not None
    for stage in ("mail_code_received", "registered", "verified"):
        assert parse("claude.login", {"step": "progress", "stage": stage}) is not None
    for broken in (
        {**AUTHORIZE, "automation": "failed", "reason": "solved"},
        {**VERIFY_BODY, "frame": 0},
        {**VERIFY_BODY, "frame": True},
        {**VERIFY_BODY, "frame": 101},
        {**VERIFY_BODY, "image": IMAGE},  # a stored response never carries the picture (ADR-100, 2026-12-12)
    ):
        assert parse("claude.login", broken) is None, broken


def test_the_relayed_picture_is_shown_only_when_it_verifies(tool: Tool, hub: HubFake, account: User) -> None:
    """`devicereq.picture`: the view's relayed picture is checked like a response with `seq` = its frame, not final,
    and opened; anything else is no picture (ADR-100 amendment of 2026-12-12: the hub stores no pictures)."""
    parallel_device(tool, hub, account)
    relay(hub).script["claude.login"] = [[(VERIFY, False)]]
    root = tool.run("subscriptions", "add", "--name", "P", "--automatic", "--wait", "5")[1]["request_id"]
    account_ = Account.open(Home.from_env(tool.env))
    prepared = devicereq.resume(account_, root, ("claude.login",))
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
