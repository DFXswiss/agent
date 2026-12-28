"""Subscriptions logged in centrally against the hub double (ADR-090, rules E-30, E-31): `subscriptions list`
(status, use and the last reading, never a token), `add` and `login` (a `claude.login` with the subscription's ID to a
device that announced `subscriptions`), `rename`, `note`, `logout` (sealed again by the user) and `remove`."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import urlencode

import pytest

from agent_hub.subscriptions import outcomes
from agent_platform import cli, devicereq, subaddresses, subscriptions, subsummary
from agent_platform.account import Account
from agent_platform.errors import NEXT_FOR_REASON, PlatformError
from agent_platform.resign import Resigner
from agent_platform.state import Home
from agent_runner.crypto.credential import new_header, open_credential, seal_credential
from agent_runner.crypto.encoding import b64u_encode, body_json, parse_json
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import ORG as LOG_ORG
from agent_runner.crypto.subaddress import seal_address

from .conftest import Tool, wait_for
from .fakes import onelist
from .fakes.relay import opened, relay
from .fakes.subscriptions import KIND, KINDS, PROGRAM_KIND, add, second, state_of
from .hubfake import HubFake, Json, Request, User, now_ms_text
from .seeding import assign_device
from .test_admit import paired, team

TOKEN = "double-SUBSCRIPTIONCANARY-0123456789"
AUTHORIZE = {"step": "authorize", "url": "https://claude.ai/oauth/authorize?x=1"}
ORG = "01930001-0000-7000-8000-0000000000aa"


@pytest.fixture(autouse=True)
def fast_polls(monkeypatch: pytest.MonkeyPatch, hub: HubFake) -> None:
    monkeypatch.setattr(devicereq, "POLL_S", 0.01)
    state_of(hub).announce = True


def body(token: str | None = TOKEN, **extra: Any) -> Json:
    found: Json = {"email": "team@example.com", "kind": "setup_token", **extra}
    if token is not None:
        found["token"] = token
    return found


def sealed(
    hub: HubFake, user: User, content: object, *, record_id: str | None = None, author: str | None = None, **opt: Any
) -> Json:
    fields = new_header(
        id=record_id or uuid7(),
        owner=user.id,
        kind=opt.get("kind", KIND),
        version=opt.get("version", 1),
        epoch=opt.get("epoch", 1),
        author=author or user.id,
        ts=now_ms_text(),
    )
    signer = hub.platform_devices[author].sig if author in hub.platform_devices else user.identity.sig
    return seal_credential(opt.get("key") or user.cred_keys[1], fields, body_json(content), signer)


def reading(week: float | None, *, unreadable: bool = False) -> Json:
    windows = (
        []
        if week is None
        else [
            {"window": "seven_day", "used_percent": week, "resets_at": None, "severity": None},
            {"window": "five_hour", "used_percent": 1.0, "resets_at": None, "severity": None},
            "noise",
        ]
    )
    return {"fetched_at": now_ms_text(), "device_id": uuid7(), "unreadable": unreadable, "windows": windows}


def stored(hub: HubFake, user: User, record_id: str) -> Json:
    record = state_of(hub).records[record_id]["record"]
    author = record["header"]["author"]
    key = user.identity.sig_public() if author == user.id else hub.agents[author].sig
    return cast(Json, parse_json(open_credential(user.cred_keys[1], record, key)))


def stored_unnamed(hub: HubFake, user: User, kind: str = KIND) -> Json:
    """The opened record the forms without an ID mean."""
    record = hub.credentials[(user.id, kind)]["record"]
    author = record["header"]["author"]
    key = user.identity.sig_public() if author == user.id else hub.agents[author].sig
    return cast(Json, parse_json(open_credential(user.cred_keys[1], record, key)))


def unnamed(hub: HubFake, user: User, content: object, kind: str = KIND) -> str:
    """Store the record the forms without an ID mean; its ID."""
    record = sealed(hub, user, content) if kind == KIND else _sealed_as(user.id, kind, content, user.cred_keys[1], user)
    hub.credentials[(user.id, kind)] = {"record": record, "version": 1}
    return str(record["header"]["id"])


def test_add_and_login_send_the_subscription_to_a_capable_device(tool: Tool, hub: HubFake, account: User) -> None:
    _org, _wg, device = assign_device(tool, hub, account)
    relay(hub).script["claude.login"] = [[(AUTHORIZE, False)]]
    seen = len(tool.opened())
    code, added = tool.run("subscriptions", "add", "--name", "Team 2", "--note", "reviews", "--wait", "5")
    assert code == 0, added
    assert (added["step"], added["url"]) == ("authorize", AUTHORIZE["url"])
    assert f"claude login --request {added['request_id']} --code" in added["next"]
    assert wait_for(lambda: tool.opened()[seen:]) == [AUTHORIZE["url"]]
    assert opened(hub, added["request_id"]) == {
        "mode": "manual",
        "subscription_id": added["subscription_id"],
        "name": "Team 2",
        "note": "reviews",
    }
    relay(hub).script["claude.login"] = [[({"step": "done", "email": "x@example.com"}, True)]]
    done = tool.run("subscriptions", "add", "--name", "Mail", "--automatic", "--email", "a+2@example.com")[1]
    assert done["step"] == "done"
    assert "next" not in done
    assert cast(Json, opened(hub, done["request_id"]))["email"] == "a+2@example.com"
    # log in again: the subscription's ID only
    record_id = add(hub, account.id, sealed(hub, account, body(token=None, name="Old")))
    again = tool.run("subscriptions", "login", "--id", record_id, "--device", device, "--wait", "0")[1]
    assert opened(hub, again["request_id"]) == {"mode": "manual", "subscription_id": record_id}
    for argv in (
        ("add", "--name", ""),
        ("add", "--name", "a\nb"),
        ("add", "--name", "x", "--note", "n" * 501),
        ("add", "--name", "x", "--email", "bad"),
        ("add", "--name", "x", "--automatic", "--email", "bad"),
        ("add", "--name", "x", "--wait", "700"),
    ):
        assert tool.run("subscriptions", *argv)[1]["error"] == "invalid_argument", argv
    assert tool.run("subscriptions", "login", "--id", uuid7())[1]["error"] == "not_found"


def test_only_devices_that_announced_subscriptions_are_used(tool: Tool, hub: HubFake, account: User) -> None:
    assert tool.run("subscriptions", "add", "--name", "x")[1]["reason"] == "device_not_assigned"
    _org, _wg, device = assign_device(tool, hub, account)
    state_of(hub).outdated.add(device)
    assert tool.run("subscriptions", "add", "--name", "x")[1]["reason"] == "device_outdated"
    assert tool.run("subscriptions", "add", "--name", "x", "--device", device)[1]["reason"] == "device_outdated"
    state_of(hub).outdated.clear()
    # the device of 2026-12-07: its login program is missing, so it is not chosen and the answer names the cause
    state_of(hub).cli_missing.add(device)
    for argv in (("add", "--name", "x"), ("add", "--name", "x", "--device", device)):
        refused = tool.run("subscriptions", *argv)[1]
        assert (refused["error"], refused["reason"]) == ("no_device", "login_cli_missing"), argv
    state_of(hub).cli_missing.clear()
    relay(hub).script["claude.login"] = [[({"step": "failed", "code": "login_cli_failed"}, True)]]
    failed = tool.run("subscriptions", "add", "--name", "x", "--wait", "5")[1]
    assert (failed["error"], failed["failure"]) == ("device_request_failed", "login_cli_failed")


def test_list_marks_an_own_subscription_of_an_organization_account(tool: Tool, hub: HubFake, account: User) -> None:
    """HOT-39 (ADR-081 section 8): the hub's `duplicate` is shown with the command that removes the copy."""
    copy = unnamed(hub, account, body())
    other = add(hub, account.id, sealed(hub, account, body(name="Team")), reading(10.0))
    state_of(hub).duplicates.add(copy)
    entries = {item["id"]: item for item in tool.run("subscriptions", "list")[1]["subscriptions"]}
    own = entries[copy]
    assert (own["duplicate"], own["status"], own["name"], own["own_sessions"]) == (True, "logged_in", None, True)
    assert own["next"] == f"agent-platform subscriptions remove --id {copy}"
    assert "duplicate" not in entries[other]


def test_list_says_what_a_subscription_needs_never_not_readable(tool: Tool, hub: HubFake, account: User) -> None:
    """SUB-NEED: the hub's need becomes what is to be done - a login, a check for humans, or the platform at work."""
    since = "2026-11-30T19:30:00.000Z"
    check = add(hub, account.id, sealed(hub, account, body(name="C")), reading(None, unreadable=True))
    login = add(hub, account.id, sealed(hub, account, body(name="L")), reading(10.0))
    renewing = add(hub, account.id, sealed(hub, account, body(token=None, name="R")))
    needs = state_of(hub).needs
    needs[check] = {"cause": "token_expired", "blocker": "human_check", "since": since}
    needs[login] = {"cause": "token_expiring", "blocker": "mailbox_missing", "since": since}
    needs[renewing] = {"cause": "renewal_failed", "blocker": None, "since": since}
    entries = {item["id"]: item for item in tool.run("subscriptions", "list")[1]["subscriptions"]}
    assert {key: (entries[key]["status"], entries[key]["since"]) for key in (check, login, renewing)} == {
        check: ("check_needed", since),
        login: ("login_needed", since),
        renewing: ("renewing", since),
    }
    assert entries[check]["need"] == {"cause": "token_expired", "blocker": "human_check"}
    assert entries[check]["next"] == f"agent-platform subscriptions login --id {check}"
    assert "next" not in entries[renewing]  # the platform is at work
    assert all(item["status"] != "not_readable" for item in entries.values())


