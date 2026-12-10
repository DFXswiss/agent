"""The agent vault from the agent tool against the hub double (ADR-101 decisions 1, 4 and 5; ADR-904 stage S1a):
`vault add` seals an item of the personal, a workgroup's or an organization's collection under that collection's key,
`list` opens and checks every item and shows name, purpose, tags and metadata - never a field -, `rotate` replaces the
fields, `revoke` and `policy` change what the hub routes. No output carries a plain value."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest

from agent_platform import vault
from agent_platform.account import Account
from agent_runner.crypto import vault as vault_format
from agent_runner.crypto.encoding import body_json, parse_json
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.keys import Identity
from agent_runner.crypto.log.state import ORG, WG

from .conftest import Tool
from .fakes import vault as fake
from .fakes.vault import state_of, store_item
from .hubfake import HubFake, Json, User, now_ms_text
from .seeding import default_wg, private_org

SECRET = "VAULTCANARY-secret-0123"
CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"


@pytest.fixture(autouse=True)
def vault_routes(hub: HubFake) -> None:
    fake.install(hub)


def out(result: Json) -> Json:
    """The answer of a command without the tool's envelope (`ok`, `next`)."""
    return {key: value for key, value in result.items() if key not in ("ok", "next")}


def fields(kind: str = "api_key") -> Json:
    values: dict[str, Json] = {
        "login": {"password": SECRET, "username": "bot"},
        "api_key": {"key": SECRET, "header": "Authorization"},
        "totp": {"seed": SECRET, "digits": 6},
    }
    return values[kind]


def add(tool: Tool, *argv: str, kind: str = "api_key", name: str = "tracker", stdin: str | None = None) -> Any:
    text = json.dumps(fields(kind)) if stdin is None else stdin
    return tool.run("vault", "add", "--kind", kind, "--name", name, *argv, stdin=text)


def opened(hub: HubFake, user: User, item_id: str) -> Json:
    """The body of a stored item, opened with the key of its collection."""
    item = state_of(hub).items[item_id]
    record, header = item["record"], item["record"]["header"]
    author = header["author"]
    key = user.identity.sig_public() if author == user.id else hub.agents[author].sig
    if item["scope"] == "cred":
        scope_key = user.cred_keys[header["epoch"]]
    else:
        scope_key = hub.org_key(item["org_id"], user, item["scope"], item["scope_id"])
    return cast(Json, parse_json(vault_format.open_item(scope_key, record, key)))


def seeded(
    hub: HubFake,
    user: User,
    scope: str,
    scope_id: str,
    body: object,
    *,
    key: bytes,
    signer: Identity | None = None,
    author: str | None = None,
    **header: Any,
) -> str:
    """An item stored at the hub as another client wrote it."""
    found = vault_format.new_header(
        id=header.get("id", uuid7()),
        scope=scope,
        scope_id=scope_id,
        kind=header.get("kind", "api_key"),
        version=1,
        epoch=header.get("epoch", 1),
        author=author or user.id,
        ts=now_ms_text(),
    )
    record = vault_format.seal_item(key, found, body_json(body), (signer or user.identity).sig)
    return store_item(hub, record)


def test_add_and_list_a_personal_item_without_any_value(tool: Tool, hub: HubFake, account: User) -> None:
    code, added = add(
        tool,
        "--purpose",
        "the tracker of the team",
        "--tag",
        "ops",
        "--tag",
        "web",
        "--expires",
        "2027-01-01T00:00:00.000Z",
    )
    assert code == 0, added
    assert (added["version"], added["kind"], added["name"], added["scope"], added["scope_id"]) == (
        1,
        "api_key",
        "tracker",
        "cred",
        account.id,
    )
    item = added["item_id"]
    assert opened(hub, account, item) == {
        "name": "tracker",
        "purpose": "the tracker of the team",
        "tags": ["ops", "web"],
        "fields": fields(),
    }
    assert state_of(hub).puts[-1]["expires_at"] == "2027-01-01T00:00:00.000Z"
    code, listed = tool.run("vault", "list")
    assert code == 0, listed
    assert out(listed) == {
        "scope": "cred",
        "scope_id": account.id,
        "items": [
            {
                "id": item,
                "kind": "api_key",
                "version": 1,
                "scope": "cred",
                "scope_id": account.id,
                "expires_at": "2027-01-01T00:00:00.000Z",
                "revoked_at": None,
                "policy": {"wgs": [], "tasks": None, "tools": None},
                "status": "verified",
                "name": "tracker",
                "purpose": "the tracker of the team",
                "tags": ["ops", "web"],
            }
        ],
    }
    assert SECRET not in json.dumps([added, listed])


