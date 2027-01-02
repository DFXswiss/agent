"""The agent vault from the agent tool against the hub double (ADR-101 decisions 1, 4 and 5; ADR-904 stage S1a):
`vault add` seals an item of the personal, a workgroup's or an organization's collection under that collection's key,
`list` opens and checks every item and shows name, purpose, tags and metadata - never a field -, `rotate` replaces the
fields, `revoke` and `policy` change what the hub routes. No output carries a plain value."""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_platform import credkey, devicereq, vault
from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_platform.resign import REPAIR, Resigner
from agent_platform.state import Home
from agent_runner.crypto import vault as vault_format
from agent_runner.crypto.encoding import b64u_encode, body_json, parse_json
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.keys import Identity
from agent_runner.crypto.log.state import ORG, WG
from agent_runner.crypto.log.wraps import WrapSlot
from agent_runner.crypto.wrap import unwrap_key

from .conftest import Tool, pair_user
from .fakes.vault import state_of, store_item
from .hubfake import HubFake, Json, User, now_ms_text
from .seeding import default_wg, private_org
from .teams import join, team, wg_create

SECRET = "VAULTCANARY-secret-0123"
CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"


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


def _self_wrapped(hub: HubFake, user: User, epoch: int) -> bytes:
    """The user's `CK` of `epoch` from its self-wrap (an epoch a rotation of the tool made)."""
    own = next(
        w
        for w in hub.wraps
        if (w["scope"], w["scope_id"], w["epoch"], w["recipient_id"]) == ("cred", user.id, epoch, user.id)
    )
    return unwrap_key(
        user.identity.kem, scope="cred", scope_id=user.id, epoch=epoch, recipient=user.id, wrap=own["wrap"]
    )


def opened(hub: HubFake, user: User, item_id: str) -> Json:
    """The body of a stored item, opened with the key of its collection."""
    item = state_of(hub).items[item_id]
    record, header = item["record"], item["record"]["header"]
    author = header["author"]
    key = user.identity.sig_public() if author == user.id else hub.agents[author].sig
    if item["scope"] == "cred":
        epoch = header["epoch"]
        scope_key = user.cred_keys.get(epoch) or _self_wrapped(hub, user, epoch)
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
                "vm": None,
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