def test_list_names_a_subscription_the_provider_refuses_as_login_needed(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """2026-12-14: a subscription the provider refuses (a `blocked` limit) was listed `logged_in` without a need; the
    hub's need `provider_refused` with the blocker `manual` makes it `login_needed` since the block, with the command
    that logs it in again - the one that serves the own sessions like every other.

    The list's `summary` comes from the summary the hub sends beside these needs (`summary_stubs`): both refused
    records are held, and its `owner_requests` names both, so the list ends with the line "Action needed"."""
    # the stub builders import `_shared_row`, `body` and `sealed` from this module: imported here, not at the top
    from .summary_stubs import ANSWER, POOL, SERVING, assert_hub_order, beside, hold, seed  # noqa: PLC0415

    seed(hub, account)
    since = "2026-12-14T08:00:00.000Z"
    need = {"cause": "provider_refused", "blocker": "manual", "since": since}
    state_of(hub).needs.update({POOL: need, SERVING: need})
    answer = json.loads(json.dumps(ANSWER))
    hold(answer, SERVING, category="workspace")
    hold(answer, POOL, category="workspace")
    for name in ("general", "fable"):
        answer[name]["preview"]["lines"][0]["held"] = [
            {"reason": "blocked", "count": 2, "subscriptions": [POOL, SERVING]}
        ]
    state_of(hub).summary = answer
    beside(hub, account, answer)
    assert_hub_order(answer, hub, account)
    code, listed = tool.run("subscriptions", "list")
    assert code == 0, listed
    entries = {item["id"]: item for item in listed["subscriptions"]}
    shown = {"status": "login_needed", "need": {"cause": "provider_refused", "blocker": "manual"}, "since": since}
    assert {key: entries[POOL][key] for key in shown} == shown
    assert entries[POOL]["next"] == f"agent-platform subscriptions login --id {POOL}"
    assert {key: entries[SERVING][key] for key in shown} == shown
    assert entries[SERVING]["next"] == f"agent-platform subscriptions login --id {SERVING}"
    # every subscription by its address (owner order of 2026-12-23; both records of this world name the same one)
    assert listed["summary"][-1] == "Action needed: 2 (team@example.com, team@example.com)"
    # the block ended: the hub names no need, holds neither and names none; the subscription is logged in again
    state_of(hub).needs.clear()
    answer = json.loads(json.dumps(ANSWER))
    state_of(hub).summary = answer
    beside(hub, account, answer, grant=False)
    assert_hub_order(answer, hub, account)
    code, listed = tool.run("subscriptions", "list")
    assert code == 0, listed
    entries = {item["id"]: item for item in listed["subscriptions"]}
    assert (entries[POOL]["status"], "need" in entries[POOL], "next" in entries[POOL]) == ("logged_in", False, False)
    assert listed["summary"][-1] == "Action needed: 0"


def test_list_shows_status_use_and_reading_never_a_token(tool: Tool, hub: HubFake, account: User) -> None:
    _org, _wg, device = assign_device(tool, hub, account)
    serving = unnamed(hub, account, body())
    state_of(hub).readings[account.id] = reading(80.0)
    use = {"pool": True, "orgs": [ORG]}
    full = add(hub, account.id, sealed(hub, account, body(name="Team", note="n", use=use)), reading(10.0))
    out = add(hub, account.id, sealed(hub, account, body(token=None, name="Out")))
    refused = add(hub, account.id, sealed(hub, account, body(name="R"), author=device), reading(None, unreadable=True))
    bad_use = add(hub, account.id, sealed(hub, account, body(use={"pool": True, "orgs": [ORG, ORG]})))
    wrong_key = add(hub, account.id, sealed(hub, account, body(), key=b"w" * 32))
    stale = add(hub, account.id, sealed(hub, account, body(), epoch=9))
    stranger = add(hub, account.id, sealed(hub, account, body(), author=uuid7()))
    code, listed = tool.run("subscriptions", "list")
    assert code == 0, listed
    entries = {item["id"]: item for item in listed["subscriptions"]}
    assert [item["id"] for item in listed["subscriptions"]][:2] == [full, serving]
    assert entries[full] | {"measured_at": None, "device_id": None} == {
        "id": full,
        "provider": "claude",
        "own_sessions": False,
        "week_percent": 10.0,
        "week_resets_at": None,
        "window_percent": 1.0,
        "window_resets_at": None,
        "measured_at": None,
        "device_id": None,
        "name": "Team",
        "note": "n",
        "email": "team@example.com",
        "status": "logged_in",
        "use": use,
        "login": "setup_token",
        "expires_at": None,
        "plan": None,
        "mailbox": None,
        # the one name of a subscription, its address (owner order of 2026-12-23)
        "title": "team@example.com",
    }
    # one that does not verify is named by its ID, its status says why
    assert (entries[stranger]["title"], entries[stranger]["status"]) == (stranger, "unverifiable")
    # one that serves the own sessions is listed like every other: no name of the tool's, its use in full
    assert {key: entries[serving][key] for key in ("name", "use", "own_sessions")} == {
        "name": None,
        "use": {"pool": False, "orgs": []},
        "own_sessions": True,
    }
    assert not any("primary" in entry for entry in entries.values())
    assert entries[out]["status"] == "not_logged_in"
    assert entries[out]["next"] == f"agent-platform subscriptions login --id {out}"
    assert entries[out]["use"] == {"pool": False, "orgs": []}
    assert entries[out]["measured_at"] is None
    # never "not readable" (SUB-NEED): without the hub's need (an older hub) a login is needed since the refusal
    assert (entries[refused]["status"], entries[refused]["since"]) == ("login_needed", entries[refused]["measured_at"])
    assert entries[refused]["next"] == f"agent-platform subscriptions login --id {refused}"  # a setup token: log in
    assert "next" not in entries[serving]
    assert {key: entries[key]["code"] for key in (bad_use, wrong_key, stale, stranger)} == {
        bad_use: "params_invalid",
        wrong_key: "decrypt_failed",
        stale: "epoch_stale",
        stranger: "author_not_writer",
    }
    assert TOKEN not in str(listed)
    # a record gone between the list and its read is left out
    gone = {"id": out, "primary": False, "owner_id": account.id, "version": 1, "epoch": 1, "reading": None}
    state_of(hub).raw_list = {"subscriptions": [{**gone, "created_at": now_ms_text(), "updated_at": now_ms_text()}]}
    del state_of(hub).records[out]
    assert tool.run("subscriptions", "list")[1]["subscriptions"] == []
    state_of(hub).raw_list = {"subscriptions": [{"id": out}]}
    assert tool.run("subscriptions", "list")[1]["reason"] == "response_invalid"


def test_the_address_write_names_the_version_of_the_opened_header_never_the_newer_one_of_own_addresses(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #2355: the real `overview` with `versions` against the hub double and really sealed own records
    names the version of each opened record's signed header and its signature and leaves out one that does not
    verify; `subaddresses.store` with that overview writes the header's version and the record's signature even where
    `own_addresses` names a newer version."""
    newer_record = sealed(hub, account, body(name="Newer"), version=3)
    first_record = sealed(hub, account, body(name="First", email="first@example.com"))
    newer, first = add(hub, account.id, newer_record), add(hub, account.id, first_record)
    stranger = add(hub, account.id, sealed(hub, account, body(), author=uuid7()))
    opened_account = Account.open(Home.from_env(tool.env))
    versions: dict[str, tuple[int, str]] = {}
    listed = subscriptions.overview(opened_account, named=False, versions=versions)
    assert {item["id"] for item in listed["subscriptions"]} == {newer, first, stranger}
    assert versions == {newer: (3, newer_record["sig"]), first: (1, first_record["sig"])}
    # the hub's `own_addresses` names version 5 of every record (a login stored it between the reads)
    own = [{"id": rid, "kind": KIND, "version": 5, "sealed": [], "due": [ORG]} for rid in (newer, first, stranger)]
    hub_call = opened_account.call
    puts: list[tuple[str, Any]] = []

    def call(method: str, path: str, sent: Any = None) -> Json:
        if method == "PUT" and path.endswith("/addresses"):
            puts.append((path.split("/")[3], sent))
            return {"written": len(sent["addresses"])}
        answer = hub_call(method, path, sent)
        return {**answer, "own_addresses": own} if onelist.asked(path)[0] == "/v1/me/subscriptions" else answer

    monkeypatch.setattr(opened_account, "call", call)
    # the organization's member key is no part of this test: each due organization gets the address as it is
    monkeypatch.setattr(
        subaddresses,
        "_sealed",
        lambda _account, _opener, _record, email, orgs: ([_written(org, email) for org in orgs], {}),
    )
    found = subaddresses.store(opened_account, type("Args", (), {"org": None})(), None)
    assert found["written"] == [{"id": rid, "provider": "claude", "orgs": [ORG]} for rid in (newer, first)]
    # the record that does not verify is never written
    assert found["skipped"] == [
        {
            "id": stranger,
            "provider": "claude",
            "reason": "unreadable",
            "next": subaddresses.STEPS["unreadable"],
        },
    ]
    assert puts == [
        (newer, {"version": 3, "sig": newer_record["sig"], "addresses": [_written(ORG, "team@example.com")]}),
        (first, {"version": 1, "sig": first_record["sig"], "addresses": [_written(ORG, "first@example.com")]}),
    ]


def _written(org: str, email: str) -> Json:
    """An address as the stubbed `_sealed` of the address test writes it (the address as it is, epoch 1)."""
    return {"org_id": org, "epoch": 1, "sealed": email}


CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"
CONTRACT_KINDS = KINDS
KEYWORDS = ("type", "enum", "pattern", "maxLength", "maxItems", "minimum", "maximum")
"""The keywords of the two credential contracts a body can break at any value; `minLength` and `minItems` only above
0, `required` per field, `additionalProperties` when false and `uniqueItems` when true."""


def _resolved(node: Json, schema: Json, common: Json) -> Json:
    ref = node.get("$ref")
    if ref is None:
        return node
    where, _, name = str(ref).partition("#/$defs/")
    found: Json = (common if where else schema)["$defs"][name]
    return {**found, **{key: value for key, value in node.items() if key != "$ref"}}


def constraints(node: Json, schema: Json, common: Json, prefix: str = "") -> set[str]:
    """Every constraint of a credential contract, named by its field path and keyword (`mailbox-imap_port-maximum`,
    `required-email`, `additionalProperties`); the requirements of the branches of an `anyOf` are one (`required`),
    as a body breaks them only all together."""
    node = _resolved(node, schema, common)
    if "anyOf" in node:
        found: set[str] = set()
        for branch in node["anyOf"]:
            found |= constraints(branch, schema, common, prefix)
        return {prefix + "required" if name.startswith(prefix + "required-") else name for name in found}
    names = {prefix + key for key in KEYWORDS if key in node}
    names |= {prefix + key for key in ("minLength", "minItems") if node.get(key, 0) > 0}
    names |= {f"{prefix}required-{name}" for name in node.get("required", [])}
    if node.get("additionalProperties") is False:
        names.add(prefix + "additionalProperties")
    if node.get("uniqueItems") is True:
        names.add(prefix + "uniqueItems")
    for name, child in node.get("properties", {}).items():
        names |= constraints(child, schema, common, f"{prefix}{name}-")
    if "items" in node:
        names |= constraints(node["items"], schema, common, f"{prefix}items-")
    return names


def _fixtures() -> list[tuple[str, str, str]]:
    return [
        (kind, validity, path.stem)
        for kind in CONTRACT_KINDS
        for validity in ("invalid", "valid")
        for path in sorted((CONTRACTS / "fixtures" / "credentials" / kind / validity).glob("*.json"))
    ]


def test_every_constraint_of_the_subscription_contracts_has_an_invalid_fixture() -> None:
    """Second Review 2 of #2355 at 6daec3d: the writers' contract check is tested against every constraint of both
    credential contracts, one invalid fixture named by each constraint (`constraints`), so a constraint the contract
    gains fails here until it has its fixture."""
    common = json.loads((CONTRACTS / "common.json").read_text(encoding="utf-8"))
    for kind in CONTRACT_KINDS:
        schema = json.loads((CONTRACTS / "credentials" / f"{kind}.json").read_text(encoding="utf-8"))
        named = constraints(schema, schema, common)
        stems = {path.stem for path in (CONTRACTS / "fixtures" / "credentials" / kind / "invalid").glob("*.json")}
        assert named - stems == set(), kind
        assert len(named) > 20, kind


@pytest.mark.parametrize("case", [fixture for fixture in _fixtures() if fixture[0] == KIND], ids="-".join)
def test_the_contract_check_decides_every_fixture_of_the_first_programs_contract(case: tuple[str, str, str]) -> None:
    """Review 2 of #2355 at bc58158: the writers' tests below reach `contract_body` only for the bodies the opener's
    lenient `valid_body` lets through, so its decision is checked directly on every fixture: each valid one passes,
    each invalid one (one per constraint) fails."""
    kind, validity, stem = case
    content = json.loads((CONTRACTS / "fixtures" / "credentials" / kind / validity / f"{stem}.json").read_text())
    assert subscriptions.contract_body(content) is (validity == "valid")


def test_both_checks_refuse_a_use_that_repeats_an_organization() -> None:
    """Review 2 of #2355 at dcc0ee5: `orgs` of `use` names each organization at most once (`uniqueItems`); the strict
    `contract_body` refuses a repeated one like the opener's `valid_use`, also with `email` null."""
    org = "0190f000-0000-7000-8000-0000000000d1"
    body = {"email": None, "kind": "setup_token", "use": {"pool": False, "orgs": [org, org]}}
    assert (subscriptions.contract_body(body), subscriptions.valid_body(body)) == (False, False)


def _sealed_as(owner: str, kind: str, content: object, key: bytes, user: User) -> Json:
    fields = new_header(id=uuid7(), owner=owner, kind=kind, version=1, epoch=1, author=user.id, ts=now_ms_text())
    return seal_credential(key, fields, body_json(content), user.identity.sig)


@pytest.mark.parametrize("case", [(path, *fixture) for path in ("own", "org") for fixture in _fixtures()], ids="-".join)
def test_the_address_writers_admit_only_a_record_its_contract_allows(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, case: tuple[str, str, str, str]
) -> None:
    """Second Review 2 of #2355 at 6daec3d: every fixture of both credential contracts, really sealed as the owner's
    record and as an organization's, each with a stored address. An invalid body is never admitted to the writer
    (`subscriptions.contract_body`, `credentials.valid_program_subscription`): nothing is written, the stored address
    stays. A valid one is: its address is written, bound to its version and signature; one that names none is skipped
    until a login names it (ADR-1892 section 6e)."""
    path, kind, validity, stem = case
    content = json.loads((CONTRACTS / "fixtures" / "credentials" / kind / validity / f"{stem}.json").read_text())
    org_key = bytes(range(32))
    if path == "own" and kind == KIND:
        record_id = add(hub, account.id, sealed(hub, account, content))
        record = state_of(hub).records[record_id]["record"]
    else:
        owner, key = (account.id, account.cred_keys[1]) if path == "own" else (ORG, org_key)
        record = _sealed_as(owner, kind, content, key, account)
        record_id = record["header"]["id"]
        if path == "own":
            hub.credentials[(account.id, kind)] = {"record": record, "version": 1}
    entry = {"id": record_id, "kind": kind, "version": 1, "sealed": [_written(ORG, "stored")], "due": []}
    answer = {
        "subscriptions": [{"id": record_id}] if kind == KIND else [],
        "records": [{"id": record_id, "record": record}] if kind == KIND else [],
        "program_records": [{"kind": kind, "record": record}] if kind == PROGRAM_KIND else [],
        "addresses": [entry],
    }
    opened_account = Account.open(Home.from_env(tool.env))
    hub_call = opened_account.call
    puts: list[tuple[str, Any]] = []

    def call(method: str, target: str, sent: Any = None) -> Json:
        if method == "PUT" and target.endswith("/addresses"):
            puts.append((target.split("/")[3], sent))
            return {"written": len(sent["addresses"])}
        plain = onelist.asked(target)[0]
        if plain == f"/v1/orgs/{ORG}/subscriptions?records=sealed":
            return onelist.of_org(answer, ORG, sealed=True)
        found = hub_call(method, target, sent)
        return {**found, "own_addresses": [entry]} if plain == "/v1/me/subscriptions" else found

    # the verified log of the organization: the user its admin and a reader of its credential key, epoch 1
    member = SimpleNamespace(sig=b64u_encode(account.identity.sig_public()))
    state = SimpleNamespace(is_admin=lambda _user: True, epoch=lambda _scope, _id: 1, principals={account.id: member})

    def readers(*_args: object) -> frozenset[str]:
        return frozenset({account.id})

    monkeypatch.setattr(opened_account, "call", call)
    monkeypatch.setattr(opened_account, "org_log", lambda _org: SimpleNamespace(state=state))
    monkeypatch.setattr(opened_account, "org_cred_keys", lambda _org: {1: org_key})
    for module in ("agent_platform.reader", "agent_platform.subscriptions"):
        monkeypatch.setattr(f"{module}.excluded", lambda _account, _log: frozenset())
    for module in ("agent_runner.crypto.log.wraps", "agent_platform.subscriptions"):
        monkeypatch.setattr(f"{module}.cred_readers", readers)
    # the member keys are no part of this test: every admitted address goes to the organization as it is, and the stored
    # one does not open, so it names no record that carries no address
    monkeypatch.setattr(subaddresses.Opener, "open", lambda *_args: None)
    monkeypatch.setattr(subaddresses, "_targets", lambda _opener, _entry, _email: [ORG])
    monkeypatch.setattr(
        subaddresses,
        "_sealed",
        lambda _account, _opener, _record, email, orgs: ([_written(org, email) for org in orgs], {}),
    )
    found = subaddresses.store(opened_account, type("Args", (), {"org": None if path == "own" else ORG})(), None)
    if validity == "invalid":
        assert (puts, found["written"]) == ([], [])
        return
    # both kinds: no token of the fixtures of the second program names an address, so the one its record keeps counts
    # (`subaddresses.program_address`, ADR-1882, amendment of 2026-12-24)
    address = content.get("email")
    if address is None:
        assert (puts, [item["reason"] for item in found["skipped"]]) == ([], ["needs_login"])
        return
    written = {"version": 1, "sig": record["sig"], "addresses": [{"org_id": ORG, "epoch": 1, "sealed": address}]}
    assert puts == [(record_id, written)]


def _window_use(tokens: int, measured: Json | None, estimated: float | None) -> Json:
    span = {"since": "2026-12-03T06:00:00.000Z", "until": "2026-12-03T09:30:00.000Z"}
    share = 0.5 if tokens else 0.0
    return {**span, "measured": measured, "requests": 1 if tokens else 0, "tokens": tokens, "sessions": 1 if tokens
            else 0, "token_share": share, "estimated_percent": estimated}  # fmt: skip


def _sealed_for(tool: Tool, org: str, record: str, email: str, *, epoch: int | None = None) -> Json:
    """The hub's `address` of a row: `email` sealed for `org` with its member key, as a writer stores it."""
    opened = Account.open(Home.from_env(tool.env))
    try:
        current = opened.org_log(org).state.epoch(LOG_ORG, org)
        key = opened.keys(org)[(LOG_ORG, org, current)]
    finally:
        opened.close()
    text = seal_address(key, org_id=org, epoch=current, record_id=record, email=email)
    return {"sealed": {"org_id": org, "epoch": current if epoch is None else epoch, "sealed": text}}


def _shared_row(
    record: str,
    reading: Json | None,
    *,
    pool: bool,
    mine: int = 0,
    org: str = ORG,
    owner: str | None = None,
    address: Json | None = None,
    provider: str | None = None,
) -> Json:
    measured = None if reading is None else {"used_percent": 40.0, "resets_at": "2026-12-03T11:00:00.000Z",
                                             "fetched_at": "2026-12-03T09:00:00.000Z"}  # fmt: skip
    task = {"task_id": uuid7(), "org_id": org, "sessions": [uuid7()], "last_used_at": "2026-12-03T09:25:00.000Z"}
    return {
        "id": record,
        "via": {"pool": pool, "orgs": [] if pool else [org]},
        **({} if owner is None else {"owner_id": owner}),
        # an older hub names no provider
        **({} if provider is None else {"provider": provider}),
        "reading": reading,
        "state": None if reading is None else {"usable": True, "binding": "seven_day", "release": None},
        "fable_state": None if reading is None else {"usable": True, "binding": "seven_day", "release": None},
        "mine": {
            "five_hour": _window_use(mine, measured, None if measured is None else 20.0 if mine else 0.0),
            "week": _window_use(mine, None, None),
        },
        "tasks": [task] if mine else [],
        # an older hub sends no address: the row is named by its ID
        **({} if address is None else {"address": address}),
    }


def _entries(listed: Json) -> list[Json]:
    """Every subscription of another owner of `list`, out of its groups."""
    return [entry for group in listed["shared"] for entry in group["subscriptions"]]


def _ids(listed: Json) -> list[tuple[str | None, list[str]]]:
    """The groups of `shared` of `list`: per group its organization and the IDs of its subscriptions in order."""
    return [(group["org_id"], [item["id"] for item in group["subscriptions"]]) for group in listed["shared"]]


def test_list_shows_the_subscriptions_of_other_owners_apart(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path
) -> None:
    """ADR-703, ADR-754: the subscriptions of other owners the user's sessions may use, under `shared`, grouped by the
    organization they are usable through (by organization ID, the operator's pool last), most room first in each group
    - named by their address, with their reading (no device), the user's use and tasks; an organization share names its
    owner by ID, the pool names nobody."""
    hub.anchor_user(account)
    acme, beta = team(tool, "Acme"), team(tool, "Beta")
    bob, _bob_tool = paired(hub, tmp_path, "Bob")
    code, admitted = tool.run("org", "admit", "--org", acme, "--user", bob.id, "--name", "Bob")
    assert code == 0, admitted
    stranger = uuid7()  # named by no organization of the user
    own = add(hub, account.id, sealed(hub, account, body(name="Team")), reading(10.0))
    pooled, org_share, unread, both, elsewhere = uuid7(), uuid7(), uuid7(), uuid7(), uuid7()
    measured = {key: value for key, value in reading(70.0).items() if key != "device_id"}
    roomy = {**measured, "windows": [{**measured["windows"][0], "used_percent": 20.0}]}

    def named(org: str, record: str, name: str) -> Json:
        return _sealed_for(tool, org, record, f"{name}@example.com")

    state_of(hub).shared = [
        _shared_row(pooled, measured, pool=True, mine=4000, address=named(acme, pooled, "pool")),
        _shared_row(org_share, roomy, pool=False, org=acme, owner=bob.id, address=named(acme, org_share, "share")),
        _shared_row(unread, None, pool=False, org=acme, owner=bob.id, address=named(acme, unread, "unread")),
        # usable through both organizations: listed once, under the first by ID, its use names both
        {
            **_shared_row(
                both,
                measured,
                pool=False,
                org=acme,
                owner=bob.id,
                address=named(acme, both, "both"),
            ),
            "via": {"pool": True, "orgs": [beta, acme]},
        },
        _shared_row(elsewhere, None, pool=False, org=beta, owner=stranger, address=named(beta, elsewhere, "beta")),
    ]
    code, listed = tool.run("subscriptions", "list")
    assert code == 0, listed
    assert [item["id"] for item in listed["subscriptions"]] == [own]
    assert _ids(listed) == [(acme, [org_share, both, unread]), (beta, [elsewhere]), (None, [pooled])]
    assert [group["org"] for group in listed["shared"]] == ["Acme", "Beta", None]
    (first, middle, third), (other,), (second,) = (group["subscriptions"] for group in listed["shared"])
    # never an owner's member name (owner order of 2026-12-23): the owner's ID and the title - the address the hub
    # returns with the row opened with the organization's member key
    assert (first["owner_id"], "owner" in first) == (bob.id, False)
    assert [entry["title"] for entry in (first, middle, third)] == [
        "share@example.com",
        "both@example.com",
        "unread@example.com",
    ]
    assert middle["use"] == {"pool": True, "orgs": [beta, acme]}
    # the operator's pool names nobody but its account's address
    assert (other["owner_id"], other["title"]) == (stranger, "beta@example.com")
    assert (second["owner_id"], second["title"]) == (None, "pool@example.com")
    # the sealed address is opened, never shown
    assert ("sealed" in str(listed), "label" in second, second["use"]) == (False, False, {"pool": True, "orgs": []})
    assert (second["week_percent"], second["state"]["usable"], "device_id" in second) == (70.0, True, False)
    assert (second["mine"]["five_hour"]["tokens"], second["mine"]["five_hour"]["estimated_percent"]) == (4000, 20.0)
    assert (len(second["tasks"]), second["tasks_truncated"]) == (1, False)
    # an older hub sends no `tasks_truncated`
    assert (third["measured_at"], third["state"], third["tasks"], third["tasks_truncated"]) == (None, None, [], False)
    assert (first["email"], {"name", "note"} & set(first)) == ("share@example.com", set())
    # the hub's bound of sessions cut the tasks (ADR-086 section 2): said per subscription
    state_of(hub).shared = [{**_shared_row(pooled, None, pool=True), "tasks_truncated": True}]
    assert tool.run("subscriptions", "list")[1]["shared"][0]["subscriptions"][0]["tasks_truncated"] is True
    # an older hub names no owner and no address: the groups stay, nobody is named, the subscription by its ID
    state_of(hub).shared = [_shared_row(org_share, roomy, pool=False, org=acme), _shared_row(pooled, None, pool=True)]
    older = tool.run("subscriptions", "list")[1]
    assert _ids(older) == [(acme, [org_share]), (None, [pooled])]
    assert [(e["owner_id"], e["title"], "email" in e) for e in _entries(older)[:1]] == [(None, org_share, False)]
    # only shared ones: no own record is opened
    del state_of(hub).records[own]
    assert _ids(tool.run("subscriptions", "list")[1]) == [(acme, [org_share]), (None, [pooled])]
    assert "shared_truncated" not in listed  # the hub cuts none (ADR-788 section 2 l)
    # an older hub sends none
    state_of(hub).shared = None
    assert tool.run("subscriptions", "list")[1]["shared"] == []
    # an older hub's `shared_truncated` is not read: the list is the hub's `shared`, whatever it says
    state_of(hub).raw_list = {"subscriptions": [], "shared": [], "shared_truncated": True}
    found = tool.run("subscriptions", "list")[1]
    assert (found["subscriptions"], found["shared"], "shared_truncated" in found) == ([], [], False)
    broken: Json
    row = _shared_row(pooled, None, pool=True)
    for broken in (
        {"subscriptions": [], "shared": {}},
        {"subscriptions": [], "shared": [{"id": pooled}]},
        {"subscriptions": [], "shared": [{**row, "tasks_truncated": "no"}]},
        {"subscriptions": [], "shared": [{**row, "provider": 7}]},
        {"subscriptions": [], "shared": [{**row, "via": {"pool": "yes", "orgs": []}}]},
        {"subscriptions": [], "shared": [{**row, "via": {"pool": True, "orgs": "all"}}]},
        {"subscriptions": [], "shared": [{**row, "via": {"pool": True, "orgs": [7]}}]},
        # an owner only beside an organization, and only as an ID
        {"subscriptions": [], "shared": [{**row, "owner_id": bob.id}]},
        {"subscriptions": [], "shared": [{**_shared_row(org_share, None, pool=False, org=acme), "owner_id": 7}]},
    ):
        state_of(hub).raw_list = broken
        assert tool.run("subscriptions", "list")[1]["reason"] == "response_invalid"


def test_list_names_the_provider_of_every_subscription_and_counts_them(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-1882 as amended on 2026-12-27: `provider` of every entry as the hub names it, own and shared, and
    `providers` counts exactly the entries beside it, so "how many ChatGPT subscriptions" needs one command."""
    hub.anchor_user(account)
    acme, beta = team(tool, "Acme"), team(tool, "Beta")
    owner = uuid7()  # another person, whose records the user cannot open
    add(hub, account.id, sealed(hub, account, body(name="Team")), reading(10.0))
    second = uuid7()
    pooled = _shared_row(uuid7(), None, pool=True, provider="claude")
    state_of(hub).shared = [
        _shared_row(second, None, pool=False, org=acme, owner=acme, provider="openai"),
        _shared_row(uuid7(), None, pool=False, org=acme, owner=acme, provider="claude"),
        _shared_row(uuid7(), None, pool=False, org=acme, owner=owner, provider="claude"),
        _shared_row(uuid7(), None, pool=False, org=beta, owner=owner, provider="claude"),
        pooled,
    ]
    code, listed = tool.run("subscriptions", "list")
    assert code == 0, listed
    assert ([item["provider"] for item in listed["subscriptions"]], listed["providers"]) == (["claude"], {"claude": 1})
    assert [(group["org_id"], group["providers"]) for group in listed["shared"]] == [
        (acme, {"claude": 2, "openai": 1}),
        (beta, {"claude": 1}),
        (None, {"claude": 1}),
    ]
    assert [item["id"] for item in _entries(listed) if item["provider"] == "openai"] == [second]
    for group in listed["shared"]:
        assert sum(group["providers"].values()) == len(group["subscriptions"])
    # the counts of `summary` are another set, which the answer says
    assert "`providers` counts exactly the entries listed beside it" in listed["summary_counts"]
    # an older hub names none: an own record is the first program's, a shared one of either is not known
    state_of(hub).shared = [_shared_row(uuid7(), None, pool=False, org=acme, owner=acme)]
    older = tool.run("subscriptions", "list")[1]
    assert ([item["provider"] for item in _entries(older)], older["shared"][0]["providers"]) == ([None], {"unknown": 1})
    assert older["providers"] == {"claude": 1}


GPT = {"token": "pasted-token", "refresh_token": "r", "kind": "oauth_login", "email": "gpt@example.com"}
"""The user's own login of the second provider."""


def _held(hub: HubFake, user: User) -> Json:
    """The user's own login of the second provider as the hub holds it, opened."""
    record = hub.credentials[(user.id, PROGRAM_KIND)]["record"]
    author = record["header"]["author"]
    key = user.identity.sig_public() if author == user.id else hub.agents[author].sig
    return cast(Json, parse_json(open_credential(user.cred_keys[1], record, key)))


@pytest.mark.parametrize("form", onelist.FORMS)
def test_list_holds_the_own_subscriptions_of_both_providers_with_the_same_fields(
    tool: Tool, hub: HubFake, account: User, form: str
) -> None:
    """PR-3381: the own login of the second provider stands in the one list, opened and titled like every other one,
    also at a hub that lists it apart; such a hub names no reading of it there."""
    state_of(hub).older = form == "older-hub"
    first = add(hub, account.id, sealed(hub, account, body(name="Team")), reading(10.0))
    other = second(hub, account, {**GPT, "name": "Seat", "note": "n"}, reading=reading(5.0))
    code, listed = tool.run("subscriptions", "list")
    assert code == 0, listed
    assert listed["providers"] == {"claude": 1, "openai": 1}
    rows = {item["id"]: item for item in listed["subscriptions"]}
    assert set(rows) == {first, other}
    if form == "one-list":
        # a stored address adds its reason; every other field is every row's
        assert rows[other]["week_percent"] == 5.0
        assert set(rows[other]) == {*rows[first], "address_fallback"}
    shown = {name: rows[other][name] for name in ("provider", "name", "status", "note", "email", "title", "mailbox")}
    assert shown == {
        "provider": "openai",
        "name": "Seat",
        "status": "logged_in",
        "note": "n",
        "email": "gpt@example.com",
        "title": "gpt@example.com",
        "mailbox": None,
    }
    assert (rows[other]["own_sessions"], rows[other]["address_fallback"]) == (True, "token_unreadable")
    assert "pasted-token" not in json.dumps(listed)
    # a refused login names the command that logs it in, and the hub's need where it names one
    need = {"cause": "provider_refused", "blocker": "manual", "since": now_ms_text()}
    second(hub, account, {"relogin": "renewal_refused", "email": "gpt@example.com"}, record_id=other)
    state_of(hub).needs[other] = need
    [row] = [item for item in tool.run("subscriptions", "list")[1]["subscriptions"] if item["id"] == other]
    assert (row["status"], row["next"]) == (
        "login_needed" if form == "one-list" else "relogin",
        f"agent-platform subscriptions login --id {other}",
    )
    # one that does not open says so
    hub.credentials[(account.id, PROGRAM_KIND)]["record"]["ct"] = "AAAA"
    [row] = [item for item in tool.run("subscriptions", "list")[1]["subscriptions"] if item["id"] == other]
    assert (row["status"], row["title"]) == ("unverifiable", other)


def _figures(record_id: str, need: Json | None) -> Json:
    """An older hub's figures with what the own login of the second provider needs."""
    row = {"key": record_id, "source": "program", "provider": "openai", "program": {"need": need}}
    return {"at": now_ms_text(), "general": {"subscriptions": [row]}, "fable": None}


@pytest.mark.parametrize("kind", [KIND, PROGRAM_KIND])
@pytest.mark.parametrize("form", onelist.FORMS)
def test_a_refused_login_of_either_provider_asks_for_a_login(
    tool: Tool, hub: HubFake, account: User, *, form: str, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub's need shows whatever the provider; an older hub names the second one's in its figures alone, which it
    may first order."""
    monkeypatch.setattr(subsummary, "SLEEP", lambda _seconds: None)
    found = state_of(hub)
    found.older = form == "older-hub"
    first = kind == KIND
    rid = add(hub, account.id, sealed(hub, account, body(name="Team"))) if first else second(hub, account, GPT)
    need = {"cause": "provider_refused", "blocker": "manual", "since": now_ms_text()}
    found.needs[rid] = need
    apart = found.older and kind == PROGRAM_KIND
    if apart:
        found.summary = _figures(rid, need)
        found.summary_orders = [{"id": "o1"}]
    reader = Account.open(Home.from_env(tool.env))
    [entry] = subscriptions.overview(reader, needs=True)["subscriptions"]
    assert (entry["status"], entry["since"]) == ("login_needed", need["since"])
    assert entry["need"] == {"cause": "provider_refused", "blocker": "manual"}
    assert entry["next"] == f"agent-platform subscriptions login --id {rid}"
    assert found.summary_queries == ([{}, {"order": "o1"}] if apart else [])


def test_a_need_that_cannot_be_read_is_no_verdict(tool: Tool, hub: HubFake, account: User) -> None:
    """At an older hub whose figures do not come the login is never shown as logged in; a logged-out one needs no
    word."""
    state_of(hub).older = True
    rid = second(hub, account, GPT)
    state_of(hub).summary = {"general": None, "fable": None}
    reader = Account.open(Home.from_env(tool.env))
    [entry] = subscriptions.overview(reader, needs=True)["subscriptions"]
    assert (entry["status"], entry["code"], entry["email"]) == ("unchecked", "response_invalid", "gpt@example.com")
    assert "next" not in entry
    second(hub, account, {"relogin": "logged_out", "email": "gpt@example.com"}, record_id=rid)
    [entry] = subscriptions.overview(reader, needs=True)["subscriptions"]
    assert (entry["status"], "code" in entry) == ("not_logged_in", False)


@pytest.mark.parametrize("failure", ["malformed", "refused", "never-made"])
@pytest.mark.parametrize("token", [True, False], ids=["with-token", "logged-out"])
def test_the_list_comes_back_whole_while_an_older_hubs_figures_fail(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, *, failure: str, token: bool
) -> None:
    """`subscriptions list` to its end, with figures that fail on every request: both logins are listed, the second
    provider's without a verdict, and the figures are waited for once."""
    clock = [0.0]
    monkeypatch.setattr(subsummary, "SLEEP", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    monkeypatch.setattr(subsummary, "ELAPSED", lambda: clock[0])
    found = state_of(hub)
    found.older = True
    first = add(hub, account.id, sealed(hub, account, body(name="Team")))
    other = second(hub, account, GPT if token else {"relogin": "logged_out", "email": "gpt@example.com"})
    asked: list[Json] = []

    def fails(_body: Any, request: Any) -> tuple[int, Any]:
        if request.query.get("list") == "one":
            return 400, {"error": "request_invalid"}
        asked.append(dict(request.query))
        if failure == "refused":
            return 403, {"error": "forbidden"}
        figures: Json = {"at": now_ms_text(), "general": None, "fable": None}
        return 200, {**figures, "order": {"id": "o1"}} if failure == "never-made" else figures

    hub.hooks[("GET", subsummary.ROUTE)] = fails
    code, listed = tool.run("subscriptions", "list")
    assert code == 0, listed
    why = {"malformed": "response_invalid", "refused": "forbidden", "never-made": "summary_waiting"}[failure]
    assert (listed["summary"], listed["summary_code"]) == (None, why)
    assert listed["summary_counts"] == subscriptions.SUMMARY_COUNTS
    assert listed["providers"] == {"claude": 1, "openai": 1}
    rows = {item["id"]: (item["status"], item.get("code")) for item in listed["subscriptions"]}
    assert rows == {first: ("logged_in", None), other: ("unchecked", why) if token else ("not_logged_in", None)}
    # the figures were ordered once, not a second time for the lines of the summary
    assert asked.count({}) == 1
    assert clock[0] < subsummary.ORDER_SECONDS + 1


def test_only_a_command_that_shows_the_need_waits_for_the_figures(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An older hub makes its figures slowly: `list` waits for them, whoever takes only names, addresses or mailboxes
    from the list does not ask for them."""
    pauses: list[float] = []
    monkeypatch.setattr(subsummary, "SLEEP", pauses.append)
    found = state_of(hub)
    found.older = True
    rid = second(hub, account, GPT)
    found.summary = _figures(rid, None)
    found.summary_orders = [{"id": "o1"}, {"id": "o1"}]
    reader = Account.open(Home.from_env(tool.env))
    versions: dict[str, tuple[int, str]] = {}
    [entry] = subscriptions.overview(reader, named=False, versions=versions)["subscriptions"]
    assert (entry["email"], set(versions)) == ("gpt@example.com", {rid})
    assert subscriptions.OwnNames(reader).get(rid)["email"] == "gpt@example.com"
    assert (found.summary_queries, pauses) == ([], [])
    [entry] = subscriptions.overview(reader, needs=True)["subscriptions"]
    assert entry["status"] == "logged_in"
    assert found.summary_queries == [{}, {"order": "o1"}, {"order": "o1"}]
    assert len(pauses) == 2


@pytest.mark.parametrize("form", onelist.FORMS)
def test_the_own_login_of_the_second_provider_is_managed_by_its_id(
    tool: Tool, hub: HubFake, account: User, form: str
) -> None:
    """PR-3381: `rename`, `note`, `logout` and `remove` take the own login of either provider by its ID, also where the
    hub serves it by its kind alone; a login keeps its owner's words."""
    state_of(hub).older = form == "older-hub"
    rid = second(hub, account, GPT)
    named = tool.run("subscriptions", "rename", "--id", rid, "--name", "Seat")[1]
    assert (named["subscription_id"], named["version"]) == (rid, 2)
    tool.run("subscriptions", "note", "--id", rid, "--note", "reviews")
    assert _held(hub, account) == {**GPT, "name": "Seat", "note": "reviews", "own_sessions": True}
    tool.run("subscriptions", "note", "--id", rid, "--clear")
    out = tool.run("subscriptions", "logout", "--id", rid)[1]
    assert (out["status"], out["revoke_at"]) == ("not_logged_in", subscriptions.PROGRAM_REVOKE_AT)
    assert _held(hub, account) == {
        "name": "Seat",
        "relogin": "logged_out",
        "email": "gpt@example.com",
        "own_sessions": True,
    }
    assert state_of(hub).puts == []  # the record a form without an ID means goes by its kind
    # the owner's words are no new login, the logout is none of them; an older hub does not know the field
    changed = [True, False] if form == "older-hub" else [True]
    said = [put.get("same_login", False) for put in state_of(hub).kind_puts]
    assert said == [*changed, *changed, *changed, False]
    # the hub takes the logout for a new login, so it brings the account's address (ADR-1892 section 6e)
    assert ["address" in put for put in state_of(hub).kind_puts] == [*(False for _ in said[1:]), True]
    # whom it serves is written by its ID, the one place that takes the mirror; an older hub takes no such record there
    used = tool.run("subscriptions", "use", "--id", rid, "--pool")[1]
    if form == "older-hub":
        assert (used["error"], used["hub_error"]) == ("hub_refused", "header_invalid")
    else:
        assert (used["version"], used["use"]) == (6, {"pool": True, "orgs": []})
        assert [put["use"] for put in state_of(hub).puts] == [{"pool": True, "orgs": []}]
    removed = tool.run("subscriptions", "remove", "--id", rid)[1]
    if form == "older-hub":
        # it would remove whatever login is there: refused with the way until its update, and nothing is removed
        assert (removed["error"], removed["reason"]) == ("hub_refused", "removal_hub_outdated")
        assert "updated first" in removed["next"]
        assert _held(hub, account)["name"] == "Seat"
        del hub.credentials[(account.id, PROGRAM_KIND)]
    else:
        assert (removed["status"], removed["revoke_at"]) == ("removed", subscriptions.PROGRAM_REVOKE_AT)
    assert (account.id, PROGRAM_KIND) not in hub.credentials
    again = tool.run("subscriptions", "remove", "--id", rid)[1]
    assert (again["status"], "revoke_at" in again) == ("removed", False)


@pytest.mark.parametrize("form", onelist.FORMS)
def test_the_own_login_of_the_second_provider_is_logged_in_again_by_its_id(
    tool: Tool, hub: HubFake, account: User, form: str
) -> None:
    """A login that keeps a word of the record names it by its ID, at a hub of either form."""
    state_of(hub).older = form == "older-hub"
    hub.features = {"multi_agent": True}
    _org, _wg, device = assign_device(tool, hub, account)
    state_of(hub).programs.add(device)
    state_of(hub).own_records.add(device)
    relay(hub).script["program.login"] = [[({**AUTHORIZE, "user_code": "ABCD-1234"}, False)]]
    rid = second(hub, account, GPT)
    code, started = tool.run("subscriptions", "login", "--id", rid, "--wait", "5")
    assert code == 0, started
    assert (started["subscription_id"], started["step"]) == (rid, "authorize")
    assert opened(hub, started["request_id"]) == {"kind": PROGRAM_KIND, "subscription_id": rid}
    assert tool.run("subscriptions", "login", "--id", rid, "--automatic")[1]["reason"] == "program_options"


def test_the_re_seal_after_a_rotation_takes_every_login_of_either_provider(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`resign_replaced` seals every record of a replaced agent again by its own kind (PR-3381)."""
    records = [
        sealed(hub, account, body(name="Own")),
        _sealed_as(account.id, PROGRAM_KIND, GPT, account.cred_keys[1], account),
    ]
    ids = [add(hub, account.id, record) for record in records]
    opened = Account.open(Home.from_env(tool.env))
    changed: list[str] = []
    real = subscriptions.open_own

    def replaced(found: Account, record_id: str, *args: Any, **options: Any) -> Any:
        real(found, record_id, *args, **options)  # opens as its own kind
        raise subscriptions.Unverifiable("author_not_writer")

    def change(_account: Account, record_id: str, edit: Any, _resigner: Any, *, program_edit: Any) -> Json:
        assert edit is program_edit
        edit({})
        changed.append(record_id)
        return {}

    monkeypatch.setattr(subscriptions, "open_own", replaced)
    monkeypatch.setattr(subscriptions, "change", change)
    try:
        assert subscriptions.resign_replaced(opened, Resigner(opened)) == 2
    finally:
        opened.close()
    assert sorted(changed) == sorted(ids)


def test_the_help_of_a_list_of_both_programs_names_both() -> None:
    """The group and `list` hold subscriptions of both agent programs, so neither says "Claude" alone."""

    def commands(parser: Any) -> Any:
        return next(found for found in parser._actions if isinstance(getattr(found, "choices", None), dict))

    top = commands(cli.build_parser())
    listed = commands(top.choices["subscriptions"])
    texts = {found.dest: found.help for group in (top, listed) for found in group._choices_actions}
    for text in (texts["subscriptions"], texts["list"]):
        assert "Claude" in text, text
        assert "ChatGPT" in text, text


def test_the_names_of_shared_subscriptions_are_read_only_for_list_and_never_break_it(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path
) -> None:
    """ADR-754: the callers that use the entries only (`named` false: history, `OwnNames`, the KAS mailboxes) read no
    names; an organization whose names cannot be read leaves its group and owners unnamed, never the rest of the list
    (as the page shows an unknown person)."""
    hub.anchor_user(account)
    acme, beta = team(tool, "Acme"), team(tool, "Beta")
    bob, _bob_tool = paired(hub, tmp_path, "Bob")
    assert tool.run("org", "admit", "--org", acme, "--user", bob.id, "--name", "Bob")[0] == 0
    one, two = uuid7(), uuid7()
    state_of(hub).shared = [
        _shared_row(one, None, pool=False, org=acme, owner=bob.id),
        _shared_row(two, None, pool=False, org=beta, owner=bob.id),
    ]
    opened = Account.open(Home.from_env(tool.env))
    try:
        quiet = subscriptions.overview(opened, named=False)
    finally:
        opened.close()
    assert [(group["org_id"], group["org"]) for group in quiet["shared"]] == [(acme, None), (beta, None)]
    # no addresses read either: no title, never an owner's name
    assert [(entry["owner_id"], "title" in entry, "owner" in entry) for entry in _entries(quiet)] == [
        (bob.id, False, False),
        (bob.id, False, False),
    ]
    # an address sealed under an epoch whose member key the user does not hold and one that does not open with the key
    # name the subscription by its ID alone; an organization whose names cannot be read leaves its group unnamed; the
    # list stands
    foreign = _sealed_for(tool, acme, one, "one@example.com")
    foreign["sealed"]["sealed"] = _sealed_for(tool, acme, two, "two@example.com")["sealed"]["sealed"]
    state_of(hub).shared = [
        _shared_row(one, None, pool=False, org=acme, owner=bob.id, address=foreign),
        _shared_row(
            two,
            None,
            pool=False,
            org=beta,
            owner=bob.id,
            address=_sealed_for(tool, beta, two, "t@example.com", epoch=9),
        ),
    ]
    original = hub.r_events

    def refused(request: Request, body: Any, scope: str) -> tuple[int, Any]:
        return (503, {"error": "unavailable"}) if scope == beta else original(request, body, scope)

    hub.override("r_events", refused)
    code, partly = tool.run("subscriptions", "list")
    hub.restore("r_events")
    assert code == 0, partly
    assert [group["org"] for group in partly["shared"]] == ["Acme", None]
    assert [(entry["title"], "email" in entry) for entry in _entries(partly)] == [(one, False), (two, False)]


def test_the_re_seal_after_a_rotation_leaves_what_it_cannot_open(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-082 section 9.14 (`resign_replaced`; what it re-signs is in `realhub/test_replaced_agent_realhub.py`): a
    record that verifies is not written, also the one the rotation itself sealed, one that does not open with the
    re-signer's rule - a foreign author, a wrong key - or is gone is left as it is; other failures are the caller's."""
    hub.credentials[(account.id, KIND)] = {"record": sealed(hub, account, body()), "version": 1}
    add(hub, account.id, sealed(hub, account, body(name="Own")))
    add(hub, account.id, sealed(hub, account, body(), author=uuid7()))
    add(hub, account.id, sealed(hub, account, body(), key=b"w" * 32))
    listed = tool.run("subscriptions", "list")[1]["subscriptions"]
    # a foreign author: unverifiable, no repair named (the rotation does not re-sign it)
    assert [item.get("next") for item in listed if item.get("code") == "author_not_writer"] == [None]
    opened = Account.open(Home.from_env(tool.env))
    try:
        assert subscriptions.resign_replaced(opened, Resigner(opened)) == 0
        assert state_of(hub).puts == []
        meta = {"primary": False, "owner_id": account.id, "version": 1, "epoch": 1, "reading": None}
        stamp = {"created_at": now_ms_text(), "updated_at": now_ms_text()}
        state_of(hub).raw_list = {"subscriptions": [{"id": uuid7(), **meta, **stamp}]}
        assert subscriptions.resign_replaced(opened, Resigner(opened)) == 0  # gone between the list and its read
        state_of(hub).raw_list = None
        # a record the rule re-signs (the stub stands for a replaced agent's key) that the hub refuses to store: the
        # step fails and runs again, never "left"
        monkeypatch.setattr(Resigner, "key", lambda _self, _author, _ts, _epoch: account.identity.sig_public())
        state_of(hub).refuse_put = True
        with pytest.raises(PlatformError) as refused:
            subscriptions.resign_replaced(opened, Resigner(opened))
        assert refused.value.fields["hub_error"] == "forbidden"

        def unreachable(*_args: object) -> object:
            raise PlatformError("hub_unreachable")

        monkeypatch.setattr(subscriptions, "fetch", unreachable)
        with pytest.raises(PlatformError, match="hub_unreachable"):
            subscriptions.resign_replaced(opened, Resigner(opened))
    finally:
        opened.close()


LOGGED_OUT: dict[str, tuple[Json, str]] = {
    KIND: (
        {"email": "team@example.com", "kind": "setup_token", "name": "New", "own_sessions": False},
        "https://claude.ai/settings",
    ),
    PROGRAM_KIND: (
        {"email": "team@example.com", "relogin": "logged_out", "name": "New", "own_sessions": True},
        subscriptions.PROGRAM_REVOKE_AT,
    ),
}
"""What a logged-out subscription of each program keeps, and the page that ends its login. A record that had a name and
said nothing about the own sessions served them only at the second provider (`subscriptions.serves_own`)."""


def login_of(kind: str, **extra: Any) -> Json:
    """The body of a subscription of either program."""
    found = body(**extra)
    if kind == PROGRAM_KIND:
        del found["kind"]
    return found


@pytest.mark.parametrize("kind", KINDS)
def test_rename_note_logout_and_remove_seal_the_record_again(
    tool: Tool, hub: HubFake, account: User, kind: str
) -> None:
    kept, page = LOGGED_OUT[kind]
    record_id = add(hub, account.id, sealed(hub, account, login_of(kind, name="Old", note="n"), kind=kind))
    assert tool.run("subscriptions", "rename", "--id", record_id, "--name", "New")[1]["version"] == 2
    assert stored(hub, account, record_id)["name"] == "New"
    tool.run("subscriptions", "note", "--id", record_id, "--note", "for the review org")
    assert stored(hub, account, record_id)["note"] == "for the review org"
    tool.run("subscriptions", "note", "--id", record_id, "--clear")
    assert "note" not in stored(hub, account, record_id)
    state_of(hub).conflicts = 1
    logged_out = tool.run("subscriptions", "logout", "--id", record_id)[1]
    assert (logged_out["status"], logged_out["revoke_at"]) == ("not_logged_in", page)
    assert stored(hub, account, record_id) == kept
    state_of(hub).conflicts = 2
    assert tool.run("subscriptions", "rename", "--id", record_id, "--name", "X")[1]["hub_error"] == "version_conflict"
    for argv in (
        ("note", "--id", record_id),
        ("note", "--id", record_id, "--note", "a", "--clear"),
        ("rename", "--id", record_id, "--name", ""),
    ):
        assert tool.run("subscriptions", *argv)[1]["error"] == "invalid_argument", argv
    # the one a form without an ID means is managed by its ID like every other
    serving = unnamed(hub, account, login_of(kind), kind)
    assert tool.run("subscriptions", "logout", "--id", serving)[1]["version"] == 2
    ended = {name: value for name, value in kept.items() if name != "name"}
    assert stored_unnamed(hub, account, kind) == {**ended, "own_sessions": True}
    assert tool.run("subscriptions", "logout", "--id", uuid7())[1]["error"] == "not_found"
    broken = add(hub, account.id, sealed(hub, account, login_of(kind), key=b"w" * 32, kind=kind))
    assert tool.run("subscriptions", "rename", "--id", broken, "--name", "x")[1]["reason"] == "decrypt_failed"
    state_of(hub).puts.clear()
    other = add(hub, account.id, sealed(hub, account, login_of(kind), kind=kind))
    state_of(hub).records[other]["owner_id"] = "nobody"
    assert tool.run("subscriptions", "rename", "--id", other, "--name", "x")[1]["error"] == "not_found"
    removed = tool.run("subscriptions", "remove", "--id", record_id)[1]
    assert (removed["status"], removed["revoke_at"]) == ("removed", page)
    assert record_id not in state_of(hub).records
    assert tool.run("subscriptions", "remove", "--id", record_id)[1]["status"] == "removed"
    state_of(hub).refuse_delete = True
    assert tool.run("subscriptions", "remove", "--id", broken)[1]["hub_error"] == "forbidden"


@pytest.mark.parametrize("kind", KINDS)
def test_use_seals_the_choice_and_sends_its_mirror(tool: Tool, hub: HubFake, account: User, kind: str) -> None:
    record_id = add(hub, account.id, sealed(hub, account, login_of(kind, name="Team"), kind=kind))
    other = "01930001-0000-7000-8000-0000000000bb"
    done = tool.run("subscriptions", "use", "--id", record_id, "--org", ORG, "--org", other, "--org", ORG)[1]
    assert done["use"] == {"pool": False, "orgs": sorted([ORG, other])}
    assert stored(hub, account, record_id)["use"] == {"pool": False, "orgs": sorted([ORG, other])}
    assert state_of(hub).puts[-1]["use"] == {"pool": False, "orgs": sorted([ORG, other])}
    tool.run("subscriptions", "use", "--id", record_id, "--pool")
    assert stored(hub, account, record_id)["use"] == {"pool": True, "orgs": []}
    tool.run("subscriptions", "rename", "--id", record_id, "--name", "Kept")
    assert state_of(hub).puts[-1]["use"] == {"pool": True, "orgs": []}  # every write sends the mirror it sealed
    tool.run("subscriptions", "use", "--id", record_id, "--measure")
    assert stored(hub, account, record_id)["use"] == {"pool": False, "orgs": []}
    assert state_of(hub).puts[-1]["use"] == {"pool": False, "orgs": []}
    tool.run("subscriptions", "use", "--id", record_id, "--org", ORG)
    tool.run("subscriptions", "logout", "--id", record_id)  # a login's end changes nobody's use
    assert stored(hub, account, record_id)["use"] == {"pool": False, "orgs": [ORG]}
    assert state_of(hub).puts[-1]["use"] == {"pool": False, "orgs": [ORG]}
    for argv in (("--measure", "--pool"), ()):
        assert tool.run("subscriptions", "use", "--id", record_id, *argv)[1]["reason"] == "use", argv


@pytest.mark.parametrize("kind", KINDS)
def test_a_subscription_serves_the_own_sessions_as_its_owner_chooses(
    tool: Tool, hub: HubFake, account: User, kind: str
) -> None:
    """`use --own` seals the consent (`own_sessions`) and sends its mirror (`use.own`), beside or without a sharing;
    every other write leaves it as it is and sends none. Several subscriptions serve the own sessions side by side."""
    record_id = add(hub, account.id, sealed(hub, account, login_of(kind, name="Team"), kind=kind))
    other = unnamed(hub, account, login_of(kind), kind)
    done = tool.run("subscriptions", "use", "--id", record_id, "--own")[1]
    assert (done["version"], done["own_sessions"], done["use"]) == (2, True, {"pool": False, "orgs": []})
    assert stored(hub, account, record_id)["own_sessions"] is True
    assert state_of(hub).puts[-1]["use"] == {"pool": False, "orgs": [], "own": True}
    listed = {item["id"]: item["own_sessions"] for item in tool.run("subscriptions", "list")[1]["subscriptions"]}
    assert listed == {record_id: True, other: True}
    shared = tool.run("subscriptions", "use", "--id", record_id, "--org", ORG)[1]
    assert ("own_sessions" in shared, stored(hub, account, record_id)["own_sessions"]) == (False, True)
    assert state_of(hub).puts[-1]["use"] == {"pool": False, "orgs": [ORG]}
    ended = tool.run("subscriptions", "use", "--id", record_id, "--no-own", "--pool")[1]
    assert (ended["own_sessions"], ended["use"]) == (False, {"pool": True, "orgs": []})
    assert (stored(hub, account, record_id)["own_sessions"], state_of(hub).puts[-1]["use"]["own"]) == (False, False)
    # the one a form without an ID means ends its use as well and stays a subscription like the others
    assert tool.run("subscriptions", "use", "--id", other, "--no-own")[1]["version"] == 2
    assert stored(hub, account, other)["own_sessions"] is False
    listed = {item["id"]: item["own_sessions"] for item in tool.run("subscriptions", "list")[1]["subscriptions"]}
    assert listed == {record_id: False, other: False}


@pytest.mark.parametrize(
    "case",
    [
        # every edit writes down what a body from before the field said by the words it holds: none of them consents
        (("rename", "--name", "Mine"), {}, (True, True)),
        (("note", "--note", "n"), {}, (True, True)),
        (("use", "--pool"), {}, (True, True)),
        (("logout",), {}, (True, True)),
        # one that says it keeps what it says
        (("rename", "--name", "Mine"), {"own_sessions": False}, (False, False)),
        (("note", "--clear"), {"name": "Old", "note": "n", "own_sessions": True}, (True, True)),
        # a name ends the consent of the first provider's alone, a use that of either
        (("rename", "--name", "Mine"), {"name": "Old"}, (False, True)),
        (("note", "--clear"), {"note": "n"}, (False, True)),
        (("rename", "--name", "Mine"), {"use": {"pool": False, "orgs": []}}, (False, False)),
    ],
)
@pytest.mark.parametrize("kind", KINDS)
def test_an_edit_keeps_the_consent_to_the_own_sessions(
    tool: Tool, hub: HubFake, account: User, *, kind: str, case: tuple[tuple[str, ...], Json, tuple[bool, bool]]
) -> None:
    argv, content, consent = case
    record_id = unnamed(hub, account, login_of(kind, **content), kind)
    code, done = tool.run("subscriptions", argv[0], "--id", record_id, *argv[1:])
    assert (code, done.get("version")) == (0, 2), done
    assert stored_unnamed(hub, account, kind)["own_sessions"] is consent[KINDS.index(kind)]
    # the hub keeps the use as it is
    [written] = [*state_of(hub).puts, *state_of(hub).kind_puts]
    assert "own" not in written.get("use", {})


@pytest.mark.parametrize("kind", KINDS)
def test_an_older_hub_names_no_use_for_the_own_sessions(tool: Tool, hub: HubFake, account: User, kind: str) -> None:
    """There the record its `primary` marks serves them; it takes no choice and nothing is written."""
    state_of(hub).knows_own_use = False
    record_id = add(hub, account.id, sealed(hub, account, login_of(kind, name="Team"), kind=kind))
    serving = unnamed(hub, account, login_of(kind), kind)
    listed = {item["id"]: item["own_sessions"] for item in tool.run("subscriptions", "list")[1]["subscriptions"]}
    assert listed == {record_id: False, serving: True}
    refused = tool.run("subscriptions", "use", "--id", record_id, "--own")[1]
    assert (refused["error"], refused["hub_error"]) == ("hub_refused", "request_invalid")
    assert "own_sessions" not in stored(hub, account, record_id)
    assert tool.run("subscriptions", "rename", "--id", record_id, "--name", "New")[1]["version"] == 2


def test_the_own_sessions_follow_the_login_of_a_new_subscription(tool: Tool, hub: HubFake, account: User) -> None:
    """`add --own`: no record exists before its login completed (ADR-1892 section 6e), so the consent follows the login
    as the use does. While the login runs, and when that write failed, `then` names the command that sets it."""
    assign_device(tool, hub, account)
    argv = ("subscriptions", "add", "--name", "Mine", "--wait", "5")
    relay(hub).script["claude.login"] = [
        [(AUTHORIZE, False)],
        [(completes(hub, account), True)],
        [(completes(hub, account), True)],
        [(completes(hub, account), True)],
    ]
    code, running = tool.run(*argv, "--own")
    assert (code, running["step"], "own_sessions" in running) == (0, "authorize", False), running
    record_id = running["subscription_id"]
    assert running["then"] == f"once the login is done: agent-platform subscriptions use --id {record_id} --own"
    assert opened(hub, running["request_id"]) == {"mode": "manual", "subscription_id": record_id, "name": "Mine"}
    assert (state_of(hub).records, state_of(hub).puts) == ({}, [])
    code, done = tool.run(*argv, "--own")
    assert (code, done["step"], done["own_sessions"], "then" in done) == (0, "done", True, False), done
    kept = stored(hub, account, done["subscription_id"])
    assert (kept["name"], kept["own_sessions"], "use" in kept) == ("Mine", True, False)
    [put] = state_of(hub).puts
    assert (put["expected_version"], put["use"]) == (1, {"pool": False, "orgs": [], "own": True})
    # an older hub refuses the use: the subscription is logged in all the same
    state_of(hub).knows_own_use = False
    code, refused = tool.run(*argv, "--own")
    assert (code, refused["step"], refused["use_failed"]["hub_error"]) == (0, "done", "request_invalid"), refused
    assert refused["then"] == f"agent-platform subscriptions use --id {refused['subscription_id']} --own"
    # without the wish the device's word stays, and nothing is written after its login
    writes = len(state_of(hub).puts)
    code, plain = tool.run(*argv)
    assert (code, plain["step"], {"own_sessions", "then"} & set(plain)) == (0, "done", set()), plain
    assert len(state_of(hub).puts) == writes


def test_the_consent_to_the_own_sessions_belongs_to_a_person(tool: Tool, hub: HubFake, account: User) -> None:
    """An organization has no own sessions, and the login of the second program takes no option of the first one's."""
    for argv, reason in (
        (("--name", "x", "--own", "--for-org", ORG), "own_use"),
        (("--program", "--own", "--for-org", ORG), "program_options"),
    ):
        refused = tool.run("subscriptions", "add", *argv)[1]
        assert (refused["error"], refused["reason"]) == ("invalid_argument", reason), argv
        assert NEXT_FOR_REASON[("invalid_argument", reason)] == refused["next"]
    with pytest.raises(PlatformError) as malformed:
        subscriptions.entry_of({"name": "x", "own": "yes"})
    assert malformed.value.fields["reason"] == "entry"
    assert "own" not in subscriptions.entry_of({"name": "x", "own": False})


def test_a_login_names_its_subscription_except_on_an_older_device(tool: Tool, hub: HubFake, account: User) -> None:
    """The record the forms without an ID mean is logged in by its ID like every other. A device that does not announce
    `model.own_records` would refuse that, so it gets the login without the ID - only while the record holds nothing
    such a login would lose, and never for another record."""
    _org, _wg, device = assign_device(tool, hub, account)
    relay(hub).script["claude.login"] = [[({"step": "done", "email": "x@example.com"}, True)] for _ in range(9)]
    state = state_of(hub)

    def sent(record_id: str, *options: str) -> Json:
        code, done = tool.run("subscriptions", "login", "--id", record_id, *options)
        assert (code, done["subscription_id"]) == (0, record_id), done
        return cast(Json, opened(hub, done["request_id"]))

    plain = unnamed(hub, account, body())
    other = add(hub, account.id, sealed(hub, account, body()))
    assert sent(plain) == {"mode": "manual"}
    assert sent(plain, "--automatic") == {"mode": "automatic"}
    # an address goes only with a login that names its subscription
    assert sent(plain, "--automatic", "--email", "a@example.com")["subscription_id"] == plain
    assert sent(other) == {"mode": "manual", "subscription_id": other}
    state.own_records.add(device)
    assert sent(plain) == {"mode": "manual", "subscription_id": plain}
    state.own_records.clear()
    for words in ({"name": "Mine"}, {"note": "n"}, {"use": {"pool": True, "orgs": []}}, {"own_sessions": True}):
        kept = unnamed(hub, account, body(**words))
        assert sent(kept) == {"mode": "manual", "subscription_id": kept}, words


PROGRAM_LOGIN: Json = {
    "token": "pasted-token",
    "refresh_token": "r",
    "account_id": "acc",
    "kind": "oauth_login",
    "expires_at": "2026-12-26T06:00:00.000Z",
    "email": "kept@example.com",
}


def test_the_own_login_of_the_second_program_is_managed_by_its_id(tool: Tool, hub: HubFake, account: User) -> None:
    """Every subscription is an equal record of both programs: a person's own one of the second program is renamed,
    noted, released, logged out and removed by its ID."""
    record_id = unnamed(hub, account, PROGRAM_LOGIN, PROGRAM_KIND)
    assert tool.run("subscriptions", "rename", "--id", record_id, "--name", "Mine")[1]["version"] == 2
    assert tool.run("subscriptions", "note", "--id", record_id, "--note", "n")[1]["version"] == 3
    words = {"name": "Mine", "note": "n", "own_sessions": True}
    assert stored_unnamed(hub, account, PROGRAM_KIND) == {**PROGRAM_LOGIN, **words}
    assert (state_of(hub).puts, any("use" in put for put in state_of(hub).kind_puts)) == ([], False)
    use = {"pool": False, "orgs": [ORG]}
    used = tool.run("subscriptions", "use", "--id", record_id, "--org", ORG, "--own")[1]
    assert (used["version"], used["use"], used["own_sessions"]) == (4, use, True)
    [put] = state_of(hub).puts  # by its ID, where the hub takes the mirror
    assert put["use"] == {**use, "own": True}
    refused = tool.run("subscriptions", "mailbox", "--id", record_id, "--clear")[1]
    assert (refused["error"], refused["reason"]) == ("invalid_argument", "first_program_only")
    out = tool.run("subscriptions", "logout", "--id", record_id)[1]
    assert (out["status"], out["revoke_at"]) == ("not_logged_in", subscriptions.PROGRAM_REVOKE_AT)
    assert stored_unnamed(hub, account, PROGRAM_KIND) == {
        **words,
        "use": use,
        "relogin": "logged_out",
        "email": "kept@example.com",
    }
    removed = tool.run("subscriptions", "remove", "--id", record_id)[1]
    assert (removed["status"], removed["revoke_at"]) == ("removed", subscriptions.PROGRAM_REVOKE_AT)
    assert (account.id, PROGRAM_KIND) not in hub.credentials


PROGRAM_PLAIN: Json = {name: value for name, value in PROGRAM_LOGIN.items() if name != "email"}
"""A login of the second program that holds nothing a login without its ID would lose."""
ORDINARY = {KIND: body(), PROGRAM_KIND: PROGRAM_PLAIN}
LOSING = [
    *((kind, {name: value}) for kind in KINDS for name, value in (("name", "Mine"), ("note", "n"))),
    *((kind, {"use": {"pool": True, "orgs": []}}) for kind in KINDS),
    *((kind, {"own_sessions": False}) for kind in KINDS),
    (PROGRAM_KIND, {"email": "a@example.com"}),
    (KIND, None),
    (PROGRAM_KIND, None),
]
"""What a record of a kind holds that such a login would lose on an older device; None: the record does not open."""


@pytest.mark.parametrize(("kind", "extra"), LOSING)
def test_a_login_without_an_id_goes_only_to_a_device_that_keeps_the_record(
    tool: Tool, hub: HubFake, account: User, kind: str, extra: Json | None
) -> None:
    """`claude login` and `program login`: an older device writes the record anew. Without a record, and with one that
    holds nothing it would lose, the login goes there as before; a manual login of the first program names its account
    (ADR-1892 section 6e)."""
    hub.features = {"multi_agent": True}
    _org, _wg, device = assign_device(tool, hub, account)
    state = state_of(hub)
    state.programs.add(device)
    request, argv = ("claude.login", "claude") if kind == KIND else ("program.login", "program")
    named = ("--email", "team@example.com") if kind == KIND else ()
    sent: Json = {"mode": "manual", "email": "team@example.com"} if kind == KIND else {"kind": PROGRAM_KIND}
    relay(hub).script[request] = [[({"step": "done"}, True)] for _ in range(4)]

    def logged_in() -> None:
        code, done = tool.run(argv, "login", *named, "--wait", "5")
        assert (code, done["step"]) == (0, "done"), done
        assert opened(hub, done["request_id"]) == sent

    logged_in()
    unnamed(hub, account, ORDINARY[kind], kind)
    logged_in()
    if extra is None:
        record = _sealed_as(account.id, kind, ORDINARY[kind], b"w" * 32, account)
        hub.credentials[(account.id, kind)] = {"record": record, "version": 1}
    else:
        unnamed(hub, account, {**ORDINARY[kind], **extra}, kind)
    seen = len(relay(hub).requests)
    for options in ((), ("--device", device)):
        code, refused = tool.run(argv, "login", *named, "--wait", "5", *options)
        assert (code, refused["error"], refused["reason"]) == (1, "no_device", "device_outdated"), options
    assert len(relay(hub).requests) == seen  # nothing was sent to the device
    state.own_records.add(device)
    logged_in()


def test_a_logout_by_kind_names_the_account_of_its_record(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-1892 section 6e: the hub takes the logout of the login a form without an ID means for a new login. A record
    that names no address brings the stored one, and one whose account nobody names is refused, nothing written."""
    acme = team(tool, "Acme")
    record_id = unnamed(hub, account, PROGRAM_PLAIN, PROGRAM_KIND)
    code, refused = tool.run("subscriptions", "logout", "--id", record_id)
    assert (code, refused["reason"], refused["subscription_id"]) == (1, "address_unknown", record_id)
    assert state_of(hub).kind_puts == []
    kept = _sealed_for(tool, acme, record_id, "holder@example.com")["sealed"]
    state_of(hub).own_addresses = [{"id": record_id, "kind": PROGRAM_KIND, "version": 1, "sealed": [kept], "due": []}]
    code, out = tool.run("subscriptions", "logout", "--id", record_id)
    assert (code, out["status"], out["version"]) == (0, "not_logged_in", 2), out
    [put] = state_of(hub).kind_puts
    assert "same_login" not in put
    assert (acme, "holder@example.com") in [_opened_for(tool, record_id, item) for item in put["addresses"]]


def test_the_device_that_keeps_the_record_is_the_preferred_one_else_the_next_online() -> None:
    def row(device: str, *features: str, online: bool = True) -> Json:
        return {"device_id": device, "online": online, "can": ["subscription_login"], "features": list(features)}

    own, purpose = subscriptions.OWN_RECORDS, "subscription_login"
    rows = [row("a"), row("b", own, online=False), row("c", own), row("d", own)]
    kept, chosen = devicereq._announcing(rows, "a", purpose, own)
    assert (chosen, [item["can"] for item in kept]) == ("c", [[], [purpose], [purpose], [purpose]])
    assert devicereq._announcing(rows, "d", purpose, own)[1] == "d"
    assert rows[0]["can"] == [purpose]  # the hub's answer stays as it is
    kept, chosen = devicereq._announcing(rows[:2], "a", purpose, own)
    assert chosen is None
    assert devicereq.serving_reason(kept, purpose, None, None, serves=False) == "device_offline"


@pytest.mark.parametrize("lost", [False, True])
def test_the_own_login_of_the_second_program_names_its_record_to_a_device_that_takes_it(
    tool: Tool, hub: HubFake, account: User, lost: bool
) -> None:
    """`subscriptions login --id`: an older device refuses the ID of a person's record, so it gets the login without it,
    and only while nothing is lost."""
    hub.features = {"multi_agent": True}
    _org, _wg, device = assign_device(tool, hub, account)
    state = state_of(hub)
    state.programs.add(device)
    relay(hub).script["program.login"] = [[({"step": "done"}, True)] for _ in range(2)]
    record_id = unnamed(hub, account, {**PROGRAM_PLAIN, **({"name": "Mine"} if lost else {})}, PROGRAM_KIND)
    code, older = tool.run("subscriptions", "login", "--id", record_id, "--wait", "5")
    if lost:
        assert (code, older["error"], older["reason"]) == (1, "no_device", "device_outdated")
        assert not relay(hub).requests
    else:
        assert (code, older["subscription_id"]) == (0, record_id), older
        assert opened(hub, older["request_id"]) == {"kind": PROGRAM_KIND}
    state.own_records.add(device)
    code, done = tool.run("subscriptions", "login", "--id", record_id, "--wait", "5")
    assert (code, done["subscription_id"]) == (0, record_id), done
    assert opened(hub, done["request_id"]) == {"kind": PROGRAM_KIND, "subscription_id": record_id}


def test_another_own_login_of_the_second_program_goes_only_to_a_device_that_keeps_several(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """`subscriptions login --id` of an own record that is not the one a login without an ID means: a device that keeps
    every record by its ID may still keep one own login of that program, so only `model.program_personal` counts."""
    hub.features = {"multi_agent": True}
    _org, _wg, device = assign_device(tool, hub, account)
    state = state_of(hub)
    state.programs.add(device)
    state.own_records.add(device)
    relay(hub).script["program.login"] = [[({"step": "done"}, True)]]
    unnamed(hub, account, PROGRAM_PLAIN, PROGRAM_KIND)
    other = add(hub, account.id, sealed(hub, account, PROGRAM_PLAIN, kind=PROGRAM_KIND))
    code, refused = tool.run("subscriptions", "login", "--id", other, "--wait", "5")
    assert (code, refused["error"], refused["reason"]) == (1, "no_device", "device_outdated")
    assert not relay(hub).requests
    state.program_personal.add(device)
    code, done = tool.run("subscriptions", "login", "--id", other, "--wait", "5")
    assert (code, done["subscription_id"]) == (0, other), done
    assert opened(hub, done["request_id"]) == {"kind": PROGRAM_KIND, "subscription_id": other}


@pytest.mark.parametrize(
    "case", [(PROGRAM_PLAIN, False), (PROGRAM_LOGIN, True), ({**PROGRAM_PLAIN, "name": "Mine"}, True)]
)
def test_the_own_login_of_the_second_program_starts_again_by_its_id(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, case: tuple[Json, bool]
) -> None:
    """It goes by its ID, and says whether a login without it would lose a name, a note or the account's address."""
    content, lost = case
    record_id = unnamed(hub, account, content, PROGRAM_KIND)
    asked: list[Json] = []

    def run(_account: Any, _context: Any, **options: Any) -> Json:
        asked.append(options)
        return {"step": "done", "request_id": "r1"}

    monkeypatch.setattr("agent_platform.creds.run_program_login", run)
    code, done = tool.run("subscriptions", "login", "--id", record_id)
    assert (code, done["subscription_id"], "org_id" in done) == (0, record_id, False), done
    [options] = asked
    assert (options["org"], options["record_id"], options["lost"]) == (None, record_id, lost)
    assert options["further"] is False


def test_malformed_and_refused_records_end_with_their_code(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    assign_device(tool, hub, account)
    extra = add(hub, account.id, sealed(hub, account, body(unknown=True)))
    bad_use = add(hub, account.id, sealed(hub, account, body(use={"pool": True})))
    foreign = add(hub, account.id, sealed(hub, account, body(name="Team")))
    record = state_of(hub).records[foreign]["record"]
    state_of(hub).records[foreign]["record"] = {**record, "header": {**record["header"], "kind": "github"}}
    entries = {item["id"]: item for item in tool.run("subscriptions", "list")[1]["subscriptions"]}
    assert {key: entries[key]["code"] for key in (bad_use, foreign)} == {
        bad_use: "params_invalid",
        foreign: "header_invalid",
    }
    assert entries[extra]["status"] == "logged_in"  # a field of a later version is kept, not refused (KOR-71)
    assert subscriptions.valid_body({"email": None}) is False  # the kind is required
    # a refusal other than a concurrent write is not tried again
    kept = add(hub, account.id, sealed(hub, account, body(name="Kept")))
    state_of(hub).refuse_put = True
    assert tool.run("subscriptions", "rename", "--id", kept, "--name", "x")[1]["hub_error"] == "forbidden"
    assert len(state_of(hub).puts) == 1
    # a device the verified logs give no keys for is not used, also when the hub prefers it
    monkeypatch.setattr(devicereq, "device_keys", lambda _account, _device: None)
    assert tool.run("subscriptions", "add", "--name", "x")[1]["reason"] == "device_not_assigned"


FULL: dict[str, Any] = {
    "refresh_token": "refresh-token-of-the-test",
    "expires_at": "2026-11-26T06:00:00.000Z",
    "scopes": ["user:inference", "user:profile"],
    "subscription_type": "max",
    "rate_limit_tier": "default_claude_max_20x",
    "kind": "oauth_login",
}


def test_full_logins_show_expiry_plan_and_log_in_again(tool: Tool, hub: HubFake, account: User) -> None:
    """KOR-71, ADR-092: a full login lists its expiry and plan; a login the device could not renew is `relogin`
    with the command that logs it in; a field this version does not know is kept when the record is changed;
    `logout` drops both tokens."""
    _org, _wg, device = assign_device(tool, hub, account)
    full = add(hub, account.id, sealed(hub, account, body(name="Team", **FULL, later="kept")), reading(5.0))
    marked = {k: v for k, v in FULL.items() if k != "refresh_token"}
    refused = add(hub, account.id, sealed(hub, account, body(None, name="R", relogin="renewal_refused", **marked),
                                          author=device))  # fmt: skip
    odd = add(hub, account.id, sealed(hub, account, body(**{**FULL, "relogin": "other"})))
    odd_plan = add(hub, account.id, sealed(hub, account, body(**{**FULL, "subscription_type": "a b"})))
    odd_scopes = add(hub, account.id, sealed(hub, account, body(**{**FULL, "scopes": "user:profile"})))
    odd_token = add(hub, account.id, sealed(hub, account, body(**{**FULL, "refresh_token": "with space"})))
    entries = {item["id"]: item for item in tool.run("subscriptions", "list")[1]["subscriptions"]}
    assert {key: entries[full][key] for key in ("status", "login", "expires_at", "plan")} == {
        "status": "logged_in",
        "login": "oauth_login",
        "expires_at": "2026-11-26T06:00:00.000Z",
        "plan": {"type": "max", "tier": "default_claude_max_20x"},
    }
    assert (entries[refused]["status"], entries[refused]["next"]) == (
        "relogin",
        f"agent-platform subscriptions login --id {refused}",
    )
    for broken in (odd, odd_plan, odd_scopes, odd_token):
        assert entries[broken]["code"] == "params_invalid"
    assert "refresh-token-of-the-test" not in str(entries)
    assert tool.run("subscriptions", "rename", "--id", full, "--name", "New")[1]["version"] == 2
    assert stored(hub, account, full)["later"] == "kept"
    assert stored(hub, account, full)["refresh_token"] == "refresh-token-of-the-test"
    tool.run("subscriptions", "logout", "--id", full)
    after = stored(hub, account, full)
    assert "token" not in after
    assert "refresh_token" not in after
    assert after["name"] == "New"
    tool.run("subscriptions", "logout", "--id", refused)
    assert "relogin" not in stored(hub, account, refused)


def _person(user: str, tokens: int, share: float, estimated: float | None) -> Json:
    counts = {"input_tokens": tokens, "output_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0}
    return {"user_id": user, "requests": 1, **counts, "tokens": tokens, "sessions": 1, "token_share": share,
            "estimated_percent": estimated}  # fmt: skip


def test_usage_shows_who_used_how_much(tool: Tool, hub: HubFake, account: User) -> None:
    """KOR-75, ADR-103: `subscriptions usage` shows the hub's figures per subscription and person, names the own
    subscriptions as `list` does, marks the caller and says that the share of the quota is an estimate."""
    own = add(hub, account.id, sealed(hub, account, body(name="Team")), reading(40.0))
    colleague, owner = uuid7(), uuid7()
    span = {"since": "2026-11-26T10:00:00.000Z", "until": "2026-11-26T13:00:00.000Z"}
    measured = {"used_percent": 40.0, "resets_at": "2026-11-26T15:00:00.000Z", "fetched_at": "2026-11-26T12:55:00.000Z"}
    mine = _person(account.id, 30, 0.75, 30.0)
    theirs = _person(colleague, 10, 0.25, 10.0)
    kept = {k: v for k, v in mine.items() if k not in ("user_id", "token_share", "estimated_percent")}
    total = {**kept, "tokens": 40}
    entry = {"subscription_id": own, "owner_id": account.id, "primary": False, "own": True, **span,
             "measured": measured, "total": total, "people": [mine, theirs]}  # fmt: skip
    foreign: Json = {"subscription_id": uuid7(), "owner_id": owner, "primary": True, "own": False, **span,
               "measured": None, "total": None, "people": [_person(account.id, 5, 0.5, None)]}  # fmt: skip
    # an own record another author wrote: it says it does not verify, with its code (ADR-082 section 9.14)
    stranger = add(hub, account.id, sealed(hub, account, body(), author=uuid7()))
    unchecked = {**entry, "subscription_id": stranger, "measured": None, "total": None, "people": []}
    state_of(hub).usage = {"period": "five_hour", "subscriptions": [entry, foreign, unchecked]}
    code, found = tool.run("subscriptions", "usage")
    assert code == 0, found
    assert state_of(hub).usage_queries[-1] == {"period": "five_hour"}
    first, second, third = found["subscriptions"]
    assert (first["name"], first["email"], second["name"]) == ("Team", "team@example.com", None)
    # another person's subscription (a task of theirs the caller wrote in): by its title - its address, here none, so
    # its ID -, never by a label or its owner
    assert (first["title"], second["title"]) == ("team@example.com", foreign["subscription_id"])
    assert not any({"label", "primary"} & set(item) for item in found["subscriptions"])
    assert "owner_id" not in second
    assert "status" not in first
    assert "status" not in second
    assert (third["name"], third["status"], third["code"]) == (None, "unverifiable", "author_not_writer")
    assert [(p["user_id"], p["you"], p["estimated_percent"], p["name"]) for p in first["people"]] == [
        (account.id, True, 30.0, "Ada"),
        (colleague, False, 10.0, None),
    ]
    assert "estimate" in found["estimate"]
    assert found["dfx_access"].startswith("agent-platform billing")
    assert "since" not in found
    # an older hub without the people across subscriptions: none
    assert (found["people"], found["people_total"]) == ([], None)
    # per person across subscriptions (the owner's decision of 2026-12-11): as the hub sends it, named and marked; a
    # malformed person is left out
    overall = [{"user_id": account.id, "quota_percent": 30.0}, {"user_id": colleague, "quota_percent": 10.0}, "junk"]
    state_of(hub).usage = {
        "period": "five_hour",
        "subscriptions": [entry],
        "people": overall,
        "people_total": {"people": 2, "quota_percent": 40.0},
    }
    code, found = tool.run("subscriptions", "usage")
    assert code == 0, found
    assert [(p["user_id"], p["you"], p["name"], p["quota_percent"]) for p in found["people"]] == [
        (account.id, True, "Ada", 30.0),
        (colleague, False, None, 10.0),
    ]
    assert found["people_total"] == {"people": 2, "quota_percent": 40.0}
    assert "one subscription's quota" in found["unit"]
    # only another person's subscription: no record is opened
    state_of(hub).usage = {"period": "range", **span, "subscriptions": [foreign]}
    ranged = tool.run("subscriptions", "usage", "--period", "range", "--since", span["since"], "--until", span["until"])
    assert (ranged[1]["since"], ranged[1]["until"]) == (span["since"], span["until"])
    assert state_of(hub).usage_queries[-1] == {"period": "range", **span, "order": "new"}
    for argv in (
        ("--period", "month"),
        ("--period", "week", "--since", span["since"]),
        ("--period", "range"),
        ("--period", "range", "--since", "yesterday"),
        ("--period", "range", "--since", span["since"], "--until", "now"),
    ):
        assert tool.run("subscriptions", "usage", *argv)[1]["error"] == "invalid_argument", argv
    for broken in ({"period": "week"}, {"period": "week", "subscriptions": [{"subscription_id": own}]}):
        state_of(hub).usage = broken
        assert tool.run("subscriptions", "usage", "--period", "week")[1]["reason"] == "response_invalid"


def test_usage_names_the_provider_the_hub_names_and_null_for_an_older_hub(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """ADR-1882: every entry and every subscription of a person has `provider`; null when the hub names none."""
    span = {"since": "2026-11-26T10:00:00.000Z", "until": "2026-11-26T13:00:00.000Z"}
    named, silent = uuid7(), uuid7()
    row: Json = {"owner_id": uuid7(), "primary": False, "own": False, **span, "measured": None, "total": None}
    row["people"] = []
    uses = [{"subscription_id": named, "provider": "openai"}, {"subscription_id": silent}]
    state_of(hub).usage = {
        "period": "week",
        "subscriptions": [
            {**row, "subscription_id": named, "provider": "openai"},
            {**row, "subscription_id": silent},
        ],
        "people": [{"user_id": account.id, "subscriptions": uses}, {"user_id": uuid7()}],
    }
    code, found = tool.run("subscriptions", "usage", "--period", "week")
    assert code == 0, found
    assert {item["subscription_id"]: item["provider"] for item in found["subscriptions"]} == {
        named: "openai",
        silent: None,
    }
    assert [use["provider"] for use in found["people"][0]["subscriptions"]] == ["openai", None]
    assert "subscriptions" not in found["people"][1]  # an answer without them gets none


RANGE = ("subscriptions", "usage", "--period", "range", "--since", "2026-11-01T00:00:00.000Z")


def _order_named(name: str) -> Json:
    return {"id": name * 22, "state": "waiting"}


def test_a_chosen_span_is_ordered_and_its_figures_fetched(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SUB-USAGE-ORDER: `order=new` leaves the order, the tool asks again with the one of the newest answer and the same
    query until the figures are there; the other periods are asked as before."""
    pauses: list[float] = []
    monkeypatch.setattr(subsummary, "SLEEP", pauses.append)
    state = state_of(hub)
    state.usage = {"period": "range", "subscriptions": [], "people": [], "people_total": {"people": 0}}
    state.usage_orders = [_order_named("a"), _order_named("a"), _order_named("b")]
    code, found = tool.run(*RANGE)
    assert (code, found["people_total"]) == (0, {"people": 0}), found
    asked = {"period": "range", "since": RANGE[-1]}
    assert state.usage_queries == [{**asked, "order": name} for name in ("new", "a" * 22, "a" * 22, "b" * 22)]
    assert pauses == list(subsummary.ORDER_PAUSES[:3])
    assert tool.run("subscriptions", "usage", "--period", "week")[0] == 0
    assert state.usage_queries[-1] == {"period": "week"}


def test_a_tool_that_names_no_order_waits_and_gets_its_figures(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A released tool from before SUB-USAGE-ORDER asks for its span as it did: the hub answers `429` while it makes
    the figures, and the client waits and repeats the request, so the command goes on working."""
    pauses: list[float] = []
    monkeypatch.setattr("agent_platform.hub.time", SimpleNamespace(sleep=pauses.append))

    def before(asking: Any, query: dict[str, str]) -> Any:
        return asking.call("GET", subscriptions.USAGE_ROUTE + "?" + urlencode(query))

    monkeypatch.setattr(subscriptions, "_usage_answer", before)
    figures: Json = {"period": "range", "subscriptions": [], "people": [], "people_total": {"people": 0}}
    waits = (429, {"error": "rate_limited"}, {"Retry-After": "1"})
    answers: list[Any] = [waits, waits, (200, figures)]
    asked: list[dict[str, str]] = []

    def usage(_body: Any, request: Any) -> Any:
        asked.append(dict(request.query))
        return answers.pop(0)

    hub.hooks[("GET", subscriptions.USAGE_ROUTE)] = usage
    code, found = tool.run(*RANGE)
    assert (code, found["people_total"]) == (0, {"people": 0}), found
    assert asked == [{"period": "range", "since": RANGE[-1]}] * 3
    assert pauses == [1.0, 1.0]


def test_a_span_the_hub_does_not_make_in_time_is_reported(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(subsummary, "SLEEP", lambda _seconds: None)
    monkeypatch.setattr(subsummary, "ORDER_ASKS", 3)
    state_of(hub).usage_orders = [_order_named("a")] * 4
    code, found = tool.run(*RANGE)
    assert (code != 0, found["error"], found["reason"]) == (True, "hub_refused", "usage_waiting")
    assert found["next"] == NEXT_FOR_REASON[("hub_refused", "usage_waiting")]


@pytest.mark.parametrize("knows_subscription", [True, False])
def test_an_older_hub_is_asked_for_a_span_without_the_order(
    tool: Tool, hub: HubFake, account: User, knows_subscription: bool
) -> None:
    """A hub before SUB-USAGE-ORDER refuses the parameter it does not know; the tool asks as before, also a hub that
    does not know `subscription` either."""
    state, wanted = state_of(hub), uuid7()
    state.usage_knows_order, state.usage_knows_subscription = False, knows_subscription
    state.usage = {"period": "range", "subscriptions": []}
    code, found = tool.run(*RANGE, "--subscription", wanted)
    assert (code, found["subscriptions"]) == (0, []), found
    asked = {"period": "range", "since": RANGE[-1]}
    before = [{**asked, "subscription": wanted, "order": "new"}, {**asked, "subscription": wanted}]
    assert state.usage_queries == (before if knows_subscription else [*before, asked])


def test_usage_names_the_people_of_the_workspace(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    """ADR-896, rule E-75: a subscription of the workspace lists everybody of the user's organizations with the total;
    every person is named by the verified member names of the user's organizations, the names read once."""
    hub.anchor_user(account)
    acme = team(tool, "Acme")
    bob, _bob_tool = paired(hub, tmp_path, "Bob")
    code, admitted = tool.run("org", "admit", "--org", acme, "--user", bob.id, "--name", "Bob")
    assert code == 0, admitted
    stranger = uuid7()  # named by no organization of the user
    span = {"since": "2026-11-26T10:00:00.000Z", "until": "2026-11-26T13:00:00.000Z"}
    people = [_person(bob.id, 20, 0.5, None), _person(stranger, 10, 0.25, None), _person(account.id, 10, 0.25, None)]
    workspace: Json = {"subscription_id": uuid7(), "owner_id": bob.id, "primary": False, "own": False,
                       "workspace": True, **span, "measured": None, "total": {}, "people": people}  # fmt: skip
    state_of(hub).usage = {"period": "week", "subscriptions": [workspace]}
    code, found = tool.run("subscriptions", "usage", "--period", "week")
    assert code == 0, found
    [entry] = found["subscriptions"]
    assert (entry["workspace"], entry["total"]) == (True, {})
    assert [(p["user_id"], p["name"], p["you"]) for p in entry["people"]] == [
        (bob.id, "Bob", False),
        (stranger, None, False),
        (account.id, "Ada", True),
    ]


def test_usage_names_a_shared_subscription_by_its_address(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-703: another owner's subscription is named by its title as `list` names the shared ones, never by
    a label or its owner - also one `list` does not hold (no longer shared), with and without own
    subscriptions in the answer; nothing is listed when nothing was used."""
    span = {"since": "2026-11-26T10:00:00.000Z", "until": "2026-11-26T13:00:00.000Z"}
    pooled = uuid7()
    state_of(hub).shared = []  # the list does not hold it
    entry = {"subscription_id": pooled, "owner_id": uuid7(), "primary": False, "own": False, **span,
             "measured": None, "total": None, "people": [_person(account.id, 5, 0.5, None)]}  # fmt: skip
    state_of(hub).usage = {"period": "five_hour", "subscriptions": [entry]}
    [shown] = tool.run("subscriptions", "usage")[1]["subscriptions"]
    assert ("label" in shown, "owner_id" in shown, shown["title"]) == (False, False, pooled)
    own = add(hub, account.id, sealed(hub, account, body(name="Team")), reading(40.0))
    mine: Json = {**entry, "subscription_id": own, "owner_id": account.id, "own": True, "total": {}}
    state_of(hub).usage = {"period": "five_hour", "subscriptions": [mine, entry]}
    first, second = tool.run("subscriptions", "usage")[1]["subscriptions"]
    assert (first["name"], first["title"], second["title"]) == ("Team", "team@example.com", pooled)
    # the hub's address of the row names one the list does not hold (ADR-1892 section 6e)
    acme = team(tool, "Acme")
    addressed = {**entry, "address": _sealed_for(tool, acme, pooled, "pool@example.com")}
    state_of(hub).usage = {"period": "five_hour", "subscriptions": [addressed]}
    [shown] = tool.run("subscriptions", "usage")[1]["subscriptions"]
    assert (shown["title"], "address" in shown, "owner_id" in shown) == ("pool@example.com", False, False)
    state_of(hub).usage = {"period": "five_hour", "subscriptions": []}
    assert tool.run("subscriptions", "usage")[1]["subscriptions"] == []


def test_a_record_without_a_reading_says_why(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-1892 section 6d: the hub lists a record only with the outcome of its measurement; one whose measurement
    failed shows the failure with its cause and time, one with a reading none, an unknown cause its bare fact."""
    failed = add(hub, account.id, sealed(hub, account, body(name="Team")))
    read = add(hub, account.id, sealed(hub, account, body(name="Other")), reading(40.0))
    at = "2026-12-27T14:00:00.000Z"
    failures = state_of(hub).failures

    def shown() -> dict[str, Json]:
        code, found = tool.run("subscriptions", "list")
        assert code == 0, found
        return {item["id"]: item for item in found["subscriptions"]}

    failures[failed] = {"cause": "unreachable", "at": at}
    rows = shown()
    assert (rows[failed]["measured_at"], rows[failed]["failure"]) == (
        None,
        {"cause": "unreachable", "at": at, "text": subsummary.FAILURE_TEXTS["unreachable"]},
    )
    assert rows[failed]["title"] == "team@example.com"
    assert rows[read]["measured_at"] is not None
    failures[read] = {"cause": "rate_limited", "at": at}  # a later measurement failed: beside the reading
    row = shown()[read]
    assert (row["measured_at"], row["failure"]["cause"]) == (rows[read]["measured_at"], "rate_limited")
    assert rows[read].get("failure") is None
    failures[failed] = {"cause": "of_a_newer_hub", "at": at}
    assert shown()[failed]["failure"]["text"] == subsummary.FAILURE_OTHER
    failures[failed] = {"at": at}
    assert tool.run("subscriptions", "list")[1]["reason"] == "response_invalid"


def test_every_cause_of_the_hub_has_its_text() -> None:
    assert set(subsummary.FAILURE_TEXTS) == {*outcomes.CAUSES, outcomes.NO_DEVICE, outcomes.UNNAMED}


def test_a_setup_token_shows_the_address_the_platform_stored(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-1892 sections 6d and 6e: a record from before that names no address shows the one the measuring device had
    from the provider and stored; one nobody names is named by its ID and needs a login."""
    acme = team(tool, "Acme")
    record = add(hub, account.id, sealed(hub, account, body(name="Team", email=None)), reading(40.0))
    [bare] = tool.run("subscriptions", "list")[1]["subscriptions"]
    login = f"agent-platform subscriptions login --id {record}"
    assert (bare["title"], bare["status"], bare["next"]) == (record, "login_needed", login)
    assert "need" not in bare  # the hub names none of such a record, and the tool makes none up
    kept = _sealed_for(tool, acme, record, "holder@example.com")["sealed"]
    entry = {"id": record, "kind": "claude_subscription", "version": 1, "sealed": [kept], "due": []}
    state_of(hub).own_addresses = [entry]
    [named] = tool.run("subscriptions", "list")[1]["subscriptions"]
    assert (named["title"], named["status"], "need" in named) == ("holder@example.com", "logged_in", False)
    code, stored = tool.run("subscriptions", "addresses")
    assert (code, stored["written"], stored["skipped"]) == (0, [], []), stored


def _opened_for(tool: Tool, record: str, sent: Json) -> tuple[str, str]:
    """The organization of an address a write brought and the address itself, opened with its member key."""
    account = Account.open(Home.from_env(tool.env))
    try:
        email = subaddresses.Opener(account).open(record, sent)
    finally:
        account.close()
    assert email is not None
    return sent["org_id"], email


def completes(hub: HubFake, user: User, email: str = "signed-in@example.com") -> Callable[[Json], Json]:
    """The device's part of a login that completes: it stores the record under the ID of the request, with the address
    the login itself names, and answers `done`."""

    def answer(request: Json) -> Json:
        kept: Json = {name: request[name] for name in ("name", "note", "mailbox") if name in request}
        fields: Json = {**kept, "email": email, "kind": "oauth_login"}
        content = body(**fields)
        add(hub, user.id, sealed(hub, user, content, record_id=request["subscription_id"]))
        return {"step": "done", "email": email}

    return answer


def test_no_record_exists_before_its_login_completed_and_its_use_follows(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """ADR-1892 section 6e: `add --org` writes nothing itself. While the login runs there is no record and `then` names
    the command that sets the use; once it is done the use follows, with the address the login named (not the typed one)
    sealed for the organization it is released to."""
    acme = team(tool, "Acme")
    assign_device(tool, hub, account)
    argv = ("subscriptions", "add", "--name", "Team", "--email", "typed@example.com", "--org", acme)
    relay(hub).script["claude.login"] = [[(AUTHORIZE, False)], [(completes(hub, account), True)]]
    code, running = tool.run(*argv, "--wait", "5")
    assert (code, running["step"], "use" in running) == (0, "authorize", False), running
    use = f"agent-platform subscriptions use --id {running['subscription_id']} --org {acme}"
    assert running["then"] == f"once the login is done: {use}"
    assert (state_of(hub).records, state_of(hub).puts) == ({}, [])
    code, done = tool.run(*argv, "--wait", "5")
    assert (code, done["step"], done["use"], "then" in done) == (0, "done", {"pool": False, "orgs": [acme]}, False)
    record = done["subscription_id"]
    kept = stored(hub, account, record)
    assert (kept["email"], kept["name"], kept["use"]) == ("signed-in@example.com", "Team", done["use"])
    [put] = state_of(hub).puts
    assert (put["expected_version"], put["use"], "address" in put) == (1, done["use"], False)
    assert [_opened_for(tool, record, item) for item in put["addresses"]] == [(acme, "signed-in@example.com")]


def test_a_use_that_could_not_be_set_after_the_login_names_its_command(tool: Tool, hub: HubFake, account: User) -> None:
    """The subscription is logged in all the same: the result says so, with the error and the command that sets the use,
    which then works; a login that failed has no use to set."""
    acme = team(tool, "Acme")
    assign_device(tool, hub, account)
    argv = ("subscriptions", "add", "--name", "Team", "--org", acme, "--wait", "5")
    relay(hub).script["claude.login"] = [
        [(completes(hub, account), True)],
        [({"step": "failed", "code": "timeout"}, True)],
    ]
    state_of(hub).refuse_put = True
    code, done = tool.run(*argv)
    assert (code, done["step"], "use" in done) == (0, "done", False), done
    assert (done["use_failed"]["error"], done["use_failed"]["hub_error"]) == ("hub_refused", "forbidden")
    assert done["then"] == f"agent-platform subscriptions use --id {done['subscription_id']} --org {acme}"
    state_of(hub).refuse_put = False
    assert tool.run(*done["then"].split()[1:])[0] == 0
    assert stored(hub, account, done["subscription_id"])["use"] == {"pool": False, "orgs": [acme]}
    failed = tool.run(*argv)[1]
    assert (failed["error"], "then" in failed) == ("device_request_failed", False)
    assert list(state_of(hub).records) == [done["subscription_id"]]


def test_a_use_that_names_a_new_organization_brings_its_address(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-1892 section 6e: only the newly named organization's address goes with the write, which names no account
    anew (no `address`); a write that names none new brings nothing, and a record nobody names is refused."""
    acme, beta = team(tool, "Acme"), team(tool, "Beta")
    record = add(hub, account.id, sealed(hub, account, body(name="Team", use={"pool": False, "orgs": [acme]})))
    code, done = tool.run("subscriptions", "use", "--id", record, "--org", acme, "--org", beta)
    assert code == 0, done
    put = state_of(hub).puts[-1]
    assert "address" not in put
    assert [_opened_for(tool, record, item) for item in put["addresses"]] == [(beta, "team@example.com")]
    assert tool.run("subscriptions", "use", "--id", record, "--org", acme)[0] == 0
    assert not {"address", "addresses"} & set(state_of(hub).puts[-1])
    bare = add(hub, account.id, sealed(hub, account, body(name="Old", email=None)))
    writes = len(state_of(hub).puts)
    code, refused = tool.run("subscriptions", "use", "--id", bare, "--org", acme)
    assert (code, refused["reason"], refused["subscription_id"]) == (1, "address_unknown", bare)
    assert len(state_of(hub).puts) == writes


def test_the_hubs_refusal_of_a_record_without_its_address_is_explained(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub refuses a write that brings no address (`address_required`): the tool says so in its own words."""
    acme = team(tool, "Acme")
    record = add(hub, account.id, sealed(hub, account, body(name="Team")))
    monkeypatch.setattr(subaddresses, "org_fields", lambda *_args, **_options: {})
    refusal: Json = {"error": "request_invalid", "detail": {"pointers": ["/addresses"], "reason": "address_required"}}
    hub.hooks[("PUT", f"/v1/subscriptions/{record}")] = lambda _body, _request: (400, refusal)
    code, refused = tool.run("subscriptions", "use", "--id", record, "--org", acme)
    assert (code, refused["error"], refused["reason"]) == (1, "hub_refused", "address_required")
    assert "stores no subscription without its account's e-mail address" in refused["next"]
    assert "use" not in stored(hub, account, record)