def test_items_of_a_workgroup_and_of_an_organization(tool: Tool, hub: HubFake, account: User) -> None:
    org, wg = private_org(hub, account), default_wg(hub, account)
    code, shared = add(tool, "--wg", wg, kind="login", name="staging sign-in")
    assert code == 0, shared
    assert (shared["scope"], shared["scope_id"]) == ("wg", wg)
    assert opened(hub, account, shared["item_id"])["fields"] == fields("login")
    code, company = add(tool, "--org", org, kind="totp", name="second factor")
    assert code == 0, company
    assert opened(hub, account, company["item_id"])["name"] == "second factor"
    listed = tool.run("vault", "list", "--wg", wg)[1]["items"]
    assert [(entry["id"], entry["status"], entry["policy"]["wgs"]) for entry in listed] == [
        (shared["item_id"], "verified", [wg])
    ]
    listed = tool.run("vault", "list", "--org", org)[1]["items"]
    assert [(entry["name"], entry["purpose"], entry["tags"]) for entry in listed] == [("second factor", None, [])]
    # a workgroup of none of the user's organizations; both collections at once
    assert out(tool.run("vault", "list", "--wg", uuid7())[1]) == {"error": "not_found", "reason": "wg"}
    refused = tool.run("vault", "list", "--wg", wg, "--org", org)[1]
    assert (refused["error"], refused["reason"]) == ("invalid_argument", "collection")