def test_list_follows_the_cursor_of_the_hub_until_the_end(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`GET /v1/vault/items` answers one page at a time (ADR-086 section 2): the tool reads page after page along
    `next_before`; a cursor that is no text or comes again ends the listing as a malformed answer."""
    monkeypatch.setattr(vault, "PAGE", 2)
    ids = [add(tool, name=f"item {n}")[1]["item_id"] for n in range(5)]
    state_of(hub).lists.clear()
    code, listed = tool.run("vault", "list")
    assert code == 0, listed
    assert [entry["id"] for entry in listed["items"]] == ids[::-1]
    assert [(query["limit"], query.get("before")) for query in state_of(hub).lists] == [
        ("2", None),
        ("2", ids[3]),
        ("2", ids[1]),
    ]
    for raw in ({"items": [], "next_before": 5}, {"items": [], "next_before": "again"}):
        state_of(hub).raw_list = raw
        refused = tool.run("vault", "list")[1]
        assert (refused["error"], refused["reason"]) == ("hub_refused", "response_invalid"), raw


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


def test_rotate_merge_replaces_only_the_fields_on_stdin(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-904 S1e: `--merge` is the rotation of the web view, where a field left empty keeps its stored value."""
    item = add(tool, "--tag", "t")[1]["item_id"]
    renewed = {"key": "VAULTCANARY-merged"}
    code, rotated = tool.run("vault", "rotate", "--id", item, "--merge", stdin=json.dumps(renewed))
    assert (code, out(rotated)) == (0, {"item_id": item, "version": 2})
    assert opened(hub, account, item) == {
        "name": "tracker",
        "tags": ["t"],
        "fields": {"key": "VAULTCANARY-merged", "header": "Authorization"},
    }
    assert "VAULTCANARY" not in json.dumps(rotated)
    # stdin that is no object is refused like a body that does not fit
    assert tool.run("vault", "rotate", "--id", item, "--merge", stdin="[]")[1]["reason"] == "item"
    assert tool.run("vault", "rotate", "--id", item, "--merge", stdin=json.dumps({"seed": "x"}))[1]["reason"] == "item"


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


def test_vm_releases_an_item_into_the_vms_of_one_task_and_ends_it(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-904 decision 3 (stage S1c): `vault vm` sets the release for one task, 8 hours by default or the minutes
    given, and `--off` ends it; no confirmation step (E-11); `vault list` shows it, never a value."""
    item = add(tool)[1]["item_id"]
    task = uuid7()
    code, released = tool.run("vault", "vm", "--id", item, "--task", task, "--minutes", "90")
    assert code == 0
    assert (released["item_id"], released["vm"]["task_id"], released["vm"]["set_by"]) == (item, task, account.id)
    assert tool.run("vault", "vm", "--id", item, "--task", task)[1]["vm"]["task_id"] == task
    assert tool.run("vault", "list")[1]["items"][0]["vm"]["task_id"] == task
    assert out(tool.run("vault", "vm", "--id", item, "--off")[1]) == {"item_id": item, "vm": None}
    assert state_of(hub).vm_puts == [
        {"task_id": task, "minutes": 90, "confirm": False},
        {"task_id": task, "minutes": 480, "confirm": False},
        {"task_id": None},
    ]
    assert tool.run("vault", "list")[1]["items"][0]["vm"] is None
    # a task and --off together, neither, --confirm with --off, minutes outside 1 to 480: refused before the hub asks
    for argv, reason in (
        (("--task", task, "--off"), "vm"),
        ((), "vm"),
        (("--off", "--confirm"), "vm"),
        (("--task", task, "--minutes", "0"), "minutes"),
        (("--task", task, "--minutes", "481"), "minutes"),
    ):
        refused = tool.run("vault", "vm", "--id", item, *argv)[1]
        assert (refused["error"], refused["reason"]) == ("invalid_argument", reason), argv
    assert len(state_of(hub).vm_puts) == 3
    # an unknown item is the hub's refusal
    refused = tool.run("vault", "vm", "--id", uuid7(), "--task", task)[1]
    assert (refused["error"], refused.get("hub_error")) == ("hub_refused", "not_found")


def test_the_owner_asks_for_a_confirmation_per_session_and_gives_it(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-904 decision 9 (stage S1d): `vault vm --confirm` switches on the owner's confirmation per session of SSH
    forwarding (never on by itself, E-11) and `vault confirm` gives it for one session; an SSH key item may name the
    hosts it signs in to (`hosts`, known_hosts lines), never shown."""
    values = {"private_key": "a stand-in for a key text", "hosts": "h.example.com ssh-ed25519 AAAA"}
    code, added = add(tool, kind="ssh_key", name="deploy", stdin=json.dumps(values))
    assert code == 0, added
    item, task, session = added["item_id"], uuid7(), uuid7()
    released = tool.run("vault", "vm", "--id", item, "--task", task, "--confirm")[1]
    assert (released["vm"]["confirm"], released["vm"]["sessions"]) == (True, [])
    assert state_of(hub).vm_puts[-1] == {"task_id": task, "minutes": 480, "confirm": True}
    code, confirmed = tool.run("vault", "confirm", "--id", item, "--session", session)
    assert code == 0
    assert out(confirmed) == {"item_id": item, "vm": {**released["vm"], "sessions": [session]}}
    assert state_of(hub).confirms == [(item, session)]
    listed = tool.run("vault", "list")[1]
    assert listed["items"][0]["vm"]["sessions"] == [session]
    assert "a stand-in for a key text" not in json.dumps(listed)
    # an ID that is no ID is refused before the hub is asked; an item without a release is the hub's refusal
    refused = tool.run("vault", "confirm", "--id", item, "--session", "x")[1]
    assert refused["error"] == "invalid_argument"
    assert tool.run("vault", "vm", "--id", item, "--off")[1]["vm"] is None
    refused = tool.run("vault", "confirm", "--id", item, "--session", session)[1]
    assert (refused["error"], refused.get("hub_error")) == ("hub_refused", "conflict")
    refused = tool.run("vault", "confirm", "--id", uuid7(), "--session", session)[1]
    assert (refused["error"], refused.get("hub_error")) == ("hub_refused", "not_found")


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


def test_a_rotation_of_the_credential_key_seals_the_personal_items_again(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """`credkey.FURTHER` (`vault.reseal_personal`): after a rotation of `CK` every personal item that opens and is not
    revoked is sealed again under the new epoch as version + 1 with the same body and expiry; what does not open, a
    revoked item and the items of a workgroup stay as they are."""
    kept = add(tool, "--purpose", "p", "--expires", "2027-01-01T00:00:00.000Z")[1]["item_id"]
    revoked = add(tool, name="old")[1]["item_id"]
    assert tool.run("vault", "revoke", "--id", revoked)[0] == 0
    broken = seeded(hub, account, "cred", account.id, {"name": "x", "fields": {"key": "k"}}, key=bytes(32))
    shared = add(tool, "--wg", default_wg(hub, account), kind="login", name="team")[1]["item_id"]
    before = {item: dict(state_of(hub).items[item]) for item in (revoked, broken, shared)}
    code, rotated = tool.run("credentials", "rotate", "--force")
    assert code == 0, rotated
    assert (rotated["status"], rotated["epoch"], rotated["vault_resealed"]) == ("rotated", 2, 1)
    stored = state_of(hub).items[kept]
    assert (stored["version"], stored["record"]["header"]["epoch"], stored["expires_at"]) == (
        2,
        2,
        "2027-01-01T00:00:00.000Z",
    )
    assert opened(hub, account, kept) == {"name": "tracker", "purpose": "p", "fields": fields()}
    assert {item: state_of(hub).items[item] for item in before} == before
    assert SECRET not in json.dumps(rotated)
    # nothing is sealed again under the newest epoch; a concurrent write is left for the next run
    account_now = Account.open(Home.from_env(tool.env))
    try:
        assert vault.reseal_personal(account_now, None) == 0
        stale = seeded(
            hub, account, "cred", account.id, {"name": "y", "fields": {"key": "k"}}, key=account.cred_keys[1]
        )
        state_of(hub).conflicts = 1
        assert vault.reseal_personal(account_now, None) == 0
        assert state_of(hub).items[stale]["version"] == 1
        # a refusal of the hub fails the step (the rotation names it), after every other item was tried
        state_of(hub).refuse_put = True
        with pytest.raises(PlatformError) as refused:
            vault.reseal_personal(account_now, None)
        assert refused.value.fields["hub_error"] == "forbidden"
    finally:
        account_now.close()
    code, again = tool.run("credentials", "rotate", "--force")
    assert (code, again["vault_rewrap_error"]) == (1, "forbidden")
    # the step, and beside it the write of the other item, whose refusal the step's own does not carry
    steps = [item["step"] for item in again["refused"]]
    assert steps[0] == "vault_rewrap"
    assert all(step.startswith("PUT /v1/vault/items/") for step in steps[1:])


def test_credentials_rotate_re_seals_what_another_clients_rotation_left(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another client (the web client's job 5) rotated `CK` and left a personal item under the older epoch: a plain
    `credentials rotate` - nothing owed, no agent replaced - seals it again under the newest epoch and says so; a run
    with nothing left reports 0, a refusal of the hub its code."""
    item = add(tool)[1]["item_id"]
    key = secrets.token_bytes(32)
    account.cred_keys[2] = key
    hub.add_wrap(account, WrapSlot("cred", account.id, 2, account.id), account.identity.kem_public(), key)
    account.cred_epoch = 2
    code, result = tool.run("credentials", "rotate")
    assert (code, result["status"], result["vault_resealed"]) == (0, "not_owed", 1), result
    header = state_of(hub).items[item]["record"]["header"]
    assert (header["epoch"], header["version"]) == (2, 2)
    assert opened(hub, account, item)["fields"] == fields()
    assert tool.run("credentials", "rotate")[1]["vault_resealed"] == 0
    # a refusal of the hub is named; when replaced agents made the further steps run, their vault step counts
    stale = seeded(hub, account, "cred", account.id, {"name": "y", "fields": {"key": "k"}}, key=account.cred_keys[1])
    state_of(hub).refuse_put = True
    refused = tool.run("credentials", "rotate")[1]
    assert (refused["vault_rewrap_error"], "vault_resealed" in refused) == ("forbidden", False)
    state_of(hub).refuse_put = False
    monkeypatch.setattr(credkey, "follow_replacements", lambda _account, explicit: {"agents": [], "vault_resealed": 1})
    assert tool.run("credentials", "rotate")[1]["vault_resealed"] == 1
    assert state_of(hub).items[stale]["version"] == 1  # the stub stood for the further steps


def test_an_account_without_a_credential_key_has_nothing_to_re_seal(
    tool: Tool, hub: HubFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No sealable `CK`, no personal item: the vault step counts 0 and asks for no key - `credentials rotate` names no
    error, and the further steps for a replaced agent are recorded as done, so the checks do not repeat them."""
    user = hub.add_user(cred=False)
    pair_user(tool, hub, user)
    result = tool.run("credentials", "rotate")[1]
    assert (result["status"], result["vault_resealed"], "vault_rewrap_error" in result) == ("not_owed", 0, False)
    replaced = uuid7()
    monkeypatch.setattr(Resigner, "replaced", lambda _self: {replaced: SimpleNamespace(key=b"", ended=None)})
    opened_account = Account.open(Home.from_env(tool.env))
    try:
        assert vault.reseal_personal(opened_account, Resigner(opened_account)) == 0
        followed = credkey.follow_replacements(opened_account)
        assert (followed["agents"], "vault_rewrap_error" in followed) == ([replaced], False), followed
        assert credkey.resigned_for(opened_account) == [replaced]
        assert credkey.follow_replacements(opened_account) == {}  # recorded: not repeated
    finally:
        opened_account.close()


def test_a_rotation_re_signs_the_personal_items_of_a_replaced_agent(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-082 section 9.14 ("never orphan"): a personal item a replaced agent of the user wrote opens only through the
    re-signer (`resign.Resigner`, the stub stands for the replaced agent's key); `vault list` names the repair, the
    rotation re-seals it under the new epoch, and the re-seal re-signs one already under the newest epoch as well. An
    item whose author the re-signer does not know is left."""
    replaced, stranger = Identity.generate(), Identity.generate()
    agent = uuid7()
    monkeypatch.setattr(
        Resigner, "key", lambda _self, author, _ts, _epoch: replaced.sig_public() if author == agent else None
    )
    body = {"name": "old agent", "fields": {"key": "k"}}
    ck = account.cred_keys[1]
    older = seeded(hub, account, "cred", account.id, body, key=ck, author=agent, signer=replaced)
    unknown = seeded(hub, account, "cred", account.id, body, key=ck, author=uuid7(), signer=stranger)
    listed = {entry["id"]: entry for entry in tool.run("vault", "list")[1]["items"]}
    assert (listed[older]["code"], listed[older]["next"]) == ("author_not_writer", REPAIR)
    assert (listed[unknown]["code"], "next" in listed[unknown]) == ("author_not_writer", False)
    code, rotated = tool.run("credentials", "rotate", "--force")
    assert (code, rotated["vault_resealed"]) == (0, 1), rotated
    header = state_of(hub).items[older]["record"]["header"]
    assert (header["author"], header["epoch"], header["version"]) == (account.id, 2, 2)
    assert opened(hub, account, older) == body
    assert state_of(hub).items[unknown]["version"] == 1
    # an item the replaced agent wrote under the newest epoch is re-signed too
    ck2 = _self_wrapped(hub, account, 2)
    newest = seeded(hub, account, "cred", account.id, body, key=ck2, author=agent, signer=replaced, epoch=2)
    account_now = Account.open(Home.from_env(tool.env))
    try:
        assert vault.reseal_personal(account_now, Resigner(account_now)) == 1
        assert vault.reseal_personal(account_now, None) == 0
    finally:
        account_now.close()
    assert state_of(hub).items[newest]["record"]["header"]["author"] == account.id


def test_a_personal_item_a_device_signed_does_not_open(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """04-crypto.md section 4.4a: only the owner or its own agents write a personal item - never a device, also not
    one the verified logs entitle to the user's `CK` (the stub stands for such a device)."""
    device, signer = uuid7(), Identity.generate()
    monkeypatch.setattr(
        devicereq, "device_keys", lambda _account, author: ("org", signer.sig_public()) if author == device else None
    )
    item = seeded(
        hub,
        account,
        "cred",
        account.id,
        {"name": "x", "fields": {"key": "k"}},
        key=account.cred_keys[1],
        author=device,
        signer=signer,
    )
    [entry] = tool.run("vault", "list")[1]["items"]
    assert (entry["id"], entry["status"], entry["code"], "next" in entry) == (
        item,
        "unverifiable",
        "author_not_writer",
        False,
    )


def test_a_team_item_stays_readable_after_its_author_lost_the_workgroup(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path
) -> None:
    """The author of a workgroup's item is checked at the record's epoch in the verified log (`_writer_key`): an item
    a member's agent wrote stays readable after the member lost write access, while an item that member signs under an
    epoch it never held as a writer does not open."""
    org = team(tool)
    wg = wg_create(tool, org)
    bob_tool, bob = join(hub, tool, org, tmp_path, "Bob", "--wg", f"{wg}:write")
    code, added = bob_tool.run(
        "vault", "add", "--kind", "api_key", "--name", "team key", "--wg", wg, stdin=json.dumps(fields())
    )
    assert code == 0, added
    item = added["item_id"]
    author = state_of(hub).items[item]["record"]["header"]["author"]
    assert author == bob.id  # Bob's computer wrote it

    def statuses() -> dict[str, Any]:
        return {entry["id"]: entry.get("code") for entry in tool.run("vault", "list", "--wg", wg)[1]["items"]}

    assert statuses() == {item: None}
    ungranted = tool.run("wg", "ungrant", "--wg", wg, "--user", bob.id)[1]
    assert ungranted["changed"] is True, ungranted
    assert statuses() == {item: None}
    # an item under an epoch at which Bob's agent was no writer (one above every epoch of the log) does not open
    epoch = hub.orgs[org].log.state.epoch(WG, wg)
    body = {"name": "forged", "fields": {"key": "k"}}
    key = hub.org_key(org, account, WG, wg)
    forged = seeded(hub, account, "wg", wg, body, key=key, epoch=epoch + 1, author=author, signer=Identity.generate())
    assert statuses() == {item: None, forged: "author_not_writer"}


class _State:
    """A state of an organization's log as `_writer_key` reads it: principals, epochs, workgroup access, admins."""

    def __init__(self, epochs: dict[tuple[str, str], int], writers: set[str], principals: dict[str, Any]) -> None:
        self.epochs, self.writers, self.principals = epochs, writers, principals

    def epoch(self, scope: str, scope_id: str) -> int:
        return self.epochs.get((scope, scope_id), 0)

    def wg_access(self, principal: str, _wg: str) -> str | None:
        return "write" if principal in self.writers else None

    def is_admin(self, principal: str) -> bool:
        return principal in self.writers


def test_an_author_a_new_pairing_replaced_is_checked_at_the_records_epoch() -> None:
    """ADR-082: a new pairing replaces an agent, which then writes nowhere any more. What it wrote into a workgroup's
    or an organization's collection still opens: the author is checked in the newest state of the verified log in
    which the collection's epoch was the record's epoch (`_writer_key`), never only in the current state; under an
    epoch it did not hold as a writer, or for a principal the log never named, there is no key."""
    agent, newer, wg, org = uuid7(), uuid7(), uuid7(), uuid7()
    key = Identity.generate().sig_public()
    principal = SimpleNamespace(id=agent, sig=b64u_encode(key))
    epochs = {(WG, wg): 1, (ORG, org): 1}
    written = _State(epochs, {agent}, {agent: principal})
    replaced = _State(epochs, {newer}, {agent: principal, newer: SimpleNamespace(id=newer, sig="")})
    rotated = _State({(WG, wg): 2, (ORG, org): 2}, {newer}, dict(replaced.principals))
    log = cast(Any, SimpleNamespace(states=(written, replaced, rotated)))
    shared, company = vault.Collection(WG, wg, org), vault.Collection(ORG, org, org)
    assert vault._writer_key(log, shared, agent, 1) == key
    assert vault._writer_key(log, company, agent, 1) == key
    assert vault._writer_key(log, shared, agent, 2) is None
    assert vault._writer_key(log, shared, uuid7(), 1) is None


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


def generate(tool: Tool, *argv: str, kind: str = "login") -> Any:
    return tool.run("vault", "add", "--kind", kind, "--name", "shop", "--generate", *argv, stdin="not read")


def test_a_generated_password_is_stored_and_never_shown(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-5285: `vault add --generate` makes the password of a login itself and answers the item's ID alone; the
    password holds at least one character of every kind that is not left out."""
    code, added = generate(tool, "--username", "me@example.com", "--url", "https://shop.example", "--tag", "web")
    assert (code, set(out(added))) == (0, {"item_id"}), added
    body = opened(hub, account, added["item_id"])
    password = body["fields"].pop("password")
    assert body == {
        "name": "shop",
        "tags": ["web"],
        "fields": {"username": "me@example.com", "url": "https://shop.example"},
    }
    assert len(password) == vault.LENGTH_DEFAULT
    assert all(set(password) & set(kind) for kind in vault.CLASSES.values())
    assert password not in json.dumps(added)
    other = opened(hub, account, generate(tool)[1]["item_id"])["fields"]
    assert set(other) == {"password"}
    assert other["password"] != password


def test_the_rules_of_a_generated_password(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    def made(*argv: str) -> str:
        return str(opened(hub, account, generate(tool, *argv)[1]["item_id"])["fields"]["password"])

    plain = made("--length", "40", "--without", "symbols")
    assert (len(plain), plain.isalnum()) == (40, True)
    named = made("--symbols", "_-_")
    assert set("-_") & set(named)
    assert all(char.isalnum() or char in "-_" for char in named)
    # one that misses a kind is drawn again
    first, second, *rest = vault.CLASSES
    one, two = vault.CLASSES[first][0], vault.CLASSES[second][0]
    drawn = iter(one * 12 + one * 11 + two)
    monkeypatch.setattr(secrets, "choice", lambda _alphabet: next(drawn))
    assert vault.generated(12, rest, None) == one * 11 + two


def test_generate_refuses_rules_that_do_not_fit(tool: Tool, hub: HubFake, account: User) -> None:
    every = [part for name in vault.CLASSES for part in ("--without", name)]
    for argv in (
        ("--length", "11"),
        ("--length", "257"),
        ("--symbols", ""),
        ("--symbols", "a-"),
        ("--symbols", "- "),
        ("--symbols", "\u00e4"),
        ("--symbols", "-", "--without", "symbols"),
        every,
    ):
        refused = generate(tool, *argv)[1]
        assert (refused["error"], refused["reason"]) == ("invalid_argument", "generate"), argv
    assert generate(tool, kind="api_key")[1]["reason"] == "generate"
    # the rules without --generate, where the fields come from stdin
    for argv in (("--username", "x"), ("--url", "https://a.test"), ("--length", "20"), ("--without", "symbols")):
        assert add(tool, *argv, kind="login")[1]["reason"] == "generate", argv
    assert state_of(hub).puts == []
