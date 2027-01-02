"""Subscriptions of both programs logged in centrally against the hub double (ADR-090, rules E-30, E-31): `list`
(status, use and the last reading, never a token), `add` and `login` (the program's login with the subscription's ID to
a device that runs it), `rename`, `note`, `logout` (sealed again by the user) and `remove`."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import urlencode

import pytest

from agent_hub.subscriptions import outcomes
from agent_platform import cli, credentials, devicereq, errors, subaddresses, subscriptions, subsummary, upkeep
from agent_platform.account import Account
from agent_platform.credentials import MAX_ORGS, put_record
from agent_platform.errors import NEXT_FOR_REASON, PlatformError
from agent_platform.resign import Replaced, Resigner
from agent_platform.state import Home
from agent_runner.crypto.credential import new_header, open_credential, seal_credential
from agent_runner.crypto.encoding import b64u_encode, body_json, parse_json, parse_time
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import ORG as LOG_ORG
from agent_runner.crypto.subaddress import open_owner_address, seal_address, seal_owner_address
from agent_runner.quota import program_account
from agent_runner.subscription_kinds import BY_KIND
from tests.platform.kind_cases import body_of, each_kind

from .conftest import Tool, wait_for
from .fakes import onelist
from .fakes.programs import BOTH, FIRST, Program, runs_both
from .fakes.relay import opened, relay, respond
from .fakes.subscriptions import KIND, KINDS, PROGRAM_KIND, add, second, state_of
from .hubfake import HubFake, Json, Request, User, now_ms_text
from .seeding import assign_device
from .test_admit import paired, team

TOKEN = "double-SUBSCRIPTIONCANARY-0123456789"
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
        ts=opt.get("ts") or now_ms_text(),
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


@BOTH
def test_add_and_login_send_the_subscription_to_a_capable_device(
    tool: Tool, hub: HubFake, account: User, program: Program
) -> None:
    _org, _wg, device = assign_device(tool, hub, account)
    runs_both(hub, device, side=False)  # a runner from before the options takes the plain login
    relay(hub).script[program.request] = [[(program.authorize, False)]]
    seen = len(tool.opened())
    new = ("subscriptions", "add", *program.flag)
    code, added = tool.run(*new, "--name", "Team 2", "--note", "reviews", "--wait", "5")
    assert code == 0, added
    assert (added["step"], added["url"]) == ("authorize", program.authorize["url"])
    assert program.follow(added["request_id"]) in added["next"]
    assert str(program.authorize.get("user_code", "")) in added["next"]
    assert wait_for(lambda: tool.opened()[seen:]) == [program.authorize["url"]]
    root = program.root(added["subscription_id"], side=False, name="Team 2", note="reviews")
    assert opened(hub, added["request_id"]) == root
    # one command follows the login of either program until it is done
    relay(hub).script[program.request] = [[]]
    follow = ("subscriptions", "login", "--request", added["request_id"], "--wait", "0")
    assert tool.run(*follow)[1]["step"] == "authorize"
    code, sent = tool.run(*follow, "--code", stdin="the-code\n")
    if program is FIRST:
        assert opened(hub, sent["request_id"]) == {"code": "the-code"}
        assert tool.run(*follow, "--code", stdin="two words")[1]["error"] == "invalid_argument"
    else:
        assert (code, sent["error"], sent["reason"]) == (1, "invalid_argument", "login_code")
    respond(hub, added["request_id"], {"step": "done", "email": "x@example.com"}, final=True)
    ended = tool.run(*follow)[1]
    assert (ended["step"], "next" in ended) == ("done", False)
    runs_both(hub, device)
    relay(hub).script[program.request] = [[({"step": "done", "email": "x@example.com"}, True)]]
    done = tool.run(*new, "--name", "Mail", "--automatic", "--email", "a+2@example.com")[1]
    assert done["step"] == "done"
    assert "next" not in done
    assert cast(Json, opened(hub, done["request_id"]))["email"] == "a+2@example.com"
    # the address names it, so the label is optional
    unnamed = tool.run(*new, "--wait", "0")[1]
    assert opened(hub, unnamed["request_id"]) == program.root(unnamed["subscription_id"])
    # log in again: the subscription's ID only
    record_id = add(hub, account.id, sealed(hub, account, login_of(program.kind, name="Old"), kind=program.kind))
    again = tool.run("subscriptions", "login", "--id", record_id, "--device", device, "--wait", "0")[1]
    assert opened(hub, again["request_id"]) == program.root(record_id)
    for argv in (
        ("add", "--name", ""),
        ("add", "--name", "a\nb"),
        ("add", "--name", "x", "--note", "n" * 501),
        ("add", "--name", "x", "--email", "bad"),
        ("add", "--name", "x", "--automatic", "--email", "bad"),
        ("add", "--name", "x", "--wait", "700"),
    ):
        assert tool.run("subscriptions", *argv, *program.flag)[1]["error"] == "invalid_argument", argv
    by_id = ("--id", record_id)
    targets: tuple[tuple[str, ...], ...] = ((), (*by_id, "--code"), (*by_id, "--request", uuid7()))
    for target in targets:
        assert tool.run("subscriptions", "login", *target)[1]["reason"] == "login_target", target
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
    """HOT-39 (ADR-081 section 8): the hub's `duplicate` is shown, without a removal as the next step: the own login
    still serves on a device that cannot open the organization's (`agent_hub.subscriptions.opening`)."""
    primary = sealed(hub, account, body())
    hub.credentials[(account.id, KIND)] = {"record": primary, "version": 1}
    further = add(hub, account.id, sealed(hub, account, body(name="Team")), reading(10.0))
    state_of(hub).duplicates.add(primary["header"]["id"])
    entries = {item["id"]: item for item in tool.run("subscriptions", "list")[1]["subscriptions"]}
    own = entries[primary["header"]["id"]]
    assert (own["duplicate"], own["status"], own["name"]) == (True, "logged_in", "own sessions")
    assert "next" not in own
    assert "duplicate" not in entries[further]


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
    that logs it in again, the same for a further one and the primary one.

    The list's `summary` comes from the summary the hub sends beside these needs (`summary_stubs`): both refused
    records are held, and its `owner_requests` names both, so the list ends with the line "Action needed"."""
    # the stub builders import `_shared_row`, `body` and `sealed` from this module: imported here, not at the top
    from .summary_stubs import ANSWER, POOL, PRIMARY, assert_hub_order, beside, hold, seed  # noqa: PLC0415

    seed(hub, account)
    since = "2026-12-14T08:00:00.000Z"
    need = {"cause": "provider_refused", "blocker": "manual", "since": since}
    state_of(hub).needs.update({POOL: need, PRIMARY: need})
    answer = json.loads(json.dumps(ANSWER))
    hold(answer, PRIMARY, category="workspace")
    hold(answer, POOL, category="workspace")
    for name in ("general", "fable"):
        answer[name]["preview"]["lines"][0]["held"] = [
            {"reason": "blocked", "count": 2, "subscriptions": [POOL, PRIMARY]}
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
    assert {key: entries[PRIMARY][key] for key in shown} == shown
    assert entries[PRIMARY]["next"] == f"agent-platform subscriptions login --id {PRIMARY}"
    # every subscription by its address (owner order of 2026-12-23; both records of this world name the same one)
    assert listed["summary"][-1] == "Action needed: 2 (team@example.com, team@example.com)"
    # the block ended: the hub names no need, holds neither and names none; the subscription is logged in again
    state_of(hub).needs.clear()
    answer = json.loads(json.dumps(ANSWER))
    state_of(hub).summary = answer
    beside(hub, account, answer)
    assert_hub_order(answer, hub, account)
    code, listed = tool.run("subscriptions", "list")
    assert code == 0, listed
    entries = {item["id"]: item for item in listed["subscriptions"]}
    assert (entries[POOL]["status"], "need" in entries[POOL], "next" in entries[POOL]) == ("logged_in", False, False)
    assert listed["summary"][-1] == "Action needed: 0"


def test_list_shows_status_use_and_reading_never_a_token(tool: Tool, hub: HubFake, account: User) -> None:
    _org, _wg, device = assign_device(tool, hub, account)
    primary = sealed(hub, account, body())
    hub.credentials[(account.id, KIND)] = {"record": primary, "version": 1}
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
    assert [item["id"] for item in listed["subscriptions"]][:2] == [full, primary["header"]["id"]]
    assert entries[full] | {"measured_at": None, "device_id": None} == {
        "id": full,
        "provider": "claude",
        "primary": False,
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
        "plan": {"type": "unknown", "tier": None},
        "mailbox": None,
        # the one name of a subscription, its address (owner order of 2026-12-23)
        "title": "team@example.com",
    }
    # one that does not verify is named by its ID, its status says why
    assert (entries[stranger]["title"], entries[stranger]["status"]) == (stranger, "unverifiable")
    assert (entries[primary["header"]["id"]]["name"], entries[primary["header"]["id"]]["use"]) == (
        "own sessions",
        "own_sessions",
    )
    assert entries[out]["status"] == "not_logged_in"
    assert entries[out]["next"] == f"agent-platform subscriptions login --id {out}"
    assert entries[out]["use"] == {"pool": False, "orgs": []}
    assert entries[out]["measured_at"] is None
    # never "not readable" (SUB-NEED): without the hub's need (an older hub) a login is needed since the refusal
    assert (entries[refused]["status"], entries[refused]["since"]) == ("login_needed", entries[refused]["measured_at"])
    assert entries[refused]["next"] == f"agent-platform subscriptions login --id {refused}"  # a setup token: log in
    assert "next" not in entries[primary["header"]["id"]]
    assert {key: entries[key]["code"] for key in (bad_use, wrong_key, stale, stranger)} == {
        bad_use: "params_invalid",
        wrong_key: "decrypt_failed",
        stale: "epoch_stale",
        stranger: "author_not_writer",
    }
    assert TOKEN not in str(listed)
    # a record gone between the list and its read is left out
    meta = {key: value for key, value in entries[out].items() if key in ("id", "primary")}
    gone = {**meta, "owner_id": account.id, "version": 1, "epoch": 1, "reading": None}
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


@pytest.mark.parametrize("known", [True, False], ids=["address-kept", "no-address"])
def test_the_address_of_a_former_record_is_never_stored_for_the_one_created_again(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, *, known: bool
) -> None:
    """Review 1 of #4243, with the real `overview` and really sealed records: a record that names no address is deleted
    and created again under its ID and version for another account, after the lists were read and before it is fetched.
    Only the address the hub keeps for the new record is written, and none when it keeps none."""
    former = sealed(hub, account, body(email=None))
    rid = add(hub, account.id, former)
    again = sealed(hub, account, body(TOKEN + "b", email=None), record_id=rid)
    key, found = account.cred_keys[1], state_of(hub)
    entry = {"id": rid, "kind": former["header"]["kind"], "version": 1, "sealed": [], "due": [], "owner_due": True}

    def keeps(email: str) -> Json:
        text = seal_owner_address(key, owner_id=account.id, epoch=1, record_id=rid, email=email)
        return {**entry, "address": {"epoch": 1, "sealed": text}}

    found.own_addresses = [keeps("former@example.com")]
    fetch = subscriptions.fetch

    def fetched(*args: Any) -> Any:
        found.records[rid]["record"] = again
        found.own_addresses = [keeps("other@example.com") if known else {**entry, "address": None}]
        return fetch(*args)

    monkeypatch.setattr(subscriptions, "fetch", fetched)
    code, answer = tool.run("subscriptions", "addresses")
    assert (code, answer["ok"]) == ((0, True) if known else (1, False)), answer
    assert [item["reason"] for item in answer["skipped"]] == ([] if known else ["needs_login"])
    assert [(item["step"], item["reason"], item["subscription_id"]) for item in answer.get("refused", [])] == (
        [] if known else [("address", "needs_login", rid)]
    )
    sent = [(put["version"], put["sig"], put["address"]["sealed"]) for put in found.address_puts]
    assert [(version, sig) for version, sig, _text in sent] == ([(1, again["sig"])] if known else [])
    for _version, _sig, text in sent:
        named = open_owner_address(key, owner_id=account.id, epoch=1, record_id=rid, sealed=text)
        assert named == "other@example.com"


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
    owner by ID, never by the member name, the pool names nobody."""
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