def test_add_refuses_what_does_not_fit_before_anything_is_stored(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    for argv, stdin, reason in (
        ((), "not json", "fields"),
        ((), json.dumps({"header": "x"}), "item"),
        (("--tag", "Upper"), None, "item"),
        (("--purpose", ""), None, "item"),
        (("--expires", "tomorrow"), None, "expires"),
    ):
        code, refused = add(tool, *argv, stdin=stdin)
        assert (code != 0, refused["error"], refused["reason"]) == (True, "invalid_argument", reason), argv
        assert SECRET not in json.dumps(refused)
    assert add(tool, name=" ")[1]["reason"] == "item"
    assert state_of(hub).puts == []
    # the workgroup key of the newest epoch is missing on this computer
    monkeypatch.setattr(Account, "keys", lambda _self, _org: {})
    refused = add(tool, "--wg", default_wg(hub, account))[1]
    assert (refused["error"], refused["reason"]) == ("hub_refused", "epoch_stale")


def test_add_after_two_concurrent_writes_and_a_refusal(tool: Tool, hub: HubFake, account: User) -> None:
    state_of(hub).conflicts = 1
    assert add(tool)[1]["error"] == "hub_refused"
    state_of(hub).refuse_put = True
    refused = add(tool)[1]
    assert (refused["error"], refused.get("hub_error")) == ("hub_refused", "forbidden")


def test_rotate_replaces_the_fields_and_keeps_the_rest(tool: Tool, hub: HubFake, account: User) -> None:
    item = add(tool, "--purpose", "p", "--expires", "2027-01-01T00:00:00.000Z")[1]["item_id"]
    renewed = {"key": "VAULTCANARY-renewed"}
    state_of(hub).conflicts = 1  # one concurrent write: read again and seal again
    code, rotated = tool.run("vault", "rotate", "--id", item, stdin=json.dumps(renewed))
    assert (code, out(rotated)) == (0, {"item_id": item, "version": 2})
    assert opened(hub, account, item) == {"name": "tracker", "purpose": "p", "fields": renewed}
    assert state_of(hub).puts[-1]["expires_at"] == "2027-01-01T00:00:00.000Z"
    tool.run("vault", "rotate", "--id", item, "--expires", "2028-01-01T00:00:00.000Z", stdin=json.dumps(renewed))
    assert state_of(hub).items[item]["expires_at"] == "2028-01-01T00:00:00.000Z"
    # fields of another kind, a stranger's item, endless conflicts
    assert tool.run("vault", "rotate", "--id", item, stdin=json.dumps({"seed": "x"}))[1]["reason"] == "item"
    state_of(hub).conflicts = 2
    assert tool.run("vault", "rotate", "--id", item, stdin=json.dumps(renewed))[1]["hub_error"] == "version_conflict"
    other = hub.add_user()
    foreign = seeded(hub, other, "cred", other.id, {"name": "x", "fields": {"key": "k"}}, key=other.cred_keys[1])
    state_of(hub).items[foreign]["scope_id"] = account.id  # the hub's answer names this user, the record does not
    refused = tool.run("vault", "rotate", "--id", foreign, stdin=json.dumps(renewed))[1]
    assert (refused["error"], refused.get("reason")) == ("hub_refused", "header_invalid")
    assert tool.run("vault", "rotate", "--id", uuid7(), stdin="{}")[1]["error"] == "hub_refused"


def test_revoke_and_policy(tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch) -> None:
    wg = default_wg(hub, account)
    item = add(tool)[1]["item_id"]
    task = uuid7()
    code, changed = tool.run(
        "vault",
        "policy",
        "--id",
        item,
        "--wg",
        wg,
        "--task",
        task,
        "--tool",
        "web_request",
        "--tool",
        "browser",
        "--tool",
        "browser",
    )
    policy = {"wgs": [wg], "tasks": [task], "tools": ["browser", "web_request"]}
    assert (code, out(changed)) == (0, {"item_id": item, "policy": policy})
    assert tool.run("vault", "policy", "--id", item, "--any-task")[1]["policy"] == {
        "wgs": [wg],
        "tasks": None,
        "tools": ["browser", "web_request"],
    }
    assert tool.run("vault", "policy", "--id", item, "--no-wg", "--any-tool")[1]["policy"] == {
        "wgs": [],
        "tasks": None,
        "tools": None,
    }
    for argv, reason in (
        ((), "nothing_to_change"),
        (("--no-wg", "--wg", wg), "policy"),
        (("--any-task", "--task", task), "policy"),
        (("--any-tool", "--tool", "ssh"), "policy"),
    ):
        refused = tool.run("vault", "policy", "--id", item, *argv)[1]
        assert (refused["error"], refused["reason"]) == ("invalid_argument", reason), argv
    monkeypatch.setattr(vault, "MAX_POLICY_WGS", 1)
    refused = tool.run("vault", "policy", "--id", item, "--wg", wg, "--wg", uuid7())[1]
    assert (refused["error"], refused["reason"]) == ("invalid_argument", "wg")
    code, revoked = tool.run("vault", "revoke", "--id", item)
    assert (code, revoked["item_id"]) == (0, item)
    assert tool.run("vault", "list")[1]["items"][0]["revoked_at"] == revoked["revoked_at"]


def test_list_marks_every_item_that_does_not_open(tool: Tool, hub: HubFake, account: User) -> None:
    ck = account.cred_keys[1]
    body = {"name": "x", "fields": {"key": "k"}}
    stranger = Identity.generate()
    cases = {
        "author_not_writer": seeded(hub, account, "cred", account.id, body, key=ck, author=uuid7(), signer=stranger),
        "signature_invalid": seeded(hub, account, "cred", account.id, body, key=ck, signer=stranger),
        "epoch_stale": seeded(hub, account, "cred", account.id, body, key=ck, epoch=7),
        "decrypt_failed": seeded(hub, account, "cred", account.id, body, key=bytes(32)),
        "params_invalid": seeded(hub, account, "cred", account.id, {"name": "x", "fields": {}}, key=ck),
        "header_invalid": seeded(hub, account, "cred", account.id, body, key=ck),
    }
    state_of(hub).items[cases["header_invalid"]]["kind"] = "login"
    listed = tool.run("vault", "list")[1]["items"]
    assert {entry["id"]: (entry["status"], entry.get("code")) for entry in listed} == {
        item: ("unverifiable", code) for code, item in cases.items()
    }
    # a workgroup item of a principal that is no writer of the workgroup, and one of an unknown principal
    org, wg = private_org(hub, account), default_wg(hub, account)
    wk = hub.org_key(org, account, WG, wg)
    epoch = hub.orgs[org].log.state.epoch(WG, wg)
    writer = seeded(hub, account, "wg", wg, body, key=wk, epoch=epoch)
    unknown = seeded(hub, account, "wg", wg, body, key=wk, epoch=epoch, author=uuid7(), signer=stranger)
    company = seeded(
        hub, account, "org", org, body, key=hub.org_key(org, account), epoch=hub.orgs[org].log.state.epoch(ORG, org)
    )
    statuses = {entry["id"]: entry.get("code") for entry in tool.run("vault", "list", "--wg", wg)[1]["items"]}
    assert statuses == {writer: None, unknown: "author_not_writer"}
    assert [entry["status"] for entry in tool.run("vault", "list", "--org", org)[1]["items"]] == ["verified"]
    assert company in state_of(hub).items
    # a malformed answer of the hub
    state_of(hub).raw_list = {"items": [{"id": 1}]}
    refused = tool.run("vault", "list")[1]
    assert (refused["error"], refused["reason"]) == ("hub_refused", "response_invalid")


@pytest.mark.parametrize("kind", vault.KINDS)
def test_the_body_check_agrees_with_the_contract_fixtures(kind: str) -> None:
    folder = CONTRACTS / "fixtures" / "vault" / kind
    for expected, sub in ((True, "valid"), (False, "invalid")):
        for path in sorted((folder / sub).glob("*.json")):
            assert vault.valid_body(kind, json.loads(path.read_text())) is expected, path.name


def test_the_body_check_refuses_each_fault() -> None:
    good = {"name": "x", "fields": {"seed": "s", "digits": 8, "period": 30}}
    assert vault.valid_body("totp", good)
    cases: tuple[object, ...] = (
        [],
        {**good, "other": 1},
        {**good, "name": 1},
        {**good, "purpose": "p" * 501},
        {**good, "tags": "ops"},
        {**good, "tags": ["ops", "ops"]},
        {**good, "tags": ["ops"] * 21},
        {**good, "fields": {"seed": "s", "digits": 7.5}},
        {**good, "fields": {"seed": "s", "digits": True}},
        {**good, "fields": {"seed": "s", "period": 0}},
        {**good, "fields": {"seed": ""}},
        {**good, "fields": []},
    )
    for broken in cases:
        assert not vault.valid_body("totp", broken), broken