def own_login(hub: HubFake, user: User, kind: str, **extra: Any) -> str:
    """Seed the user's own primary login of the provider of `kind`; its ID."""
    if kind == PROGRAM_KIND:
        return second(hub, user, {**GPT, **extra})
    record = sealed(hub, user, body(email=GPT["email"], **extra))
    hub.credentials[(user.id, KIND)] = {"record": record, "version": 1}
    return str(record["header"]["id"])


def held(hub: HubFake, user: User, kind: str = PROGRAM_KIND) -> Json:
    """The user's own primary login of the provider of `kind` as the hub holds it, opened."""
    record = hub.credentials[(user.id, kind)]["record"]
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
        # a primary one adds its own name, a stored address its reason; every other field is every row's
        assert rows[other]["week_percent"] == 5.0
        assert set(rows[other]) == {*rows[first], "record_name", "address_fallback"}
    shown = {name: rows[other][name] for name in ("provider", "primary", "status", "note", "email", "title", "mailbox")}
    assert shown == {
        "provider": "openai",
        "primary": True,
        "status": "logged_in",
        "note": "n",
        "email": "gpt@example.com",
        "title": "gpt@example.com",
        "mailbox": None,
    }
    assert (rows[other]["record_name"], rows[other]["address_fallback"]) == ("Seat", "token_unreadable")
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


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("words", [("rename", "--name", "Seat"), ("note", "--note", "reviews")])
def test_the_first_name_of_the_own_login_waits_for_every_device_that_would_misread_it(
    tool: Tool, hub: HubFake, account: User, *, words: tuple[str, ...], kind: str
) -> None:
    """Review 1 of #4174: an older runner takes the first provider's primary record with a name or a note for a further
    one, and the own sessions there find no access. Nothing is written while such a device is there; it never misread
    the second provider's, whose record takes them as before."""
    _org, _wg, device = assign_device(tool, hub, account)
    state_of(hub).old_words.add(device)
    rid = own_login(hub, account, kind)
    before = held(hub, account, kind)
    code, found = tool.run("subscriptions", words[0], "--id", rid, *words[1:])
    if kind != KIND:
        assert (code, found["version"]) == (0, 2)
        return
    assert (code, found["error"], found["reason"]) == (1, "no_device", "own_words_device_outdated")
    assert found["devices"] == [device]
    assert "Nothing was changed" in found["next"]
    assert (held(hub, account, kind), state_of(hub).kind_puts) == (before, [])
    # a logout gives it no name, and is never held up
    assert tool.run("subscriptions", "logout", "--id", rid)[1]["status"] == "not_logged_in"
    state_of(hub).old_words.clear()
    assert tool.run("subscriptions", words[0], "--id", rid, *words[1:])[1]["version"] == 3


@pytest.mark.parametrize("kind", KINDS)
def test_the_own_login_of_either_provider_is_managed_by_its_id(
    tool: Tool, hub: HubFake, account: User, kind: str
) -> None:
    """PR-3381: `rename`, `note`, `logout` and `remove` take the own login of either provider by its ID; a login keeps
    its owner's words."""
    rid = own_login(hub, account, kind)
    login, page = held(hub, account, kind), LOGGED_OUT[kind][1]
    named = tool.run("subscriptions", "rename", "--id", rid, "--name", "Seat")[1]
    assert (named["subscription_id"], named["version"]) == (rid, 2)
    tool.run("subscriptions", "note", "--id", rid, "--note", "reviews")
    # the first name seals the owner's permission for the own sessions, in the body alone: a use in the request would
    # end the mark of the primary record
    own = {"pool": False, "orgs": [account.id]}
    assert held(hub, account, kind) == {**login, "name": "Seat", "note": "reviews", "use": own}
    assert not any("use" in put for put in state_of(hub).kind_puts)
    tool.run("subscriptions", "note", "--id", rid, "--clear")
    out = tool.run("subscriptions", "logout", "--id", rid)[1]
    assert (out["status"], out["revoke_at"]) == ("not_logged_in", page)
    # what each contract says of a record without a login: the first's keeps its kind, the second's why there is none
    left = {"kind": "setup_token"} if kind == KIND else {"relogin": "logged_out"}
    assert held(hub, account, kind) == {"name": "Seat", "email": "gpt@example.com", "use": own, **left}
    assert state_of(hub).puts == []  # the hub takes the user's primary record by its kind alone
    # the owner's words are no new login, the logout is none of them
    said = [put.get("same_login", False) for put in state_of(hub).kind_puts]
    assert said == [True, True, True, False]
    # the hub is told that the login ended; one that does not know the word takes it for a new login, so it brings the
    # account's address all the same (ADR-1892 section 6e)
    assert [put.get("logout", False) for put in state_of(hub).kind_puts] == [False, False, False, True]
    assert ["address" in put for put in state_of(hub).kind_puts] == [False, False, False, True]
    removed = tool.run("subscriptions", "remove", "--id", rid)[1]
    assert (removed["status"], removed["revoke_at"]) == ("removed", page)
    assert (account.id, kind) not in hub.credentials
    again = tool.run("subscriptions", "remove", "--id", rid)[1]
    assert (again["error"], "revoke_at" in again) == ("not_found", False)


@pytest.mark.parametrize("kind", KINDS)
def test_a_marked_login_without_its_last_note_gives_the_own_sessions_nothing_new(
    tool: Tool, hub: HubFake, account: User, kind: str
) -> None:
    """Review 2 of #4447: without a use the note alone keeps the first provider's record from the own sessions. Taking
    it away seals that nobody uses it; the second provider's serves them with the note and without it."""
    rid = own_login(hub, account, kind, note="measured only")
    login = {name: value for name, value in held(hub, account, kind).items() if name != "note"}
    assert tool.run("subscriptions", "note", "--id", rid, "--clear")[1]["version"] == 2
    nobody = {"use": {"pool": False, "orgs": []}} if kind == KIND else {}
    assert held(hub, account, kind) == {**login, **nobody}
    assert not any("use" in put for put in state_of(hub).kind_puts)


@pytest.mark.parametrize("command", [("rename", "--name", "Seat"), ("note", "--note", "reviews"), ("logout",)])
@pytest.mark.parametrize("kind", KINDS)
def test_an_older_hub_changes_no_own_login_of_either_provider(
    tool: Tool, hub: HubFake, account: User, *, command: tuple[str, ...], kind: str
) -> None:
    """Review 1 of #4243: such a hub takes the own login by its kind and does not compare its signature. The login is
    created again under its ID and version for another account before the tool answers the refusal: the write is never
    repeated without the signature, which would replace it. Of the second provider such a hub would also remove
    whatever login is there."""
    found = state_of(hub)
    found.older = True
    rid = own_login(hub, account, kind)
    other = {**held(hub, account, kind), "email": "other@example.com"}
    again = sealed(hub, account, other, kind=kind, record_id=rid)
    found.refused_field = lambda: hub.credentials.update({(account.id, kind): {"record": again, "version": 1}})
    refused = tool.run("subscriptions", *command, "--id", rid)[1]
    assert (refused["error"], refused["reason"]) == ("hub_refused", "signature_hub_outdated")
    assert "updated first" in refused["next"]
    assert ["expected_sig" in put for put in found.kind_puts] == [True] * len(found.kind_puts)
    assert held(hub, account, kind) == other
    removed = tool.run("subscriptions", "remove", "--id", rid)[1]
    if kind == KIND:  # which the hub knows by its ID, so it removes this one alone
        assert (removed["status"], (account.id, kind) in hub.credentials) == ("removed", False)
        return
    assert (removed["error"], removed["reason"]) == ("hub_refused", "removal_hub_outdated")
    # the logout is refused there as well, so it is no way out
    assert ("updated first" in removed["next"], "logout" in removed["next"]) == (True, False)
    assert held(hub, account, kind) == other


@pytest.mark.parametrize("kind", KINDS)
def test_a_name_never_gives_a_record_without_a_use_the_own_sessions(
    tool: Tool, hub: HubFake, account: User, kind: str
) -> None:
    """A record that has a name and no use may be a further one its owner only measures, which the hub names as the
    primary one: a further name or note seals no permission into it."""
    rid = own_login(hub, account, kind, name="Seat")
    tool.run("subscriptions", "rename", "--id", rid, "--name", "New")
    tool.run("subscriptions", "note", "--id", rid, "--note", "reviews")
    found = held(hub, account, kind)
    assert (found["name"], found["note"], "use" in found) == ("New", "reviews", False)


@pytest.mark.parametrize("kind", KINDS)
def test_a_chosen_use_replaces_the_permission_sealed_with_a_name(
    tool: Tool, hub: HubFake, account: User, kind: str
) -> None:
    """A chosen use ends the mark of the primary record, so the permission a name sealed for it ends as well: the own
    sessions stay as a use the write tells the hub, and with `--no-own` the record does not go on to say them."""
    rid = own_login(hub, account, kind)
    tool.run("subscriptions", "rename", "--id", rid, "--name", "Seat")
    row = {item["id"]: item for item in tool.run("subscriptions", "list")[1]["subscriptions"]}[rid]
    assert row["use"] == "own_sessions"  # shown as before
    chosen = tool.run("subscriptions", "use", "--id", rid, "--org", ORG)[1]["use"]
    assert chosen == {"pool": False, "orgs": [ORG], "own": True}
    assert state_of(hub).puts[-1]["use"] == {"pool": False, "orgs": sorted([ORG, account.id]), "own": True}


@pytest.mark.parametrize("kind", KINDS)
def test_a_chosen_use_without_the_own_sessions_ends_the_permission_sealed_with_a_name(
    tool: Tool, hub: HubFake, account: User, kind: str
) -> None:
    rid = own_login(hub, account, kind)
    tool.run("subscriptions", "rename", "--id", rid, "--name", "Seat")
    tool.run("subscriptions", "use", "--id", rid, "--no-own", "--org", ORG)
    assert state_of(hub).puts[-1]["use"] == {"pool": False, "orgs": [ORG]}


@pytest.mark.parametrize("kind", KINDS)
def test_the_logout_of_the_own_login_keeps_its_address_for_every_organization(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The hub takes it by its kind and ends the addresses stored before; the organizations beyond the ones a single
    request names get theirs right after it."""
    monkeypatch.setattr(subaddresses, "MAX_WRITE", 1)
    for name in ("Acme", "Beta"):
        team(tool, name)
    rid = own_login(hub, account, kind)
    assert tool.run("subscriptions", "logout", "--id", rid)[1]["status"] == "not_logged_in"
    found = state_of(hub)
    [first] = [item["org_id"] for item in found.kind_puts[-1]["addresses"]]
    assert [len(put["addresses"]) for put in found.address_puts] == [1, 1]
    members = {org.id for org in hub.orgs.values() if org.log.state.member(account.id) is not None}
    assert (len(members), found.sealed[rid]) == (3, members - {first})


@pytest.mark.parametrize("kind", KINDS)
def test_a_logout_whose_address_misses_an_organization_still_says_where_the_login_is_revoked(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Review 1 of #4258: the member key of one organization is not here. The logout is stored and that organization is
    named, and the answer keeps what the owner needs to end the login at its provider."""
    acme = team(tool, "Acme")
    rid = own_login(hub, account, kind)
    key = subaddresses.Opener.key
    monkeypatch.setattr(
        subaddresses.Opener, "key", lambda opener, org, epoch: None if org == acme else key(opener, org, epoch)
    )
    code, out = tool.run("subscriptions", "logout", "--id", rid)
    assert (code, out["reason"]) == (1, "addresses_incomplete")
    assert out["addresses_incomplete"] == [{"id": rid, "orgs": [acme], "cause": "no_key"}]
    assert (out["status"], out["revoke_at"]) == ("not_logged_in", LOGGED_OUT[kind][1])
    assert (out["subscription_id"], out["version"]) == (rid, 2)
    left = {"kind": "setup_token"} if kind == KIND else {"relogin": "logged_out"}
    assert held(hub, account, kind) == {"email": "gpt@example.com", **left}


@each_kind()
@pytest.mark.parametrize("failing", ["organizations", "addresses"])
def test_a_request_that_fails_after_a_stored_logout_never_hides_it(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, *, subscription_kind: str, failing: str
) -> None:
    """Review 2 of #4258: the organizations are read before the write, and the command never asks for them after it.
    The catch-up wrapping that follows every writing command does (`upkeep.follow_up`), and its failure stands in
    `upkeep` beside the whole result. When storing the remaining addresses and reading what is due fail, the logout is
    reported as stored, and each organization with why its address is missing: one whose member key is not here never as
    one of the refused request."""
    monkeypatch.setattr(subaddresses, "MAX_WRITE", 1)
    acme, _beta = team(tool, "Acme"), team(tool, "Beta")
    rid, found, key = own_login(hub, account, subscription_kind), state_of(hub), subaddresses.Opener.key
    refused = {"organizations": "/v1/me", "addresses": "/v1/me/subscriptions"}[failing]
    after: list[str] = []
    by_command: list[list[str]] = []
    follow_up = upkeep.follow_up

    def refuse(_body: Any, request: Request) -> tuple[int, Any] | None:
        if not found.kind_puts:
            return None
        after.append(request.path)
        return 403, {"error": "forbidden"}

    def followed(opened: Account, report: Json) -> None:
        by_command.append(list(after))  # the command itself is done: what was asked until here is its own
        follow_up(opened, report)

    hub.hooks[("GET", refused)] = refuse
    monkeypatch.setattr(upkeep, "follow_up", followed)
    if failing == "addresses":
        found.refuse_addresses = 1
        monkeypatch.setattr(
            subaddresses.Opener, "key", lambda opener, org, epoch: None if org == acme else key(opener, org, epoch)
        )
    code, out = tool.run("subscriptions", "logout", "--id", rid)
    assert (out["status"], out["revoke_at"]) == ("not_logged_in", LOGGED_OUT[subscription_kind][1]), out
    assert (out["subscription_id"], out["version"]) == (rid, 2)
    [first] = [item["org_id"] for item in found.kind_puts[-1]["addresses"]]
    members = {org.id for org in hub.orgs.values() if org.log.state.member(account.id) is not None}
    if failing == "organizations":
        assert (code, by_command, found.sealed[rid]) == (1, [[]], members - {first})
        assert [error["step"] for error in out["upkeep"]["errors"]] == ["orgs"]
        assert (out["error"], [item["step"] for item in out["refused"]]) == ("partly_refused", ["upkeep.orgs"])
        return
    assert (code, out["reason"], len(after)) == (1, "addresses_incomplete", 1)
    [other] = members - {first, acme}
    assert {item["cause"]: (item["id"], item["orgs"]) for item in out["addresses_incomplete"]} == {
        "no_key": (rid, [acme]),
        "forbidden": (rid, [other]),
    }


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("cause", ["no_key", "log_chain"])
@pytest.mark.parametrize("due", [True, False])
def test_an_organization_the_step_before_a_login_leaves_out_is_named_after_it(  # noqa: PLR0917
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, kind: str, cause: str, due: bool
) -> None:
    """Review 2 of #4258: the hub keeps the address of a record whose body names none, so a login that names the same
    one brings no address itself. An organization whose member key is not here, or whose log cannot be read, was left
    out before the login; it is compared with what the hub names due after it."""
    acme, email = team(tool, "Acme"), "kept@example.com"
    content = login_of(kind, email=None)
    if kind == PROGRAM_KIND:
        del content["email"]
    rid, found = add(hub, account.id, sealed(hub, account, content, kind=kind)), state_of(hub)
    text = seal_owner_address(account.cred_keys[1], owner_id=account.id, epoch=1, record_id=rid, email=email)
    entry = {"id": rid, "kind": kind, "version": 1, "sealed": [], "due": [acme] if due else [], "owner_due": False}
    found.own_addresses = [{**entry, "address": {"epoch": 1, "sealed": text}}]
    key, epoch_of = subaddresses.Opener.key, subaddresses._epoch
    if cause == "no_key":
        monkeypatch.setattr(
            subaddresses.Opener, "key", lambda opener, org, epoch: None if org == acme else key(opener, org, epoch)
        )
    else:
        monkeypatch.setattr(
            subaddresses, "_epoch", lambda reader, org: "log_chain" if org == acme else epoch_of(reader, org)
        )
    reader = Account.open(Home.from_env(tool.env))
    try:
        if due:
            with pytest.raises(PlatformError) as refused:
                subscriptions.change(reader, rid, lambda login: login.update(email=email))
            entries = [{"id": rid, "orgs": [acme], "cause": cause}]
            assert refused.value.fields == {
                "subscription_id": rid,
                "version": 2,
                "reason": "addresses_incomplete",
                "addresses_incomplete": entries,
            }
        else:
            stored_now = subscriptions.change(reader, rid, lambda login: login.update(email=email))
            assert stored_now == {"subscription_id": rid, "version": 2}
    finally:
        reader.close()
    [put] = found.puts
    assert (stored(hub, account, rid)["email"], {"address", "addresses"} & set(put)) == (email, set())
    assert all(item["org_id"] != acme for sent in found.address_puts for item in sent["addresses"])


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("meanwhile", ["renewed", "created-again", "unreadable"])
def test_a_login_by_its_kind_is_repeated_only_over_a_later_version_of_the_record_it_read(
    tool: Tool, hub: HubFake, account: User, *, kind: str, meanwhile: str
) -> None:
    """Review 2 of #4258: the first write meets `version_conflict`. A renewal of the login is written over with the
    owner's words kept; a record created again under the same ID for another account, and one that does not open, stay
    as they are, although their ID and signature are the ones the hub holds by then."""
    words: Json = {"name": "Seat", "use": {"pool": False, "orgs": [account.id]}}
    own_login(hub, account, kind, **words)
    row = hub.credentials[(account.id, kind)]
    login, rid = held(hub, account, kind), row["record"]["header"]["id"]
    version = 1 if meanwhile == "created-again" else 2
    email = "other@example.com" if meanwhile == "created-again" else login["email"]
    content = {**login, "token": "another-token", "email": email}
    again = sealed(hub, account, content, kind=kind, record_id=rid, version=version)
    if meanwhile == "unreadable":
        again = {**again, "sig": again["sig"][::-1]}
    sent: list[Json] = []

    def conflict(put: Any, _request: Request) -> tuple[int, Any] | None:
        sent.append(put)
        if len(sent) > 1:
            return None
        hub.credentials[(account.id, kind)] = {"record": again, "version": version}
        return 409, {"error": "version_conflict"}

    hub.hooks[("PUT", f"/v1/me/credentials/{kind}")] = conflict
    new = {name: value for name, value in {**login, "token": "new-token"}.items() if name not in words}
    writer = Account.open(Home.from_env(tool.env))
    try:
        if meanwhile == "renewed":
            assert put_record(writer, kind, new) == {"stored": True, "version": 3}
        else:
            with pytest.raises(PlatformError) as refused:
                put_record(writer, kind, new)
            assert refused.value.fields == {"hub_error": "version_conflict", "reason": "subscription_replaced"}
    finally:
        writer.close()
    if meanwhile == "renewed":
        assert (sent[1]["expected_sig"], held(hub, account, kind)) == (again["sig"], {**new, **words})
    else:
        assert (len(sent), hub.credentials[(account.id, kind)]["record"]) == (1, again)


AHEAD, BEHIND = "2999-01-01T00:00:00.000Z", "2026-01-01T00:00:00.000Z"
"""The signed times of a clock that ran far ahead and of a version from long ago."""


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("before", [AHEAD, BEHIND])
def test_a_change_is_never_signed_before_the_version_it_replaces(
    tool: Tool, hub: HubFake, account: User, *, kind: str, before: str
) -> None:
    """Review 1 of #4265: a device refuses what was signed before the login that was stored again, so a release that is
    withdrawn after a version of a clock that ran ahead has to name that time; else it is the own time."""
    rid = add(hub, account.id, sealed(hub, account, login_of(kind, name="Team"), kind=kind, ts=before))
    changes = (("use", "--measure"), ("rename", "--name", "New"), ("logout",))
    for version, (command, *options) in enumerate(changes, start=2):
        code, done = tool.run("subscriptions", command, "--id", rid, *options)
        assert (code, done.get("version")) == (0, version), done
        ts = state_of(hub).records[rid]["record"]["header"]["ts"]
        assert ts == AHEAD if before == AHEAD else BEHIND < ts <= now_ms_text()


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("stored_as", ["ahead", "closed", "behind", "forged", "none"])
def test_a_login_by_its_kind_is_never_signed_before_the_one_it_replaces(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, *, kind: str, stored_as: str
) -> None:
    """Also over a record whose author is known but which does not open here (`closed`). A time nobody signed counts for
    nothing (`forged`), and a first login has the own time. The author's key is looked up once at most: a membership
    that changes after it cannot take a verified time away (Review 2 of #4274)."""
    known = credentials.author_key
    asked: list[object] = []

    def once(reader: Account, author: object) -> bytes | None:
        asked.append(author)
        return known(reader, author) if len(asked) == 1 else None

    monkeypatch.setattr(credentials, "author_key", once)
    rid = own_login(hub, account, kind)
    login = held(hub, account, kind)
    key = b"w" * 32 if stored_as == "closed" else None
    ts = BEHIND if stored_as == "behind" else AHEAD
    record = sealed(hub, account, login, kind=kind, record_id=rid, ts=ts, key=key)
    if stored_as == "forged":
        record = {**record, "sig": record["sig"][::-1]}
    hub.credentials[(account.id, kind)] = {"record": record, "version": 1}
    if stored_as == "none":
        del hub.credentials[(account.id, kind)]
    writer = Account.open(Home.from_env(tool.env))
    try:
        written = put_record(writer, kind, {**login, "token": "new-token"})
    finally:
        writer.close()
    assert written == {"stored": True, "version": 1 if stored_as == "none" else 2}
    signed = hub.credentials[(account.id, kind)]["record"]["header"]["ts"]
    assert signed == AHEAD if stored_as in {"ahead", "closed"} else BEHIND < signed <= now_ms_text()
    assert len(asked) == (1 if stored_as in {"closed", "forged"} else 0)


@BOTH
def test_a_pasted_login_whose_address_misses_an_organization_names_what_is_stored(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, *, program: Program
) -> None:
    acme, key = team(tool, "Acme"), subaddresses.Opener.key
    monkeypatch.setattr(
        subaddresses.Opener, "key", lambda opener, org, epoch: None if org == acme else key(opener, org, epoch)
    )
    family = BY_KIND[program.kind].family
    argv = ("credentials", "set-subscription", "--family", family, "--email", "gpt@example.com")
    code, out = tool.run(*argv, stdin="pasted-token")
    assert (code, out["stored"], out["version"], out["kind"]) == (1, True, 1, program.kind)
    rid = hub.credentials[(account.id, program.kind)]["record"]["header"]["id"]
    assert out["addresses_incomplete"] == [{"id": rid, "orgs": [acme], "cause": "no_key"}]


@BOTH
@pytest.mark.parametrize("form", onelist.FORMS)
def test_the_own_login_of_either_provider_is_logged_in_again_by_its_id(
    tool: Tool, hub: HubFake, account: User, *, form: str, program: Program
) -> None:
    """The user's primary login of either provider by its ID, for a device that takes the options, because an older one
    drops the record's mailbox; the automatic one names its mode. The first program's names the ID, which a runner that
    does not keep the record's words refuses; the second one's is the plain login of that record."""
    state_of(hub).older = form == "older-hub"
    _org, _wg, device = assign_device(tool, hub, account)
    runs_both(hub, device, side=False)
    relay(hub).script[program.request] = [[(program.authorize, False)]]
    rid = own_login(hub, account, program.kind)
    assert tool.run("subscriptions", "login", "--id", rid)[1]["reason"] == "device_outdated"
    runs_both(hub, device)
    code, started = tool.run("subscriptions", "login", "--id", rid, "--wait", "5")
    assert code == 0, started
    assert (started["subscription_id"], started["step"]) == (rid, "authorize")
    plain = {"kind": PROGRAM_KIND}
    assert opened(hub, started["request_id"]) == (program.root(rid) if program is FIRST else plain)
    relay(hub).script[program.request] = [[({"step": "done", "email": "gpt@example.com"}, True)]]
    again = tool.run("subscriptions", "login", "--id", rid, "--automatic", "--wait", "5")[1]
    assert (again["subscription_id"], again["step"]) == (rid, "done")
    # `extended`: a check for humans waits for the user instead of ending the automatic login
    unnamed = {**plain, "mode": "automatic", "extended": True}
    assert opened(hub, again["request_id"]) == (program.root(rid, mode="automatic") if program is FIRST else unnamed)


def test_the_re_seal_after_a_rotation_takes_a_further_login_of_either_provider(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`resign_replaced` seals a further record of a replaced agent again by its own kind (PR-3381)."""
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

    def change(_account: Account, record_id: str, edit: Any, _resigner: Any, *, program_edit: Any = None) -> Json:
        assert program_edit is None  # one edit for either provider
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


@each_kind()
def test_the_re_seal_takes_a_time_a_replaced_agent_carried_over(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, subscription_kind: str
) -> None:
    """Review 1 of #4274: the agent signed its version with the time of the one it replaced, whose clock ran far ahead,
    and was replaced itself. Its record is sealed again and keeps that time, so no login is lost."""
    agent, login = uuid7(), login_of(subscription_kind, name="Team")
    rid = add(hub, account.id, sealed(hub, account, login, kind=subscription_kind, author=agent, ts=AHEAD))
    ended = Replaced(account.identity.sig_public(), parse_time(BEHIND))
    monkeypatch.setattr(Resigner, "replaced", lambda _self: {agent: ended})
    monkeypatch.setattr(Resigner, "vouched", lambda _self: {1})
    writer = Account.open(Home.from_env(tool.env))
    try:
        assert subscriptions.resign_replaced(writer, Resigner(writer)) == 1
        actor = writer.actor
    finally:
        writer.close()
    header = state_of(hub).records[rid]["record"]["header"]
    assert (header["author"], header["version"], header["ts"]) == (actor, 2, AHEAD)
    assert stored(hub, account, rid) == login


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


def test_no_help_and_no_next_step_speaks_of_a_first_or_a_second_program() -> None:
    """A subscription is named by its provider, everywhere in the help and in the step after an error (owner order of
    2026-12-27)."""

    def helps(parser: Any) -> Iterator[str]:
        for action in parser._actions:
            yield str(action.help)
            if isinstance(action.choices, dict):
                yield from (str(found.help) for found in action._choices_actions)
                for child in action.choices.values():
                    yield from helps(child)

    steps = [*errors.NEXT.values(), *errors.NEXT_FOR_ORG.values(), *errors.NEXT_FOR_REASON.values()]
    named = re.compile(r"\b(first|second) (agent )?program\b")
    assert [text for text in [*helps(cli.build_parser()), *steps] if named.search(text)] == []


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
    """ADR-082 section 9.14 (`resign_replaced`; what it re-signs is in `realhub/test_replaced_agent_realhub.py`): the
    primary record is the rotation's, a record that verifies is not written, one that does not open with the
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


OWN_BOX: Json = {
    "imap_host": "imap.example.com",
    "imap_port": 993,
    "imap_user": "team",
    "imap_password": "mail-password",
    "email": "team@example.com",
}
LOGGED_OUT: dict[str, tuple[Json, str]] = {
    KIND: (
        {"email": "team@example.com", "kind": "setup_token", "name": "New", "mailbox": OWN_BOX},
        subscriptions.REVOKE_AT,
    ),
    PROGRAM_KIND: (
        {"email": "team@example.com", "relogin": "logged_out", "name": "New", "mailbox": OWN_BOX},
        subscriptions.PROGRAM_REVOKE_AT,
    ),
}
"""What a logged-out subscription of each program keeps, and the page that ends its login."""


def login_of(kind: str, **extra: Any) -> Json:
    """The body of a subscription of either program."""
    found = body(**extra)
    if kind == PROGRAM_KIND:
        del found["kind"]
    return found


def naming_plan(kind: str) -> Json:
    """The fields with which a login of the provider names its plan: Claude's record holds it, a ChatGPT login's access
    token does (a JWT whose signature nothing here verifies)."""
    if kind == KIND:
        return {"subscription_type": "max", "rate_limit_tier": "default_claude_max_20x"}
    claims = {program_account.AUTH_CLAIM: {"chatgpt_plan_type": "pro"}}
    return {"token": f"header.{b64u_encode(json.dumps(claims).encode())}.signature"}


@each_kind()
def test_the_list_names_the_plan_of_a_login_and_says_when_it_is_not_known(
    tool: Tool, hub: HubFake, account: User, subscription_kind: str
) -> None:
    login = body_of(subscription_kind) | {"email": "team@example.com"}
    silent = {key: value for key, value in login.items() if key not in ("subscription_type", "rate_limit_tier")}
    named, unknown = (
        add(hub, account.id, sealed(hub, account, content, kind=subscription_kind))
        for content in (silent | naming_plan(subscription_kind), silent)
    )
    code, listed = tool.run("subscriptions", "list")
    assert code == 0, listed
    plans = {item["id"]: item["plan"] for item in listed["subscriptions"]}
    assert (
        plans[named]
        == {
            KIND: {"type": "max", "tier": "default_claude_max_20x"},
            PROGRAM_KIND: {"type": "pro", "tier": None},
        }[subscription_kind]
    )
    assert plans[unknown] == {"type": "unknown", "tier": None}


@each_kind()
def test_a_plan_is_read_only_where_the_provider_names_it(
    tool: Tool, hub: HubFake, account: User, subscription_kind: str
) -> None:
    """The same token under both kinds: only a ChatGPT login names its plan there; a stored tier is kept."""
    login = body_of(subscription_kind) | {"email": "team@example.com"} | naming_plan(PROGRAM_KIND)
    login.pop("subscription_type", None)
    login.pop("rate_limit_tier", None)
    tier = "default_claude_max_20x" if subscription_kind == KIND else None
    if tier is not None:
        login["rate_limit_tier"] = tier
    held = add(hub, account.id, sealed(hub, account, login, kind=subscription_kind))
    code, listed = tool.run("subscriptions", "list")
    assert code == 0, listed
    [plan] = [item["plan"] for item in listed["subscriptions"] if item["id"] == held]
    assert plan == {"type": {KIND: "unknown", PROGRAM_KIND: "pro"}[subscription_kind], "tier": tier}


@pytest.mark.parametrize("kind", KINDS)
def test_rename_note_logout_and_remove_seal_the_record_again(
    tool: Tool, hub: HubFake, account: User, kind: str
) -> None:
    kept, page = LOGGED_OUT[kind]
    content = login_of(kind, name="Old", note="n", mailbox=OWN_BOX)
    record_id = add(hub, account.id, sealed(hub, account, content, kind=kind))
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
    # the hub cannot open the record: each write says what became of the login, the one after a conflict as well
    said = [(put.get("same_login"), put.get("logout")) for put in state_of(hub).puts]
    assert said == [*[(True, None)] * 3, *[(None, True)] * 2]
    state_of(hub).conflicts = 2
    assert tool.run("subscriptions", "rename", "--id", record_id, "--name", "X")[1]["hub_error"] == "version_conflict"
    for argv in (
        ("note", "--id", record_id),
        ("note", "--id", record_id, "--note", "a", "--clear"),
        ("rename", "--id", record_id, "--name", ""),
    ):
        assert tool.run("subscriptions", *argv)[1]["error"] == "invalid_argument", argv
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
    assert tool.run("subscriptions", "remove", "--id", record_id)[1]["error"] == "not_found"
    state_of(hub).refuse_delete = True
    assert tool.run("subscriptions", "remove", "--id", broken)[1]["hub_error"] == "forbidden"


CHANGES: dict[str, tuple[str, ...]] = {
    "logout": (),
    "rename": ("--name", "New"),
    "note": ("--note", "new"),
    "use": ("--org", ORG),
    "mailbox": ("--clear",),
}
"""Every change of a stored record that opens it, with its options."""


def _swapped_at_the_write(hub: HubFake, record_id: str, record: Json) -> None:
    """`record` takes the place of the stored one right before the hub answers the next write of it."""
    waiting = [record]

    def swap(_body: Any, _request: Any) -> None:
        if waiting:
            state_of(hub).records[record_id]["record"] = waiting.pop()

    hub.hooks[("PUT", f"/v1/subscriptions/{record_id}")] = swap


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("version", [1, 2])
def test_a_record_created_again_under_the_id_is_never_changed(  # noqa: PLR0917
    tool: Tool, hub: HubFake, account: User, kind: str, change: str, version: int
) -> None:
    """Review 2 of #4243, finding 2: the record is deleted and created again under its ID for another account between
    the read and the write, at the same or a higher version. The change was asked for the former one, so it ends."""
    record_id = add(hub, account.id, sealed(hub, account, login_of(kind, name="Team"), kind=kind))
    other = login_of(kind, name="Other", email="other@example.com", token=TOKEN + "b")
    again = sealed(hub, account, other, kind=kind, record_id=record_id, version=version)
    _swapped_at_the_write(hub, record_id, again)
    code, refused = tool.run("subscriptions", change, "--id", record_id, *CHANGES[change])
    assert (code, refused["error"], refused["reason"]) == (1, "hub_refused", "subscription_replaced"), refused
    assert "nothing was written to it" in refused["next"]
    assert (state_of(hub).records[record_id]["record"], len(state_of(hub).puts)) == (again, 1)


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("later", ["renewed", "reworded"])
def test_a_later_version_of_the_same_record_takes_the_change(  # noqa: PLR0917
    tool: Tool, hub: HubFake, account: User, kind: str, change: str, later: str
) -> None:
    """A renewal of the login or a change of its owner's words meanwhile: the change is made to the newer version, and
    nothing of that one is lost."""
    login = login_of(kind, name="Team")
    record_id = add(hub, account.id, sealed(hub, account, login, kind=kind))
    newer = {**login, "token": TOKEN + "b"} if later == "renewed" else {**login, "note": "kept"}
    _swapped_at_the_write(hub, record_id, sealed(hub, account, newer, kind=kind, record_id=record_id, version=2))
    code, done = tool.run("subscriptions", change, "--id", record_id, *CHANGES[change])
    assert (code, done.get("version")) == (0, 3), done
    found = stored(hub, account, record_id)
    assert found.get("token") == (None if change == "logout" else newer["token"])
    assert change == "note" or found.get("note") == newer.get("note")


def test_only_a_later_version_of_the_same_login_or_account_continues_a_record() -> None:
    def token(account: str) -> str:
        claims = {program_account.AUTH_CLAIM: {"chatgpt_account_id": account}}
        return f"header.{b64u_encode(json.dumps(claims).encode())}.signature"

    def read(content: Json, version: int, sig: str = "b", kind: str = PROGRAM_KIND) -> subscriptions.ReadRecord:
        return subscriptions.read_record(kind, (version, sig), content)

    login = {"token": token("one"), "email": "seat@example.com"}
    before = read(login, 3, "a")
    assert subscriptions.continues(before, read(login, 3, "a"))
    for later in (login, {**login, "name": "x"}, {**login, "token": "renewed"}, {**login, "email": "Seat@Example.com"}):
        assert subscriptions.continues(before, read(later, 4)), later
        # the same version of another signature, or an earlier one, is another record
        assert not subscriptions.continues(before, read(later, 3)), later
        assert not subscriptions.continues(before, read(later, 1)), later
    for other in ({**login, "token": token("two")}, {"token": "x", "email": "other@example.com"}, {"token": "x"}):
        assert not subscriptions.continues(before, read(other, 4)), other
    assert not subscriptions.continues(before, read(login, 4, kind=KIND))
    # nobody can say that a record that names neither a login nor an address is the same one
    nobody = {"relogin": "logged_out"}
    assert not subscriptions.continues(read(nobody, 1, "a"), read(nobody, 2))


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("replaced", [0, 1, 2])
def test_the_mirrored_use_counts_only_for_the_record_that_was_opened(  # noqa: PLR0917
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, kind: str, replaced: int
) -> None:
    """Review 2 of #4243, finding 4: a record that seals no use is shown with the hub's mirror of it, unless the record
    was deleted and created again after the list was read - before it is opened (1) or right after it (2)."""
    record_id = add(hub, account.id, sealed(hub, account, login_of(kind, name="Team"), kind=kind))
    again = sealed(hub, account, login_of(kind, name="Again"), kind=kind, record_id=record_id)
    serving, found = {"pool": True, "orgs": []}, state_of(hub)
    found.uses[record_id] = serving
    fetches: list[int] = []
    fetch = subscriptions.fetch

    def fetched(*args: Any) -> Any:
        fetches.append(len(fetches) + 1)
        if len(fetches) == replaced:
            found.records[record_id]["record"] = again
            found.uses.clear()
        return fetch(*args)

    monkeypatch.setattr(subscriptions, "fetch", fetched)
    code, listed = tool.run("subscriptions", "list")
    assert code == 0, listed
    [row] = listed["subscriptions"]
    assert row["use"] == ({"pool": False, "orgs": []} if replaced else serving)


@pytest.mark.parametrize("kind", KINDS)
def test_a_mark_that_ends_before_the_record_is_opened_names_neither_its_use_nor_its_name(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Review 1 of #4258: the list names the primary record, then its owner chooses its use, which ends the mark, and
    only then it is opened. The row shows what was opened, never the own sessions of the row read before."""
    record_id, serving, found = uuid7(), {"pool": True, "orgs": []}, state_of(hub)
    primary = sealed(hub, account, login_of(kind, name="Team"), kind=kind, record_id=record_id)
    chosen = login_of(kind, name="Team", use=serving)
    later = sealed(hub, account, chosen, kind=kind, record_id=record_id, version=2)
    hub.credentials[(account.id, kind)] = {"record": primary, "version": 1}
    fetch = subscriptions.fetch

    def fetched(*args: Any) -> Any:
        if hub.credentials.pop((account.id, kind), None) is not None:
            found.records[record_id] = {"owner_id": account.id, "record": later}
        return fetch(*args)

    monkeypatch.setattr(subscriptions, "fetch", fetched)
    code, listed = tool.run("subscriptions", "list")
    assert code == 0, listed
    [row] = listed["subscriptions"]
    assert (row["id"], row["primary"], row["name"], row["use"]) == (record_id, False, "Team", serving)
    assert "record_name" not in row


@pytest.mark.parametrize("kind", KINDS)
def test_the_address_command_opens_a_record_the_list_leaves_out(
    tool: Tool, hub: HubFake, account: User, kind: str
) -> None:
    """Review 2 of #4243, finding 6: `own_addresses` names every own record, the list not the one before its first
    measurement; it is opened by its ID and stored for its owner and the organization, and one that is gone is passed
    over."""
    acme = team(tool, "Acme")
    record = sealed(hub, account, login_of(kind), kind=kind)
    record_id = add(hub, account.id, record)
    found = state_of(hub)
    found.unlisted.add(record_id)
    entry = {"kind": kind, "version": 1, "address": None, "owner_due": True, "sealed": [], "due": [acme]}
    found.own_addresses = [{**entry, "id": record_id}, {**entry, "id": uuid7()}]
    code, answer = tool.run("subscriptions", "addresses")
    assert (code, answer["skipped"]) == (0, []), answer
    assert [(item["id"], item["orgs"], item["own"]) for item in answer["written"]] == [(record_id, [acme], True)]
    [put] = found.address_puts
    assert (put["version"], put["sig"]) == (1, record["sig"])
    key, blob = account.cred_keys[1], put["address"]["sealed"]
    named = open_owner_address(key, owner_id=account.id, epoch=1, record_id=record_id, sealed=blob)
    assert (named, [_opened_for(tool, record_id, item) for item in put["addresses"]]) == (
        "team@example.com",
        [(acme, "team@example.com")],
    )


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
def test_a_use_for_the_own_sessions_is_shown_as_one_and_stays(
    tool: Tool, hub: HubFake, account: User, kind: str
) -> None:
    """ADR-1882, "Built: the own sessions as a use": the user in `orgs` is no organization to the tool, and naming other
    ones takes the own sessions away from nobody; only `--no-own` and `--measure` end them. The write that gives them
    says so to the hub (`own`), and no other one does."""
    login = login_of(kind, name="Team", use={"pool": False, "orgs": [account.id]})
    record_id = add(hub, account.id, sealed(hub, account, login, kind=kind))
    listed = {item["id"]: item for item in tool.run("subscriptions", "list")[1]["subscriptions"]}
    assert listed[record_id]["use"] == {"pool": False, "own": True, "orgs": []}
    done = tool.run("subscriptions", "use", "--id", record_id, "--org", ORG)[1]
    assert done["use"] == {"pool": False, "own": True, "orgs": [ORG]}
    kept = {"pool": False, "orgs": sorted([ORG, account.id])}
    assert (stored(hub, account, record_id)["use"], state_of(hub).puts[-1]["use"]) == (kept, kept)
    # with them the use names one ID more than the organizations: the bound holds for both together
    many = [part for _ in range(MAX_ORGS) for part in ("--org", uuid7())]
    assert tool.run("subscriptions", "use", "--id", record_id, *many)[1]["reason"] == "use"
    assert stored(hub, account, record_id)["use"] == kept
    ended = tool.run("subscriptions", "use", "--id", record_id, "--org", ORG, "--no-own")[1]
    assert ended["use"] == state_of(hub).puts[-1]["use"] == {"pool": False, "orgs": [ORG]}
    given = tool.run("subscriptions", "use", "--id", record_id, "--own")[1]
    assert given["use"] == {"pool": False, "own": True, "orgs": []}
    alone = {"pool": False, "orgs": [account.id]}
    assert (stored(hub, account, record_id)["use"], state_of(hub).puts[-1]["use"]) == (alone, {**alone, "own": True})
    assert tool.run("subscriptions", "use", "--id", record_id, "--measure")[1]["use"] == {"pool": False, "orgs": []}
    assert stored(hub, account, record_id)["use"] == {"pool": False, "orgs": []}
    for argv in (("--measure", "--own"), ("--no-own",)):
        assert tool.run("subscriptions", "use", "--id", record_id, *argv)[1]["reason"] == "use", argv


@BOTH
def test_the_own_id_is_no_organization_to_release_a_subscription_to(
    tool: Tool, hub: HubFake, account: User, program: Program
) -> None:
    """It stands for the own sessions, which only `use --own` gives, so it is refused before anything is sent."""
    login = login_of(program.kind, name="Team", use={"pool": False, "orgs": [ORG]})
    record_id = add(hub, account.id, sealed(hub, account, login, kind=program.kind))
    entries = json.dumps([program.entry(name="a"), program.entry(name="b", orgs=[ORG, account.id])])
    for argv, stdin, entry in (
        (("use", "--id", record_id, "--org", ORG, "--org", account.id), "", None),
        (("use", "--id", record_id, "--own", "--org", account.id), "", None),
        (("add", "--name", "x", *program.flag, "--org", account.id), "", None),
        (("add-many", "--file", "-"), entries, 1),
    ):
        refused = tool.run("subscriptions", *argv, stdin=stdin)[1]
        assert (refused["error"], refused["reason"]) == ("invalid_argument", "use"), argv
        assert refused.get("entry") == entry, argv
    assert state_of(hub).puts == []
    assert stored(hub, account, record_id)["use"] == {"pool": False, "orgs": [ORG]}


@pytest.mark.parametrize(
    ("kind", "words"),
    [
        *((kind, {"use": {"pool": pool, "orgs": []}}) for kind in KINDS for pool in (False, True)),
        ("claude_subscription", {"name": "Team"}),  # a runner takes one with a name and no use for one that is measured
    ],
)
def test_a_first_record_that_leaves_the_own_sessions_out_gets_them_only_when_named(
    tool: Tool, hub: HubFake, account: User, kind: str, words: dict[str, Any]
) -> None:
    """The mark stands for the own sessions only where the record serves them (`credentials.serves_own`)."""
    record = sealed(hub, account, login_of(kind, **words), kind=kind)
    record_id = record["header"]["id"]
    for argv, own in (([], False), (["--own"], True)):
        state_of(hub).records.pop(record_id, None)
        hub.credentials[(account.id, kind)] = {"record": record, "version": 1}
        done = tool.run("subscriptions", "use", "--id", record_id, "--org", ORG, *argv)[1]
        assert done["use"] == {"pool": False, **({"own": True} if own else {}), "orgs": [ORG]}
        use = {"pool": False, "orgs": sorted([ORG, account.id]) if own else [ORG]}
        assert state_of(hub).puts[-1]["use"] == {**use, **({"own": True} if own else {})}
        assert stored(hub, account, record_id)["use"] == use


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("own", [False, True], ids=["left-out", "served"])
@pytest.mark.parametrize("pool", [False, True], ids=["alone", "pool"])
def test_the_list_names_whom_the_first_record_serves(
    tool: Tool, hub: HubFake, account: User, *, kind: str, own: bool, pool: bool
) -> None:
    """Review 1 of #4447: `own_sessions` stands only for a record that serves them and nobody else. Else whoever names
    the use anew, as the answer of a login asks for, would end a release the list hid."""
    use = {"pool": pool, "orgs": [account.id] if own else []}
    record = sealed(hub, account, login_of(kind, use=use), kind=kind)
    hub.credentials[(account.id, kind)] = {"record": record, "version": 1}
    rows = {item["id"]: item for item in tool.run("subscriptions", "list")[1]["subscriptions"]}
    shown = {"pool": pool, "orgs": [], **({"own": True} if own else {})}
    assert rows[record["header"]["id"]]["use"] == ("own_sessions" if own and not pool else shown)


@pytest.mark.parametrize("kind", KINDS)
def test_the_first_record_gets_its_use_like_every_other_one(tool: Tool, hub: HubFake, account: User, kind: str) -> None:
    """No record of a person is excepted from its use (ADR-1882, amendment of 2026-12-28): the one stored first is
    written by its ID with the use, keeps its login and is one like any other after it. The own sessions it served by
    its mark stay a use of it until `--no-own`."""
    login = login_of(kind)
    record = sealed(hub, account, login, kind=kind)
    record_id = record["header"]["id"]
    hub.credentials[(account.id, kind)] = {"record": record, "version": 1}
    state_of(hub).renewal_running = True
    refused = tool.run("subscriptions", "use", "--id", record_id, "--org", ORG)[1]
    assert (refused["hub_error"], refused["reason"]) == ("conflict", "renewal_running")
    assert "once the renewal is stored" in refused["next"]
    assert "minutes" not in refused["next"], "nobody knows how long a device takes"
    state_of(hub).renewal_running = False
    done = tool.run("subscriptions", "use", "--id", record_id, "--org", ORG)[1]
    assert (done["version"], done["use"]) == (2, {"pool": False, "own": True, "orgs": [ORG]})
    both = {"pool": False, "orgs": sorted([ORG, account.id])}
    assert state_of(hub).puts[-1]["use"] == {**both, "own": True}
    assert state_of(hub).kind_puts == []
    assert stored(hub, account, record_id) == {**login, "use": both}
    assert (account.id, kind) not in hub.credentials
    tool.run("subscriptions", "rename", "--id", record_id, "--name", "Team")
    assert stored(hub, account, record_id)["name"] == "Team"
    assert state_of(hub).puts[-1]["use"] == both


@pytest.mark.parametrize("kind", KINDS)
def test_the_first_record_loses_the_own_sessions_only_when_asked(
    tool: Tool, hub: HubFake, account: User, kind: str
) -> None:
    record = sealed(hub, account, login_of(kind), kind=kind)
    hub.credentials[(account.id, kind)] = {"record": record, "version": 1}
    done = tool.run("subscriptions", "use", "--id", record["header"]["id"], "--org", ORG, "--no-own")[1]
    assert done["use"] == state_of(hub).puts[-1]["use"] == {"pool": False, "orgs": [ORG]}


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


@each_kind()
@pytest.mark.parametrize("form", onelist.FORMS)
def test_the_list_names_the_end_of_a_login_where_its_record_does(
    tool: Tool, hub: HubFake, account: User, form: str, subscription_kind: str
) -> None:
    """Also of a login whose renewal was refused, to compare the two times (runbook subscription-relogin); nothing of
    one its owner logged out."""
    state_of(hub).older = form == "older-hub"
    ends = {"login_ends_at": "2026-12-26T06:00:00.000Z"}
    login = body_of(subscription_kind)
    left = {name: value for name, value in login.items() if name not in ("token", "refresh_token")}

    def shown(content: Json) -> object:
        if subscription_kind == PROGRAM_KIND:
            record_id = second(hub, account, content)
        else:
            record_id = add(hub, account.id, sealed(hub, account, content))
        code, listed = tool.run("subscriptions", "list")
        assert code == 0, listed
        return {item["id"]: item.get("login_ends_at") for item in listed["subscriptions"]}[record_id]

    assert shown(login) is None
    assert shown({**login, **ends}) == ends["login_ends_at"]
    assert shown({**left, **ends, "relogin": "renewal_refused"}) == ends["login_ends_at"]
    assert shown({**left, **ends, "relogin": "logged_out"}) is None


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
    foreign = {"subscription_id": uuid7(), "owner_id": owner, "primary": True, "own": False, **span,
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
    # another person's own subscription (a task of theirs the caller wrote in): named by its owner, no label
    assert (second["owner_id"], "label" in second, "label" in first) == (owner, False, False)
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
    """ADR-703: another owner's further subscription is named by its title as `list` names the shared ones, never by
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
    assert set(subsummary.FAILURE_TEXTS) == {*outcomes.CAUSES, outcomes.NO_DEVICE}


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


def completes(
    hub: HubFake, user: User, email: str = "signed-in@example.com", *, kind: str = KIND
) -> Callable[[Json], Json]:
    """The device's part of a login that completes: it stores the record under the ID of the request, with the address
    the login itself names, and answers `done`."""

    def answer(request: Json) -> Json:
        kept: Json = {name: request[name] for name in ("name", "note", "mailbox") if name in request}
        content = {**login_of(kind, **kept, email=email), "kind": "oauth_login"}
        add(hub, user.id, sealed(hub, user, content, record_id=request["subscription_id"], kind=kind))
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
    relay(hub).script["claude.login"] = [[(FIRST.authorize, False)], [(completes(hub, account), True)]]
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
    assert (code, done["error"], done["step"], "use" in done) == (1, "partly_refused", "done", False), done
    assert [(item["step"], item["hub_error"]) for item in done["refused"]] == [("use", "forbidden")]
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
