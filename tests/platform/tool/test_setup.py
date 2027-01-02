"""Setup commands (11-agent-access.md sections 8.3 and 8.4): settings, API key, organizations, invitations, joining,
workgroups, the platform device, diagnose, the generic call; each verifies what it uses, so a forged log, a foreign
wrap or a forged platform log is refused."""

from __future__ import annotations

import http.server
import json
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from agent_platform import account as account_module
from agent_platform import claude, diagnose, orgs, subscriptions, window
from agent_platform.account import Account
from agent_platform.batch import build_batch
from agent_platform.diagnose import decisions_late
from agent_platform.errors import PlatformError
from agent_platform.state import Home
from agent_runner.crypto import invite as invite_format
from agent_runner.crypto.credential import new_header, open_credential, seal_credential
from agent_runner.crypto.encoding import b64u_encode, body_json, parse_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.keys import Identity
from agent_runner.crypto.log.batch import check_batch
from agent_runner.crypto.log.state import ORG, WG
from agent_runner.crypto.log.wraps import WrapSlot
from agent_runner.crypto.subaddress import seal_owner_address
from agent_runner.subscription_address import source_of
from agent_runner.subscription_kinds import BY_KIND, SUBSCRIPTIONS
from tests.platform.kind_cases import ROOT, body_of, each_kind, own_mailboxes

from .conftest import Tool, browser_confirms, make_tool, pair_user, post_form, start_pair
from .fakes.subscriptions import add, state_of
from .hubfake import HubFake, User
from .seeding import assign_device
from .test_subscriptions import sealed


def private_org(hub: HubFake, user: User) -> str:
    return next(org.id for org in hub.orgs.values() if org.private and org.log.state.member(user.id))


def team(tool: Tool, name: str = "Acme") -> str:
    code, document = tool.run("org", "create", "--session-vm-cpus", "4", "--name", name)
    assert code == 0, document
    return str(document["org_id"])


# --- settings and API key ---


def test_settings_set(tool: Tool, hub: HubFake, account: User) -> None:
    document = tool.run("settings", "set", "--model-access", "subscription", "--locale", "de")[1]
    assert document["settings"] == {"model_access": "subscription", "model_id": None, "locale": "de"}
    document = tool.run("settings", "set", "--model", "m-1")[1]
    assert document["settings"] == {"model_access": "subscription", "model_id": "m-1", "locale": "de"}
    assert tool.run("settings", "set", "--model", "")[1]["settings"]["model_id"] is None
    hub.hooks[("GET", "/v1/me")] = lambda b, r: None
    account.settings = "broken"  # type: ignore[assignment]
    hub.hooks.clear()
    original = hub.r_me

    def me(request: Any, body: Any) -> tuple[int, Any]:
        status, answer = original(request, body)
        return status, {**answer, "settings": None}

    hub.override("r_me", me)
    assert tool.run("settings", "set")[1]["settings"] == {"model_access": "auto", "model_id": None, "locale": "en"}


def test_settings_set_theme(tool: Tool, hub: HubFake, account: User) -> None:
    """`settings set --theme` (ADR-906 section 10, work package WM-04): the theme of the web client is written with
    the stored settings and kept by a later call without the option; the tool asks the hub for no switch."""
    seen = len(hub.requests)
    code, document = tool.run("settings", "set", "--theme", "dark")
    assert (code, document["settings"]) == (
        0,
        {"model_access": "auto", "model_id": None, "locale": "en", "theme": "dark"},
    )
    assert ("GET", "/v1/config") not in [(request.method, request.path) for request in hub.requests[seen:]]
    # another option keeps the theme: the body names none, and the hub keeps the stored one
    assert tool.run("settings", "set", "--locale", "de")[1]["settings"] == {
        "model_access": "auto",
        "model_id": None,
        "locale": "de",
        "theme": "dark",
    }
    assert tool.run("settings", "set", "--theme", "system")[1]["settings"]["theme"] == "system"
    assert tool.run("settings", "set", "--theme", "sepia")[1]["error"] == "invalid_argument"


@pytest.mark.parametrize("features", [{"work_management": False}, None], ids=["off", "older-hub"])
def test_settings_set_theme_on_a_hub_without_work_management(
    tool: Tool, hub: HubFake, account: User, features: Any
) -> None:
    """Owner decision of 2026-12-18: the theme is no part of work management's switch - while the hub has the feature
    off (or publishes no switch) `--theme` writes the theme like any other option, and the double stores it as the hub
    does (`agent_hub.me.routes.put_settings`)."""
    hub.features = features
    code, document = tool.run("settings", "set", "--theme", "dark", "--locale", "de")
    assert (code, document["settings"]) == (
        0,
        {"model_access": "auto", "model_id": None, "locale": "de", "theme": "dark"},
    )
    assert account.settings == {"model_access": "auto", "model_id": None, "locale": "de", "theme": "dark"}
    # the double takes the field in a plain call as well
    found = Account.open(Home.from_env(tool.env))
    try:
        body = {"model_access": "auto", "model_id": None, "locale": "en", "theme": "light"}
        assert found.call("PUT", "/v1/me/settings", body)["theme"] == "light"
    finally:
        found.close()


def test_set_api_key(tool: Tool, hub: HubFake, account: User) -> None:
    document = tool.run("credentials", "set-api-key", stdin="sk-test-" + "k" * 20 + "\n")[1]
    assert (document["stored"], document["kind"]) == (True, "anthropic_api_key")
    record = hub.credentials[(account.id, "anthropic_api_key")]["record"]
    assert parse_json(open_credential(account.cred_keys[1], record, account.identity.sig_public())) == {
        "key": "sk-test-" + "k" * 20
    }
    assert "k" * 20 not in json.dumps(document)
    assert tool.run("credentials", "set-api-key", stdin="  ")[1]["error"] == "invalid_argument"
    assert tool.run("credentials", "set-api-key", stdin="has space")[1]["error"] == "invalid_argument"


# --- organizations ---


def test_org_list_create_show(tool: Tool, hub: HubFake, account: User) -> None:
    org = team(tool)
    listed = tool.run("org", "list")[1]["orgs"]
    assert {item["name"] for item in listed} == {"Private", "Acme"}
    shown = tool.run("org", "show", "--org", org)[1]
    assert shown["name"] == "Acme"
    assert shown["private"] is False
    assert shown["role"] == "admin"
    assert shown["members"] == [
        {
            "principal_id": account.id,
            "kind": "user",
            "role": "admin",
            "name": "Ada",
            "name_source": "own",
            "name_given_by": None,
        }
    ]
    assert shown["own_name"] == "present"
    assert shown["org_names"] == "kept"
    assert [wg["name"] for wg in shown["workgroups"]] == ["Acme"]
    assert hub.orgs[org].log.state.founder == account.identity.public()["sig"]


def test_org_create_needs_a_display_name(tool: Tool, hub: HubFake) -> None:
    user = hub.add_user(private_org=False)
    pair_user(tool, hub, user)
    assert tool.run("org", "create", "--session-vm-cpus", "4", "--name", "Acme")[1]["reason"] == "display_name_missing"
    created = tool.run("org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", " Bea ")[1]
    shown = tool.run("org", "show", "--org", created["org_id"])[1]
    assert shown["members"][0]["name"] == "Bea"
    assert tool.run("org", "create", "--session-vm-cpus", "4", "--name", " ")[1]["error"] == "invalid_argument"


def test_org_create_in_german(tool: Tool, hub: HubFake, account: User) -> None:
    # the default workgroup is named like the organization in every locale, never "Default"/"Standard"
    account.settings["locale"] = "de"
    org = team(tool)
    assert tool.run("wg", "list", "--org", org)[1]["workgroups"][0]["name"] == "Acme"


def test_org_create_answer_must_match(tool: Tool, hub: HubFake, account: User) -> None:
    hub.hooks[("POST", "/v1/orgs")] = lambda b, r: (200, {"org_id": "x", "default_wg": "y"})
    assert tool.run("org", "create", "--session-vm-cpus", "4", "--name", "Acme")[1]["reason"] == "response_invalid"


def test_org_show_of_an_unknown_org(tool: Tool, account: User) -> None:
    result = tool.run("org", "show", "--org", "01a1ee56-5e00-7242-9e24-f87629ad2977")[1]
    assert result["hub_error"] == "not_found"


def test_forged_log_is_refused(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    original = hub.r_log

    def forged(request: Any, body: Any, org: str) -> tuple[int, Any]:
        status, answer = original(request, body, org)
        entry = answer["entries"][0]["entry"]
        answer["entries"][0]["entry"] = {**entry, "sig": entry["sig"][::-1]}
        return status, answer

    hub.override("r_log", forged)
    result = tool.run("org", "show", "--org", org)[1]
    assert (result["error"], result["reason"]) == ("hub_refused", "log_genesis")


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda answer: {**answer, "head": {"seq": 9, "hash": "x"}}, "log_chain"),
        (lambda answer: {**answer, "entries": []}, "log_genesis"),
        (lambda answer: {**answer, "entries": "x"}, "response_invalid"),
        (lambda answer: {**answer, "head": None}, "response_invalid"),
        (lambda answer: {**answer, "next_after": "x"}, "response_invalid"),
        (lambda answer: {**answer, "entries": [*answer["entries"], {"entry": {"body": "x"}}]}, "header_invalid"),
    ],
)
def test_bad_log_pages(
    tool: Tool, hub: HubFake, account: User, change: Callable[[dict[str, Any]], Any], reason: str
) -> None:
    org = private_org(hub, account)
    original = hub.r_log
    hub.override("r_log", lambda request, body, org: (200, change(original(request, body, org)[1])))
    assert tool.run("org", "show", "--org", org)[1]["reason"] == reason


def test_log_pages_are_followed(tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(account_module, "PAGE", 1)
    org = team(tool)
    tool.run("wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "One")
    tool.run("wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Two")
    assert len(tool.run("wg", "list", "--org", org)[1]["workgroups"]) == 3
    original = hub.r_log

    def stuck(request: Any, body: Any, org: str) -> tuple[int, Any]:
        status, answer = original(request, body, org)
        return status, {**answer, "next_after": 0 if request.query.get("after") else answer["next_after"]}

    hub.override("r_log", stuck)
    assert tool.run("wg", "list", "--org", org)[1]["reason"] == "response_invalid"


def test_log_of_another_founder_is_untrusted(tool: Tool, hub: HubFake, account: User) -> None:
    """A hub that writes an org in which the user "accepted" with a key that is not the user's: the log verifies
    (L1-L8), but neither genesis nor an accept of the user carries the user's key, so the founder is untrusted."""
    stranger = hub.add_user(private_org=False)
    org = hub.create_org(stranger, private=False, name="Trap", display_name="Eve")
    found = hub.orgs[org]
    code = invite_format.generate_code()
    secrets_of = invite_format.invite_secrets(code)
    invite = {
        "type": "invite",
        "invite_id": secrets_of.invite_id,
        "pk_inv": secrets_of.pk_inv,
        "kind": "user",
        "role": "member",
        "wgs": {},
        "expires": "2999-01-01T00:00:00.000Z",
    }
    ts = "2026-01-01T00:00:00.000Z"
    found.log = build_batch(
        found.log, org=org, author=stranger.id, identity=stranger.identity, fields=[invite], ts=ts, held={}
    ).log
    fake = Identity.generate()
    accept = {"type": "accept", "invite_id": secrets_of.invite_id, "subject": account.id, "kind": "user"}
    built = build_batch(
        found.log,
        org=org,
        author=account.id,
        identity=fake,
        fields=[{**accept, "pub": fake.public()}],
        ts=ts,
        held={(ORG, org, 1): hub.org_key(org, stranger), (WG, found.log.state.default_wg, 1): b"w" * 32},
        invite=secrets_of.signing,
    )
    found.log = check_batch(found.log, built.entries, built.wraps, wrapped_by=account.id).log
    assert tool.run("org", "show", "--org", org)[1]["reason"] == "founder_untrusted"
    # status skips the org it cannot verify
    assert tool.run("status")[1]["display_name"] == "Ada"


def test_events_must_be_a_list_and_bad_events_are_skipped(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    hub.store_event(org, {"header": {"kind": "org.profile", "author": "nobody"}})
    hub.store_event(org, {"header": {"kind": "org.profile", "author": account.id, "lh": 0, "epoch": 1}, "ct": "x"})
    # opening the private org as its admin names it "Privat <own name>" (orgname.py)
    assert tool.run("org", "show", "--org", org)[1]["name"] == "Privat Ada"
    hub.hooks[("GET", f"/v1/scopes/{org}/events")] = lambda b, r: (200, {"events": "x"})
    assert tool.run("org", "show", "--org", org)[1]["reason"] == "response_invalid"
    assert tool.run("org", "list")[1]["orgs"][0]["name"] is None


def test_event_pages_are_followed(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    original = hub.r_events

    def paged(request: Any, body: Any, scope: str) -> tuple[int, Any]:
        status, answer = original(request, body, scope)
        after = int(request.query.get("after", "0"))
        first = answer["events"][:1]
        more = bool(answer["events"][1:])
        return status, {**answer, "events": first, "next_after": first[0]["scope_seq"] if more else after}

    hub.override("r_events", paged)
    shown = tool.run("org", "show", "--org", org)[1]
    assert (shown["name"], shown["members"][0]["name"]) == ("Privat Ada", "Ada")


def test_names_of_non_admins_and_wrong_refs_are_ignored(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    key = hub.org_key(org, account)
    hub.add_event(org, account, key, "member.profile", {"display_name": "Mallory"}, lh=0, ref="someone-else")
    hub.add_event(org, account, key, "org.profile", ["not", "an", "object"], lh=0)  # type: ignore[arg-type]
    hub.add_event(org, account, key, "org.profile", {"name": 5}, lh=0)
    shown = tool.run("org", "show", "--org", org)[1]
    assert shown["name"] == "Privat Ada"
    assert shown["members"][0]["name"] == "Ada"


# --- invitations and joining ---


def test_invite_and_join(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    org = team(tool)
    wg = tool.run("wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Research")[1]["wg_id"]
    invited = tool.run("org", "invite", "--org", org, "--role", "admin", "--wg", f"{wg}:read")[1]
    assert invited["secret_fields"] == ["invite_link"]
    assert invited["invite_link"].startswith(f"{hub.origin}/invite#")
    code = invited["invite_link"].split("#", 1)[1]
    assert all(code.encode() not in body for body in hub.bodies)
    # the invitee: an existing user with its own agent on another computer
    other_tool = make_tool(tmp_path / "other")
    bob = hub.add_user(display_name="Bob")
    pair_user(other_tool, hub, bob)
    joined = other_tool.run("org", "join", stdin=invited["invite_link"] + "&p=x&f=y\n")[1]
    assert (joined["org_id"], joined["role"], joined["org_name"]) == (org, "admin", "Acme")
    assert "message" not in joined
    state = hub.orgs[org].log.state
    assert state.is_admin(bob.id)
    assert state.wg_access(bob.id, wg) == "read"
    shown = other_tool.run("org", "show", "--org", org)[1]
    assert {member["name"] for member in shown["members"]} == {"Ada", "Bob"}
    # the hub serves wraps of other members too: valid ones for someone else are not used as keys
    hub.override("r_wraps", lambda request, body: (200, {"wraps": hub.wraps}))
    assert tool.run("org", "invite", "--org", org)[1]["ok"] is True
    hub.restore("r_wraps")
    # used once
    again = other_tool.run("org", "join", env={"AGENT_PLATFORM_INVITE": invited["invite_link"]})[1]
    assert again["reason"] == "invite_consumed"
    # the inviter grants Bob write access with history
    granted = tool.run("wg", "grant", "--wg", wg, "--user", bob.id, "--access", "write", "--history")[1]
    assert granted["access"] == "write"
    assert hub.orgs[org].log.state.wg_access(bob.id, wg) == "write"


def test_an_invitation_carries_the_inviters_message(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    """Rule E-28: the inviter's personal message is sealed in the package and printed where the invitee joins."""
    org = team(tool)
    text = "Willkommen, <b>Bob</b>: https://example.com"
    assert tool.run("org", "invite", "--org", org, "--message", "a\nb")[1]["error"] == "invalid_argument"
    invited = tool.run("org", "invite", "--org", org, "--message", "-", stdin=f"{text}\n")[1]
    assert all(b"Willkommen" not in body for body in hub.bodies)
    other_tool = make_tool(tmp_path / "other")
    pair_user(other_tool, hub, hub.add_user(display_name="Bob"))
    joined = other_tool.run("org", "join", stdin=invited["invite_link"])[1]
    assert joined["message"] == text


def test_org_show_lists_the_invitation_states(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    """KOR-36: the inviter sees per invitation the hub's status: open, opened, registered or accepted."""
    org = team(tool)
    links = [tool.run("org", "invite", "--org", org)[1] for _ in range(4)]
    untouched, opened, registered, accepted = (str(item["invite_id"]) for item in links)
    hub.invites[opened]["opened_at"] = "2026-11-23T20:00:00.000Z"
    hub.invites[registered]["registered"] = True
    other_tool = make_tool(tmp_path / "other")
    bob = hub.add_user(display_name="Bob")
    pair_user(other_tool, hub, bob)
    assert other_tool.run("org", "join", stdin=links[3]["invite_link"])[1]["org_id"] == org
    # an open invitation the hub does not list, or lists as accepted while the log has no accept, is not shown
    gone = str(tool.run("org", "invite", "--org", org)[1]["invite_id"])
    del hub.invites[gone]
    used = str(tool.run("org", "invite", "--org", org)[1]["invite_id"])
    hub.invites[used] |= {"used": True, "used_by": bob.id}
    shown = tool.run("org", "show", "--org", org)[1]
    states = {item["invite_id"]: item for item in shown["invites"]}
    assert [item["invite_id"] for item in shown["invites"]] == [accepted, registered, opened, untouched]
    assert {key: item["status"] for key, item in states.items()} == {
        untouched: "open",
        opened: "opened",
        registered: "registered",
        accepted: "accepted",
    }
    assert states[opened]["opened_at"] == "2026-11-23T20:00:00.000Z"
    assert states[accepted]["accepted_by"] == bob.id
    assert states[accepted]["opened_at"] is not None
    assert states[untouched]["accepted_by"] is None
    assert states[untouched]["role"] == "member"
    # the open ones stay in `open_invites` as before
    assert {item["invite_id"] for item in shown["open_invites"]} == {untouched, opened, registered, gone, used}
    # a member who is not an admin gets no invitation states (the hub list is for admins)
    assert "invites" not in other_tool.run("org", "show", "--org", org)[1]
    # the hub list fails: the command reports it like every other call
    hub.hooks[("GET", f"/v1/orgs/{org}/invites")] = lambda b, r: (503, {"error": "unavailable"})
    assert tool.run("org", "show", "--org", org)[1]["hub_error"] == "unavailable"


def test_join_errors(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    org = team(tool)
    invited = tool.run("org", "invite", "--org", org)[1]
    other_tool = make_tool(tmp_path / "other")
    bob = hub.add_user(display_name="Bob")
    pair_user(other_tool, hub, bob)
    assert other_tool.run("org", "join")[1]["error"] == "invalid_argument"
    assert other_tool.run("org", "join", stdin="https://x/invite#nonsense")[1]["error"] == "invalid_argument"
    original = hub.r_lookup

    def tampered(change: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        hub.override("r_lookup", lambda request, body: (200, change(original(request, body)[1])))

    tampered(lambda answer: {**answer, "package_ct": answer["package_ct"][:-4] + "AAAA"})
    assert other_tool.run("org", "join", stdin=invited["invite_link"])[1]["reason"] == "invite_code_invalid"
    tampered(lambda answer: {**answer, "log": None})
    assert other_tool.run("org", "join", stdin=invited["invite_link"])[1]["reason"] == "log_empty"
    tampered(lambda answer: {**answer, "log": answer["log"][:1]})
    assert other_tool.run("org", "join", stdin=invited["invite_link"])[1]["reason"] == "log_rollback"
    tampered(lambda answer: {**answer, "log_head": {"seq": 0, "hash": "x"}})
    assert other_tool.run("org", "join", stdin=invited["invite_link"])[1]["reason"] == "log_chain"
    hub.override("r_lookup", original)
    second = tool.run("org", "invite", "--org", org)[1]
    hub.orgs[org].log = hub.orgs[org].log  # the second invitation stays open
    invite_id = second["invite_id"]
    hub.invites[invite_id]["package_ct"] = hub.invites[invited["invite_id"]]["package_ct"]
    assert other_tool.run("org", "join", stdin=second["invite_link"])[1]["reason"] == "invite_code_invalid"
    assert other_tool.run("org", "join", stdin="https://x/invite#AAAAA-AAAAA-AAAAA-AAAAA-AAAAAA")[1]["hub_error"] == (
        "invite_unknown"
    )


def test_join_seq_conflict_is_retried(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    org = team(tool)
    invited = tool.run("org", "invite", "--org", org)[1]
    other_tool = make_tool(tmp_path / "other")
    bob = hub.add_user(display_name="Bob")
    pair_user(other_tool, hub, bob)
    calls: list[int] = []

    def conflict(body: Any, request: Any) -> tuple[int, Any] | None:
        calls.append(1)
        return (409, {"error": "seq_conflict"}) if len(calls) == 1 else None

    hub.hooks[("POST", f"/v1/orgs/{org}/log")] = conflict
    assert other_tool.run("org", "join", stdin=invited["invite_link"])[1]["ok"] is True
    assert len(calls) == 2
    third = tool.run("org", "invite", "--org", org)[1]
    carol_tool = make_tool(tmp_path / "carol")
    carol = hub.add_user(display_name="Carol")
    pair_user(carol_tool, hub, carol)
    hub.hooks[("POST", f"/v1/orgs/{org}/log")] = lambda b, r: (409, {"error": "seq_conflict"})
    assert carol_tool.run("org", "join", stdin=third["invite_link"])[1]["hub_error"] == "seq_conflict"


def test_join_whose_answer_got_lost(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    """KOR-36: the hub stored the `accept` but its answer got lost; the membership and the verified log say joined."""
    org = team(tool)
    invited = tool.run("org", "invite", "--org", org)[1]
    other_tool = make_tool(tmp_path / "other")
    bob = hub.add_user(display_name="Bob")
    pair_user(other_tool, hub, bob)
    path = ("POST", f"/v1/orgs/{org}/log")
    sent: list[int] = []

    def refused(body: Any, request: Any) -> tuple[int, Any]:
        sent.append(1)
        return 503, {"error": "unavailable"}

    # not stored, and the membership cannot be read either: the failure is reported
    hub.hooks[path] = refused
    hub.hooks[("GET", "/v1/me")] = lambda body, request: (503, {"error": "unavailable"}) if sent else None
    failed = other_tool.run("org", "join", "--display-name", "Bob", stdin=invited["invite_link"])[1]
    assert failed["hub_error"] == "unavailable"
    del hub.hooks[("GET", "/v1/me")]
    # not stored, and no member: the failure is reported
    assert other_tool.run("org", "join", stdin=invited["invite_link"])[1]["hub_error"] == "unavailable"

    def stored_but_lost(body: Any, request: Any) -> tuple[int, Any]:
        hub.r_log_append(request, body, org)
        return 503, {"error": "unavailable"}

    hub.hooks[path] = stored_but_lost
    joined = other_tool.run("org", "join", stdin=invited["invite_link"])[1]
    assert (joined["ok"], joined["org_id"], joined["role"]) == (True, org, "member")
    assert hub.orgs[org].log.state.member(bob.id) is not None


def test_joined_log_checks_the_accept(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    org = team(tool)
    invited = tool.run("org", "invite", "--org", org)[1]
    unused = tool.run("org", "invite", "--org", org)[1]
    other_tool = make_tool(tmp_path / "other")
    bob = hub.add_user(display_name="Bob")
    pair_user(other_tool, hub, bob)
    assert other_tool.run("org", "join", stdin=invited["invite_link"])[1]["ok"] is True
    log = hub.orgs[org].log
    head = log.head.to_json()

    def joined(user: str, invite: str, package_head: dict[str, Any]) -> Any:
        stub: Any = type(
            "Stub", (), {"user_id": user, "forget": lambda self, o: None, "org_log": lambda self, o: log}
        )()
        return orgs.joined_log(stub, org, invite, package_head)

    assert joined(bob.id, invited["invite_id"], head) is log
    for user, invite, package_head, reason in (
        (bob.id, unused["invite_id"], head, "log_accept"),
        (bob.id, "unknown", head, "log_accept"),
        (account.id, invited["invite_id"], head, "log_accept"),
        (uuid7(), invited["invite_id"], head, "log_accept"),
        (bob.id, invited["invite_id"], {"seq": 1, "hash": "x"}, "log_rollback"),
    ):
        with pytest.raises(PlatformError) as refused:
            joined(user, invite, package_head)
        assert refused.value.fields["reason"] == reason, (user, invite)


def test_join_without_the_org_key_sends_no_profile(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    org = team(tool)
    invited = tool.run("org", "invite", "--org", org)[1]
    secrets_of = invite_format.invite_secrets(orgs.parse_link(invited["invite_link"]))
    package = invite_format.open_package(secrets_of, hub.invites[invited["invite_id"]]["package_ct"])
    package["keys"] = [key for key in cast(list[dict[str, Any]], package["keys"]) if key["scope"] != ORG]
    hub.invites[invited["invite_id"]]["package_ct"] = invite_format.seal_package(secrets_of, package)
    other_tool = make_tool(tmp_path / "other")
    bob = hub.add_user(display_name="Bob")
    pair_user(other_tool, hub, bob)
    assert other_tool.run("org", "join", stdin=invited["invite_link"])[1]["reason"] == "epoch_stale"


def test_invite_refusals(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    org = team(tool)
    assert tool.run("org", "invite", "--org", org, "--expires-hours", "0")[1]["error"] == "invalid_argument"
    assert tool.run("org", "invite", "--org", org, "--wg", "nope")[1]["error"] == "invalid_argument"
    unknown = "01a1ee56-5e00-7242-9e24-f87629ad2977"
    assert tool.run("org", "invite", "--org", org, "--wg", unknown)[1]["error"] == "invalid_argument"
    hub.hooks[("POST", f"/v1/orgs/{org}/invites")] = lambda b, r: (200, {"invite_id": "x", "seq": 1})
    assert tool.run("org", "invite", "--org", org)[1]["reason"] == "response_invalid"
    hub.hooks.clear()
    # a member who is not admin
    invited = tool.run("org", "invite", "--org", org, "--role", "member")[1]
    other_tool = make_tool(tmp_path / "other")
    bob = hub.add_user(display_name="Bob")
    pair_user(other_tool, hub, bob)
    other_tool.run("org", "join", stdin=invited["invite_link"])
    for argv in (
        ["org", "invite", "--org", org],
        ["wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "X"],
        ["device", "assign", "--wg", hub.orgs[org].log.state.default_wg],
    ):
        assert other_tool.run(*argv)[1]["error"] == "not_admin", argv
    assert (
        other_tool.run("wg", "grant", "--wg", hub.orgs[org].log.state.default_wg, "--user", bob.id)[1]["error"]
        == "not_admin"
    )


def test_invite_seq_conflict(tool: Tool, hub: HubFake, account: User) -> None:
    org = team(tool)
    calls: list[int] = []

    def conflict(body: Any, request: Any) -> tuple[int, Any] | None:
        calls.append(1)
        return (409, {"error": "seq_conflict"}) if len(calls) == 1 else None

    hub.hooks[("POST", f"/v1/orgs/{org}/invites")] = conflict
    assert tool.run("org", "invite", "--org", org)[1]["ok"] is True
    assert len(calls) == 2


def test_foreign_wraps_are_ignored(tool: Tool, hub: HubFake, account: User) -> None:
    org = team(tool)
    # a stranger (not a member) wraps a key for the user: W1/W2 fail, the wrap is ignored, the real one is used
    stranger = hub.add_user()
    hub.add_wrap(stranger, WrapSlot(ORG, org, 1, account.id), account.identity.kem_public(), b"s" * 32)
    assert tool.run("org", "invite", "--org", org)[1]["ok"] is True
    # without the user's own wraps the keys are missing
    hub.wraps = [wrap for wrap in hub.wraps if not (wrap["scope_id"] == org and wrap["recipient_id"] == account.id)]
    hub.add_wrap(stranger, WrapSlot(ORG, org, 1, account.id), account.identity.kem_public(), b"s" * 32)
    assert tool.run("org", "invite", "--org", org)[1]["reason"] == "epoch_stale"
    assert tool.run("wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "R")[1]["reason"] == "epoch_stale"
    hub.hooks[("GET", "/v1/wraps")] = lambda b, r: (200, {"wraps": "x"})
    assert tool.run("org", "invite", "--org", org)[1]["reason"] == "response_invalid"


def test_wrap_for_someone_else_is_ignored(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    org = team(tool)
    record = next(wrap for wrap in hub.wraps if wrap["scope"] == WG and wrap["recipient_id"] == account.id)
    hub.wraps.append({**record, "recipient_id": account.id, "scope_id": hub.orgs[org].log.state.default_wg})
    original = hub.r_wraps

    def other_recipient(request: Any, body: Any) -> tuple[int, Any]:
        status, answer = original(request, body)
        return status, {"wraps": [{**w, "recipient_id": "x"} if w["scope"] == WG else w for w in answer["wraps"]]}

    hub.override("r_wraps", other_recipient)
    assert tool.run("org", "invite", "--org", org)[1]["reason"] == "epoch_stale"


# --- workgroups ---


def test_wg_grant_errors(tool: Tool, hub: HubFake, account: User) -> None:
    org = team(tool)
    wg = hub.orgs[org].log.state.default_wg
    assert tool.run("wg", "grant", "--wg", wg, "--user", "nope")[1]["error"] == "invalid_argument"
    unknown = "01a1ee56-5e00-7242-9e24-f87629ad2977"
    assert tool.run("wg", "grant", "--wg", unknown, "--user", unknown)[1]["error"] == "no_org"
    # a grant to someone who is no member is refused before anything is sent
    assert tool.run("wg", "grant", "--wg", wg, "--user", unknown)[1]["error"] == "not_found"


def test_append_reports_crypto_refusals(tool: Tool, hub: HubFake, account: User) -> None:
    """A batch the log rules refuse is never sent (here: a grant to someone who is no member)."""
    org = team(tool)
    wg = hub.orgs[org].log.state.default_wg
    head = hub.orgs[org].log.head
    opened = Account.open(Home.from_env(tool.env))
    try:
        with pytest.raises(PlatformError) as caught:
            orgs._append(opened, org, [{"type": "grant", "subject": uuid7(), "wg": wg, "access": "read"}])
    finally:
        opened.close()
    assert caught.value.code == "not_admin"
    assert hub.orgs[org].log.head == head


def test_wg_grant_follows_the_web(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    """`grantPlan`: neither the default nor an archived workgroup (`forbidden`); nothing to do for the same access."""
    org = team(tool)
    default = hub.orgs[org].log.state.default_wg
    research = tool.run("wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Research")[1]["wg_id"]
    old = tool.run("wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Old")[1]["wg_id"]
    invited = tool.run("org", "invite", "--org", org)[1]
    other_tool = make_tool(tmp_path / "other")
    bob = hub.add_user(display_name="Bob")
    pair_user(other_tool, hub, bob)
    assert other_tool.run("org", "join", stdin=invited["invite_link"])[1]["ok"] is True
    assert tool.run("wg", "archive", "--wg", old)[1]["changed"] is True
    for wg in (default, old):
        refused = tool.run("wg", "grant", "--wg", wg, "--user", bob.id)[1]
        assert (refused["error"], refused["reason"]) == ("invalid_argument", "forbidden")
    head = hub.orgs[org].log.head
    granted = tool.run("wg", "grant", "--wg", research, "--user", bob.id, "--access", "read")[1]
    assert (granted["changed"], granted["access"], granted["seq"]) == (True, "read", head.seq + 1)
    again = tool.run("wg", "grant", "--wg", research, "--user", bob.id, "--access", "read")[1]
    assert (again["changed"], hub.orgs[org].log.head.seq) == (False, head.seq + 1)
    assert tool.run("wg", "grant", "--wg", research, "--user", bob.id)[1]["changed"] is True
    assert hub.orgs[org].log.state.explicit_access(bob.id, research) == "write"


def test_wg_create_seq_conflict_gives_up(tool: Tool, hub: HubFake, account: User) -> None:
    org = team(tool)
    hub.hooks[("POST", f"/v1/orgs/{org}/log")] = lambda b, r: (409, {"error": "seq_conflict"})
    assert (
        tool.run("wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "R")[1]["hub_error"]
        == "seq_conflict"
    )
    hub.hooks[("POST", f"/v1/orgs/{org}/log")] = lambda b, r: (200, {"head": {"seq": 99, "hash": "x"}})
    assert (
        tool.run("wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "R")[1]["reason"]
        == "response_invalid"
    )


# --- platform device ---


def test_device_assign(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    device, seq = hub.certify_device()
    other, other_seq = hub.certify_device()
    hub.candidates[wg] = [
        "junk",
        {"device_id": device, "platform_seq": True},
        {"device_id": other, "platform_seq": seq},
        {"device_id": device, "platform_seq": seq},
    ]
    document = tool.run("device", "assign", "--wg", wg)[1]
    assert (document["device_id"], document["cred_wrap"]) == (device, True)
    state = hub.orgs[org].log.state
    assert state.assigned(device, wg)
    slots = {(w["scope"], w["scope_id"], w["recipient_id"]) for w in hub.wraps}
    assert {(ORG, org, device), (WG, wg, device), ("cred", account.id, device)} <= slots
    # the next candidate: the assigned device is skipped
    hub.candidates[wg].append({"device_id": other, "platform_seq": other_seq})
    assert tool.run("device", "assign", "--wg", wg)[1]["device_id"] == other
    # and the log with platform devices verifies against the platform log
    assert len(tool.run("org", "show", "--org", org)[1]["workgroups"][0]["devices"]) == 2
    assert tool.run("device", "assign", "--wg", wg)[1]["error"] == "no_device"


def test_device_assign_refusals(tool: Tool, hub: HubFake, account: User) -> None:
    team_org = team(tool)
    team_wg = hub.orgs[team_org].log.state.default_wg
    assert tool.run("device", "assign", "--wg", team_wg)[1]["reason"] == "platform_access_denied"
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    hub.hooks[("GET", f"/v1/workgroups/{wg}/device-candidates")] = lambda b, r: (200, {"candidates": None})
    assert tool.run("device", "assign", "--wg", wg)[1]["reason"] == "response_invalid"
    hub.hooks.clear()
    hub.platform_entries[0] = {**hub.platform_entries[0], "sig": hub.platform_entries[0]["sig"][::-1]}
    assert tool.run("device", "assign", "--wg", wg)[1]["error"] == "hub_refused"


def test_device_assign_platform_head_must_match(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    original = hub.r_platform_log
    hub.override("r_platform_log", lambda r, b: (200, {**original(r, b)[1], "head": {"seq": 7}}))
    assert tool.run("device", "assign", "--wg", wg)[1]["reason"] == "log_chain"


def test_device_assign_with_another_root_key(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    other_root = "A" * 43
    result = tool.run("device", "assign", "--wg", wg, "--platform-root-key", other_root)[1]
    assert result["error"] == "hub_refused"
    assert tool.run("device", "assign", "--wg", wg, "--platform-root-key", "short")[1]["error"] == "invalid_argument"


def test_device_assign_without_root_key(tool: Tool, hub: HubFake, account: User) -> None:
    state_file = tool.home / "state.json"
    state = json.loads(state_file.read_text())
    del state["platform_root_key"]
    state_file.write_text(json.dumps(state))
    wg = hub.orgs[private_org(hub, account)].log.state.default_wg
    assert tool.run("device", "assign", "--wg", wg)[1]["reason"] == "platform_root_key_missing"


def test_device_assign_without_credential_key(tool: Tool, hub: HubFake, capsys: pytest.CaptureFixture[str]) -> None:
    user = hub.add_user(cred=False)
    pair_user(tool, hub, user)
    wg = hub.orgs[private_org(hub, user)].log.state.default_wg
    device, seq = hub.certify_device()
    hub.candidates[wg] = [{"device_id": device, "platform_seq": seq}]
    assert tool.run("device", "assign", "--wg", wg)[1]["cred_wrap"] is False
    assert "no verified credential key" in capsys.readouterr().err


# --- diagnose ---


MISSING = [f"{entry.family}_missing" for entry in SUBSCRIPTIONS]
"""The findings of a user without any own subscription login: one per provider."""


def test_diagnose(tool: Tool, hub: HubFake, account: User) -> None:
    findings = tool.run("diagnose")[1]
    assert findings["healthy"] is False
    assert {item["reason"] for item in findings["findings"]} == {*MISSING, "no_device"}
    hub.devices[account.id] = [{"device_id": "d", "online": False}]
    tool.run("settings", "set", "--model-access", "api_key")
    reasons = {item["reason"] for item in tool.run("diagnose")[1]["findings"]}
    assert reasons == {"api_key_missing", "device_offline"}
    tool.run("credentials", "set-api-key", stdin="key-" + "x" * 10)
    hub.devices[account.id] = [{"device_id": "d", "online": True}, "junk"]
    assert tool.run("diagnose")[1] == {"ok": True, "healthy": True, "model_access": "api_key", "findings": []}
    tool.run("settings", "set", "--model-access", "platform")
    assert tool.run("diagnose")[1]["healthy"] is True


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (None, "claude_missing"),
        ({"token": "t", "email": None, "kind": "setup_token"}, None),
        (
            {"token": "t", "email": None, "kind": "login_token", "expires_at": "2000-01-01T00:00:00.000Z"},
            "claude_expired",
        ),
        ({"token": "t", "email": None, "kind": "login_token"}, "claude_expired"),
        # no time of the contract: the body is none of its kind
        ({"token": "t", "email": None, "kind": "login_token", "expires_at": "garbage"}, "claude_unreadable"),
        ({"token": "t", "email": None, "kind": "login_token", "expires_at": "2999-01-01T00:00:00.000Z"}, None),
    ],
)
def test_diagnose_subscription(
    tool: Tool, hub: HubFake, account: User, body: dict[str, Any] | None, reason: str | None
) -> None:
    hub.devices[account.id] = [{"device_id": "d", "online": True}]
    tool.run("settings", "set", "--model-access", "subscription")
    if body is not None:
        opened = Account.open(Home.from_env(tool.env))
        try:
            claude.store(opened, body, tool.env, replace=True, given="claude@example.com")
        finally:
            opened.close()
    found = [item["reason"] for item in tool.run("diagnose")[1]["findings"]]
    expected = MISSING if body is None else [reason]
    assert found == ([] if reason is None else expected)


def test_diagnose_unreadable_and_auto(tool: Tool, hub: HubFake, account: User) -> None:
    hub.devices[account.id] = [{"device_id": "d", "online": True}]
    tool.run("credentials", "set-api-key", stdin="key-" + "x" * 10)
    assert tool.run("diagnose")[1]["healthy"] is True  # auto with an API key
    hub.credentials[(account.id, "claude_subscription")] = UNREADABLE
    tool.run("settings", "set", "--model-access", "subscription")
    assert [f["reason"] for f in tool.run("diagnose")[1]["findings"]] == ["claude_unreadable"]


FOREVER = "2999-01-01T00:00:00.000Z"
OVER = "2000-01-01T00:00:00.000Z"
SERVING = {"pool": False, "orgs": ["01930001-0000-7000-8000-0000000000aa"]}
OWN = {"token": "t", "email": "claude@example.com", "kind": "login_token", "expires_at": FOREVER, "use": SERVING}


def _own(hub: HubFake, account: User, body: dict[str, Any], kind: str = "claude_subscription") -> str:
    """An own record that is not the primary one; a field of `body` that is None is left out."""
    content = {name: value for name, value in body.items() if value is not None}
    return add(hub, account.id, sealed(hub, account, content, kind=kind))


@pytest.mark.parametrize(
    ("changed", "reason"),
    [
        ({}, None),
        ({"use": {"pool": True, "orgs": []}}, None),
        ({"use": {"pool": False, "orgs": []}}, "claude_unused"),
        ({"use": None}, "claude_unused"),
        ({"expires_at": OVER}, "claude_expired"),
        ({"token": None}, "claude_expired"),
    ],
    ids=["an organization", "the pool", "only measured", "no use", "expired", "logged out"],
)
def test_diagnose_judges_an_own_record_that_is_not_the_primary_one(
    tool: Tool, hub: HubFake, account: User, changed: dict[str, Any], reason: str | None
) -> None:
    """ADR-1882: once its owner chose whom a subscription serves it is no primary one any more, and it is still the
    user's access."""
    hub.devices[account.id] = [{"device_id": "d", "online": True}]
    tool.run("settings", "set", "--model-access", "subscription")
    held = _own(hub, account, {**OWN, **changed})
    findings = tool.run("diagnose")[1]["findings"]
    assert [item["reason"] for item in findings] == ([] if reason is None else [reason])
    assert [item.get("subscription_ids") for item in findings] == [
        [held] if found == "claude_unused" else None for found in ([] if reason is None else [reason])
    ]
    if reason == "claude_unused":
        assert "agent-platform subscriptions use --id <id> --org <org_id>" in findings[0]["next"]


@each_kind()
def test_diagnose_judges_a_primary_record_by_its_use(
    tool: Tool, hub: HubFake, account: User, subscription_kind: str
) -> None:
    """Its mark stands for the own sessions only while its use does not leave them out."""
    hub.devices[account.id] = [{"device_id": "d", "online": True}]
    tool.run("settings", "set", "--model-access", "subscription")
    reasons = []
    for named in ([], [account.id]):
        content = {**body_of(subscription_kind), "use": {"pool": False, "orgs": named}}
        record = sealed(hub, account, content, kind=subscription_kind)
        hub.credentials[(account.id, subscription_kind)] = {"record": record, "version": 1}
        reasons.append([str(item["reason"]).endswith("_unused") for item in tool.run("diagnose")[1]["findings"]])
    assert reasons == [[True], []]


def test_diagnose_names_an_unused_login_the_list_leaves_out(tool: Tool, hub: HubFake, account: User) -> None:
    """Review 2 of #4243, finding 6: `subscriptions list` may not show the record, so the finding names its ID; an
    expired one beside it is none of them."""
    hub.devices[account.id] = [{"device_id": "d", "online": True}]
    tool.run("settings", "set", "--model-access", "subscription")
    _own(hub, account, {**OWN, "expires_at": OVER})
    held = _own(hub, account, {**OWN, "use": None})
    entry = {"id": held, "kind": "claude_subscription", "version": 1, "address": None, "owner_due": True}
    state_of(hub).own_addresses = [{**entry, "sealed": [], "due": []}]
    state_of(hub).unlisted.add(held)
    [finding] = tool.run("diagnose")[1]["findings"]
    assert (finding["reason"], finding["subscription_ids"]) == ("claude_unused", [held])
    assert "`subscription_ids`" in finding["next"]


@each_kind()
@pytest.mark.parametrize("replaced", [0, 1, 2])
def test_a_release_the_hub_mirrors_counts_only_for_the_opened_record(  # noqa: PLR0917
    tool: Tool,
    hub: HubFake,
    account: User,
    monkeypatch: pytest.MonkeyPatch,
    subscription_kind: str,
    replaced: int,
) -> None:
    """Review 2 of #4243, finding 4: the use of a record deleted and created again after the list was read, before it is
    opened (1) or right after it (2), is not the one of the new record; `status` and `diagnose` name nobody then."""
    hub.devices[account.id] = [{"device_id": "d", "online": True}]
    tool.run("settings", "set", "--model-access", "subscription")
    content = {**body_of(subscription_kind), "use": None}
    held, found = _own(hub, account, content, subscription_kind), state_of(hub)
    first = found.records[held]["record"]
    unsealed = {name: value for name, value in content.items() if value is not None}
    again = sealed(hub, account, unsealed, kind=subscription_kind, record_id=held)
    fetches: list[int] = []
    fetch = subscriptions.fetch

    def fetched(*args: Any) -> Any:
        fetches.append(len(fetches) + 1)
        if len(fetches) == replaced:
            found.records[held]["record"] = again
            found.uses.clear()
        return fetch(*args)

    monkeypatch.setattr(subscriptions, "fetch", fetched)

    def asked(command: str) -> dict[str, Any]:
        fetches.clear()
        found.records[held]["record"] = first
        found.uses[held] = dict(SERVING)
        return tool.run(command)[1]

    [row] = [item for item in asked("status")["credentials"] if item["kind"] == subscription_kind]
    assert row["use"] == ({"pool": False, "orgs": []} if replaced else SERVING)
    reasons = [item["reason"] for item in asked("diagnose")["findings"]]
    assert reasons == ([f"{BY_KIND[subscription_kind].family}_unused"] if replaced else [])


def test_diagnose_takes_any_own_record_that_serves(tool: Tool, hub: HubFake, account: User) -> None:
    """One usable record is enough, also one the hub does not list yet; without one the closest reason is named."""
    hub.devices[account.id] = [{"device_id": "d", "online": True}]
    tool.run("settings", "set", "--model-access", "subscription")
    _own(hub, account, {**OWN, "expires_at": OVER})
    _own(hub, account, {**OWN, "use": None})
    assert [item["reason"] for item in tool.run("diagnose")[1]["findings"]] == ["claude_unused"]
    held = _own(hub, account, OWN)
    state_of(hub).unlisted.add(held)
    assert [item["reason"] for item in tool.run("diagnose")[1]["findings"]] == ["claude_unused"]
    entry = {"id": held, "kind": "claude_subscription", "version": 1, "address": None, "owner_due": True}
    state_of(hub).own_addresses = [{**entry, "sealed": [], "due": []}]
    assert tool.run("diagnose")[1]["healthy"] is True


@pytest.mark.parametrize(
    ("task", "reason"),
    [
        ({"task": {"state": "failed"}, "transitions": []}, "task_failed"),
        ({"task": {"state": "closed"}}, "task_closed"),
        ({"task": {"state": "working"}}, "task_running"),
        ({"task": {"state": "scheduling"}, "transitions": [{"reason": "capacity_exhausted"}]}, "capacity_exhausted"),
        ({"task": {"state": "scheduling"}, "transitions": [{"reason": "<script>"}]}, "task_waiting"),
        ({"task": "x", "transitions": ["x"]}, "task_waiting"),
    ],
)
def test_diagnose_task(tool: Tool, hub: HubFake, account: User, task: dict[str, Any], reason: str) -> None:
    task_id = "01a1ee56-5e00-7242-9e24-f87629ad2977"
    hub.tasks[task_id] = task
    findings = tool.run("diagnose", "--task", task_id)[1]["findings"]
    assert findings[-1]["reason"] == reason
    assert "<script>" not in json.dumps(findings)


@pytest.mark.parametrize(
    ("hub_next", "reason"),
    [
        (None, "task_idle"),  # an older hub names no next step
        ("continues", "task_continues"),
        ("person", "task_needs_person"),
        ("merges", "task_merges"),
        ("watches_pull", "task_watches_pull"),
        ("nothing", "task_idle"),
        ("unknown", "task_unknown"),
    ],
)
def test_diagnose_says_of_a_resting_task_what_its_record_says(
    tool: Tool, hub: HubFake, account: User, hub_next: str | None, reason: str
) -> None:
    """ADR-4783: diagnose, the task page and `task show` answer from the one stored `hub_next`."""
    hub.devices[account.id] = [{"device_id": "d", "online": True}]
    task_id = "01a1ee56-5e00-7242-9e24-f87629ad2977"
    record = {"task_id": task_id, "category": "done", "reason": "idle", "hub_next": hub_next}
    hub.tasks[task_id] = {"task": {"task_id": task_id, "state": "idle"}, "attention": record}
    document = tool.run("diagnose", "--task", task_id)[1]
    assert document["findings"][-1]["reason"] == reason
    if reason != "task_idle":
        assert document["healthy"] is False
    # the record of another task says nothing about this one
    hub.tasks[task_id]["attention"] = {**record, "task_id": "01a1ee56-5e00-7242-9e24-f87629ad2978"}
    assert tool.run("diagnose", "--task", task_id)[1]["findings"][-1]["reason"] == "task_idle"


@pytest.mark.parametrize(
    ("state", "hub_next", "reason"),
    [
        ("working", "works", "task_running"),
        ("working", "person", "task_needs_person"),
        ("pending", "continues", "task_pending"),
        ("pending", "unknown", "task_unknown"),
        ("unknown", "unknown", "device_silent"),
        ("starting", "continues", "task_starting"),
    ],
)
def test_diagnose_names_a_task_that_does_not_rest_by_its_state(  # noqa: PLR0917 - the cases
    tool: Tool, hub: HubFake, account: User, state: str, hub_next: str, reason: str
) -> None:
    """ADR-4759, ADR-4783: the record decides only where it asks a person or the wait depends on a silent device."""
    hub.devices[account.id] = [{"device_id": "d", "online": True}]
    record = {"task_id": REFUSED_TASK, "category": "pending", "reason": "a_reason", "hub_next": hub_next}
    hub.tasks[REFUSED_TASK] = {"task": {"task_id": REFUSED_TASK, "state": state}, "attention": record}
    finding = tool.run("diagnose", "--task", REFUSED_TASK)[1]["findings"][-1]
    assert finding["reason"] == reason
    # a task that asks a person may still work, and no finding says more than the record proves
    assert "stands still" not in json.dumps(finding)


REFUSED_TASK = "01a1ee56-5e00-7242-9e24-f87629ad2977"
RETRY_AT = "2026-12-31T12:10:00.000Z"


@pytest.mark.parametrize(
    ("stop", "child", "record", "reason", "cause", "step"),
    [
        # the next try is planned: the task waits and does not work
        (
            "model_rate_limit",
            None,
            {"category": "blocked", "reason": "model_retry", "wait_until": RETRY_AT},
            "task_continues",
            "model_rate_limit",
            "continues it by itself",
        ),
        # the computer that continues it is silent: nobody knows whether it goes on (ADR-4783)
        (
            "model_rate_limit",
            None,
            {"category": "blocked", "reason": "model_retry", "wait_until": RETRY_AT, "hub_next": "unknown"},
            "task_unknown",
            None,
            "does not know",
        ),
        # nothing continues it: a person has the next step, by the cause
        (
            "model_authentication_failed",
            None,
            {"category": "needs_decision", "reason": "model_refused"},
            "task_needs_person",
            "model_authentication_failed",
            "signs in to it again",
        ),
        (
            "model_billing_error",
            None,
            {"category": "needs_decision", "reason": "model_refused"},
            "task_needs_person",
            "model_billing_error",
            "Add credit",
        ),
        (
            "model_overloaded",
            None,
            {"category": "needs_decision", "reason": "model_refused"},
            "task_needs_person",
            "model_overloaded",
            "write to the task",
        ),
        # its session got another access, which waits for quota: the turn goes on at that time
        (
            "model_authentication_failed",
            None,
            {"category": "blocked", "reason": "quota_wait", "wait_until": RETRY_AT},
            "task_continues",
            "model_authentication_failed",
            "continues it by itself",
        ),
        # without a time, or without credit, nothing says that it goes on
        (
            "model_authentication_failed",
            None,
            {"category": "blocked", "reason": "quota_wait", "wait_until": None},
            "task_needs_person",
            "model_authentication_failed",
            "signs in to it again",
        ),
        (
            "model_billing_error",
            None,
            {"category": "blocked", "reason": "quota_wait", "wait_until": RETRY_AT},
            "task_needs_person",
            "model_billing_error",
            "Add credit",
        ),
        # a subagent's turn was refused: the record says it, the task's own row does not
        (
            None,
            "model_overloaded",
            {"category": "blocked", "reason": "model_retry", "wait_until": RETRY_AT},
            "task_continues",
            "model_overloaded",
            "continues it by itself",
        ),
        # its credential was deleted afterwards: the missing access holds it, not the refusal before
        (
            "model_rate_limit",
            "model_rate_limit",
            {"category": "blocked", "reason": "model_access_missing"},
            "task_needs_person",
            "model_access_unavailable",
            "No model access serves",
        ),
        # its computer is silent: unknown whether the turn goes on, so no person is asked to continue it
        (
            "model_rate_limit",
            None,
            {"category": "blocked", "reason": "pulls_unheard"},
            "pulls_unheard",
            None,
            "Unknown whether",
        ),
        # an idle task that no refusal ended, and a record of another task, change nothing: the agent ended its turn
        (None, None, {"category": "done", "reason": "idle"}, "task_idle", None, "a new prompt continues"),
        (None, None, {"task_id": "other", "reason": "model_refused"}, "task_idle", None, "a new prompt continues"),
    ],
)
def test_diagnose_a_task_the_model_provider_refused(
    tool: Tool,
    hub: HubFake,
    account: User,
    *,
    stop: str | None,
    child: str | None,
    record: dict[str, Any],
    reason: str,
    cause: str | None,
    step: str,
) -> None:
    """ADR-4686, KONZEPT E-106: a wait is never presented as work, so diagnose names the cause and the next step."""
    main = {"state": "idle", "created_at": "2026-12-31T10:00:00.000Z", "state_reason": stop}
    children = [{**main, "created_at": "2026-12-31T11:00:00.000Z", "state_reason": child}] if child else []
    hub.tasks[REFUSED_TASK] = {
        "task": {"task_id": REFUSED_TASK, "state": "idle", "state_reason": stop},
        "attention": {"task_id": REFUSED_TASK, **record},
        "sessions": [{"session": session, "transitions": []} for session in [main, *children]],
        "transitions": [],
    }
    document = tool.run("diagnose", "--task", REFUSED_TASK)[1]
    found = document["findings"][-1]
    assert (found["reason"], found.get("cause")) == (reason, cause)
    assert step in found["next"]
    assert found.get("retry_at") == (RETRY_AT if reason == "task_continues" else None)
    if reason not in diagnose.HEALTHY:
        assert document["healthy"] is False


def test_diagnose_unknown_task_and_no_org(tool: Tool, hub: HubFake) -> None:
    user = hub.add_user(private_org=False)
    pair_user(tool, hub, user)
    result = tool.run("diagnose", "--task", "01a1ee56-5e00-7242-9e24-f87629ad2977")[1]
    assert (result["error"], result["hub_error"]) == ("invalid_argument", "not_found")
    hub.hooks[("GET", "/v1/tasks/01a1ee56-5e00-7242-9e24-f87629ad2977")] = lambda b, r: (403, {"error": "forbidden"})
    assert tool.run("diagnose", "--task", "01a1ee56-5e00-7242-9e24-f87629ad2977")[1]["hub_error"] == "forbidden"
    assert "no_org" in {item["reason"] for item in tool.run("diagnose")[1]["findings"]}


LOGIN = {"token": "t", "email": None, "kind": "login_token"}
UNREADABLE = {
    "record": {
        "header": {
            "id": "01a1ee56-5e00-7242-9e24-f87629ad2979",
            "kind": "claude_subscription",
            "version": 1,
            "epoch": 1,
        },
        "ct": "x",
        "sig": "y",
    },
    "version": 1,
}


@pytest.mark.parametrize("access", ["subscription", "auto"])
@pytest.mark.parametrize(
    ("credential", "reason"),
    [
        (None, "claude_missing"),
        ({**LOGIN, "expires_at": "2000-01-01T00:00:00.000Z"}, "claude_expired"),
        ("unreadable", "claude_unreadable"),
        ({**LOGIN, "expires_at": "2999-01-01T00:00:00.000Z"}, None),
    ],
)
@pytest.mark.parametrize("fallback", ["on", "off", None])
def test_diagnose_credentials_with_the_dfx_fallback(
    tool: Tool,
    hub: HubFake,
    account: User,
    *,
    access: str,
    credential: dict[str, Any] | str | None,
    reason: str | None,
    fallback: str | None,
) -> None:
    """ADR-081 section 1: with `fallback.own_to_dfx` on, a task falls back to DFX access when the own login
    cannot be used, so a missing, expired or unreadable login is no blocker; off (or a hub that sends no fallback
    settings, the default off) it still is."""
    hub.devices[account.id] = [{"device_id": "d", "online": True}]
    tool.run("settings", "set", "--model-access", access)
    if fallback is not None:
        assert tool.run("settings", "set", "--fallback", fallback)[0] == 0
    else:
        account.settings.pop("fallback", None)
    if credential == "unreadable":
        hub.credentials[(account.id, "claude_subscription")] = UNREADABLE
    elif credential is not None:
        opened = Account.open(Home.from_env(tool.env))
        try:
            login = cast(dict[str, Any], credential)
            claude.store(opened, login, tool.env, replace=True, given="claude@example.com")
        finally:
            opened.close()
    document = tool.run("diagnose")[1]
    named = MISSING if credential is None else [reason]
    expected = [] if reason is None or fallback == "on" else named
    assert [item["reason"] for item in document["findings"]] == expected
    assert document["healthy"] is (expected == [])


def test_diagnose_api_key_with_the_dfx_fallback(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-081 section 1: an explicit `api_key` preference has no fallback, so a missing key stays a blocker."""
    hub.devices[account.id] = [{"device_id": "d", "online": True}]
    tool.run("settings", "set", "--model-access", "api_key")
    assert [item["reason"] for item in tool.run("diagnose")[1]["findings"]] == ["api_key_missing"]
    tool.run("settings", "set", "--fallback", "on")
    document = tool.run("diagnose")[1]
    assert ([item["reason"] for item in document["findings"]], document["healthy"]) == (["api_key_missing"], False)


class _Ago(float):
    """A time `seconds` before the moment the test runs (the parameters are built at collection, long before)."""


def _at(seconds_ago: float) -> _Ago:
    return _Ago(seconds_ago)


def _resolved(value: Any) -> Any:
    """The parameters with every `_Ago` written as the hub writes a time, measured from now."""
    if isinstance(value, _Ago):
        moment = datetime.now(UTC) - timedelta(seconds=float(value))
        return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"
    if isinstance(value, dict):
        return {key: _resolved(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_resolved(item) for item in value]
    return value


def _session(state: str, created: _Ago, *transitions: tuple[str, _Ago]) -> dict[str, Any]:
    return {
        "session": {"state": state, "created_at": created},
        "usage": None,
        "transitions": [{"state": name, "at": at} for name, at in transitions],
    }


@pytest.mark.parametrize(
    ("sessions", "reason"),
    [
        # the incident: the prompt of the newest session waited for 10-20 minutes behind the device's catch-up
        ([_session("prompt_delivering", _at(1200), ("prompt_delivering", _at(900)))], "session_start_stuck"),
        ([_session("agent_starting", _at(700))], "session_start_stuck"),
        # a slow but working start (5 to 8 minutes under load) is no finding
        ([_session("agent_starting", _at(480))], "task_running"),
        # the newest transition into the state counts (a session that came back to it is measured from there)
        (
            [_session("prompt_delivering", _at(1200), ("prompt_delivering", _at(900)), ("prompt_delivering", _at(60)))],
            "task_running",
        ),
        (
            [_session("prompt_delivering", _at(1200), ("agent_starting", _at(1100)), ("prompt_delivering", _at(30)))],
            "task_running",
        ),
        ([_session("prompt_delivering", _at(60))], "task_running"),
        ([_session("working", _at(1200), ("prompt_delivering", _at(1100)))], "task_running"),
        # an earlier main session that was stuck before it was replaced has ended: it is not the task's state
        (
            [_session("stopped", _at(1200), ("prompt_delivering", _at(1200))), _session("working", _at(600))],
            "task_running",
        ),
        ([_session("working", _at(1200)), _session("agent_starting", _at(700))], "session_start_stuck"),
        # rows that do not have the contract's form are left out
        ("x", "task_running"),
        ([], "task_running"),
        (["x", {"session": "x"}, {"session": {"state": "agent_starting", "created_at": "garbage"}}], "task_running"),
        (
            [
                {"session": {"state": "agent_starting", "created_at": _at(900)}, "transitions": "x"},
                _session("working", _at(1000)),
            ],
            "session_start_stuck",
        ),
        (
            [
                {
                    "session": {"state": "agent_starting", "created_at": _at(900)},
                    "transitions": ["x", {"state": "agent_starting", "at": "garbage"}],
                }
            ],
            "session_start_stuck",
        ),
    ],
)
def test_diagnose_a_session_that_does_not_get_its_prompt(
    tool: Tool, hub: HubFake, account: User, sessions: Any, reason: str
) -> None:
    task_id = "01a1ee56-5e00-7242-9e24-f87629ad2977"
    hub.tasks[task_id] = {"task": {"state": "working"}, "sessions": _resolved(sessions), "transitions": []}
    document = tool.run("diagnose", "--task", task_id)[1]
    found = document["findings"][-1]
    assert found["reason"] == reason
    if reason == "session_start_stuck":
        assert "agent-platform session stop" in found["next"]
        assert document["healthy"] is False


@pytest.mark.parametrize(
    ("sessions", "reason"),
    [
        # 2026-12-26: a session its device resumed for a notice stayed `resuming`, with no prompt in the queue
        ([_session("resuming", _at(9000), ("suspended", _at(3000)), ("resuming", _at(700)))], "session_resume_stuck"),
        # a subagent, or an older session of the task, counts as well: a replaced one has ended
        (
            [_session("resuming", _at(9000), ("resuming", _at(700))), _session("working", _at(100))],
            "session_resume_stuck",
        ),
        # a slow but working resume, measured from the newest transition, never from the session's creation
        ([_session("resuming", _at(9000), ("resuming", _at(500)))], "task_running"),
        ([_session("resuming", _at(9000), ("resuming", _at(8000)), ("resuming", _at(60)))], "task_running"),
        ([_session("resuming", _at(9000))], "task_running"),
        # a session that came back
        ([_session("idle", _at(9000), ("resuming", _at(700)), ("idle", _at(650)))], "task_running"),
    ],
)
def test_diagnose_a_session_that_does_not_come_back(
    tool: Tool, hub: HubFake, account: User, sessions: Any, reason: str
) -> None:
    task_id = "01a1ee56-5e00-7242-9e24-f87629ad2977"
    hub.tasks[task_id] = {"task": {"state": "working"}, "sessions": _resolved(sessions), "transitions": []}
    document = tool.run("diagnose", "--task", task_id)[1]
    found = document["findings"][-1]
    assert found["reason"] == reason
    if reason == "session_resume_stuck":
        assert "agent-platform session stop" in found["next"]
        assert document["healthy"] is False


def _requested(created: _Ago, device: str | None = "d", **extra: Any) -> dict[str, Any]:
    row = {"state": "requested", "created_at": created, "device_id": device, "parent_session_id": None, **extra}
    return {"session": row, "usage": None, "transitions": []}


@pytest.mark.parametrize(
    ("task", "sessions", "reason"),
    [
        # a child on an online device whose start nobody decided, while its parent works
        ({"state": "working"}, [_requested(_at(40), parent_session_id="p")], "session_start_undecided"),
        ({"state": "working"}, [_requested(_at(10), parent_session_id="p")], "task_running"),
        # its device is offline: the check of the devices names it
        ({"state": "working"}, [_requested(_at(40), "gone", parent_session_id="p")], "task_running"),
        # a child without a device waits for one and names why itself
        ({"state": "working"}, [_requested(_at(40), None, parent_session_id="p")], "task_running"),
        # a main session nobody has judged, and one that waits for a named reason or a later attempt
        ({"state": "scheduling", "state_reason": None}, [_requested(_at(40), None)], "session_start_undecided"),
        ({"state": "scheduling", "state_reason": None}, [_requested(_at(10), None)], "task_waiting"),
        ({"state": "scheduling", "state_reason": "keys_pending"}, [_requested(_at(40), None)], "keys_pending"),
        (
            {"state": "scheduling", "state_reason": None},
            [_requested(_at(40), None, recovery_not_before=_at(-60))],
            "task_waiting",
        ),
        # an automatic attempt: its wait is over since a moment, or since longer than a decision takes
        (
            {"state": "scheduling", "state_reason": "recovering"},
            [_requested(_at(90), None, recovery_not_before=_at(10))],
            "task_waiting",
        ),
        (
            {"state": "scheduling", "state_reason": "recovering"},
            [_requested(_at(90), None, recovery_not_before=_at(40))],
            "session_start_undecided",
        ),
        (
            {"state": "scheduling", "state_reason": "recovering"},
            [_requested(_at(90), None, recovery_not_before=None)],
            "task_waiting",
        ),
        ({"state": "closed"}, [_requested(_at(40))], "task_closed"),
    ],
)
def test_diagnose_a_start_without_a_decision(  # noqa: PLR0917 - the fixtures and the case
    tool: Tool, hub: HubFake, account: User, task: dict[str, Any], sessions: Any, reason: str
) -> None:
    task_id = "01a1ee56-5e00-7242-9e24-f87629ad2977"
    hub.devices[account.id] = [{"device_id": "d", "online": True}, {"device_id": "gone", "online": False}]
    hub.tasks[task_id] = {"task": task, "sessions": _resolved(sessions), "transitions": []}
    document = tool.run("diagnose", "--task", task_id)[1]
    assert document["findings"][-1]["reason"] == reason
    assert document["healthy"] is False or reason == "task_running"


def test_diagnose_names_a_hub_that_no_longer_looks_for_late_starts_to_a_platform_admin(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """The rule that fires is a finding; one in order, one whose evaluation no longer counts and a refusal of the hub
    are none, and nobody else asks for the rules."""
    route = ("GET", "/v1/platform/alerts")
    row = {"rule": "agent-hub-start-unmeasured", "state": "firing", "stale_at": "2999-01-01T00:00:00.000Z"}
    roles: list[str] = ["support"]
    original = hub.r_me

    def me(request: Any, body: Any) -> tuple[int, Any]:
        status, answer = original(request, body)
        return status, {**answer, "platform_roles": roles}

    hub.override("r_me", me)
    answers: list[tuple[int, Any]] = [(200, {"alerts": [row]})]
    hub.hooks[route] = lambda body, request: answers[-1]

    def named() -> bool:
        return "starts_unmeasured" in [item["reason"] for item in tool.run("diagnose")[1]["findings"]]

    assert named() is False
    assert route not in [(request.method, request.path) for request in hub.requests]
    roles[:] = ["operator"]
    assert named() is True
    for other in (
        (200, {"alerts": [{**row, "state": "ok"}]}),
        (200, {"alerts": [{**row, "stale_at": "2026-01-01T00:00:00.000Z"}]}),
        (403, {"error": "forbidden"}),
    ):
        answers.append(other)
        assert named() is False, other
    answers.append((200, {"alerts": None}))
    assert tool.run("diagnose")[1]["reason"] == "response_invalid"


@pytest.mark.parametrize(
    ("decisions", "late"),
    [
        ({"pending": 3, "failed": 0, "oldest_requested_at": _at(90)}, True),
        ({"pending": 3, "failed": 0, "oldest_requested_at": _at(20)}, False),
        ({"pending": 2, "failed": 2, "oldest_requested_at": _at(90)}, False),
        ({"pending": 0, "failed": 0, "oldest_requested_at": None}, False),
        ("x", False),
    ],
)
def test_the_access_decisions_that_are_late(*, decisions: Any, late: bool) -> None:
    assert decisions_late({"access_decisions": _resolved(decisions)}, datetime.now(UTC)) is late


_IDLE = "01a1ee56-5e00-7242-9e24-f87629ad2979"
_WORKING = "01a1ee56-5e00-7242-9e24-f87629ad297a"
_PAUSED = "01a1ee56-5e00-7242-9e24-f87629ad297b"
_HELD = "01a1ee56-5e00-7242-9e24-f87629ad297d"
_CREDIT = "01a1ee56-5e00-7242-9e24-f87629ad297e"
_BUDGET = "01a1ee56-5e00-7242-9e24-f87629ad297f"


def _queued(state: str, received: _Ago, session: str = _IDLE, **extra: Any) -> dict[str, Any]:
    return {
        "event_id": "01a1ee56-5e00-7242-9e24-f87629ad2978",
        "state": state,
        "received_at": received,
        "session_id": session,
        **extra,
    }


def _late(reason: str, session: str = _IDLE, state: str = "waiting") -> dict[str, Any]:
    return _queued(state, _at(400), session, undelivered={"since": _at(100), "reason": reason})


@pytest.mark.parametrize(
    ("queue", "reason"),
    [
        # 2026-12-15: a prompt to an idle session waited minutes on a device whose delivery was held up
        ({"prompts": [_queued("waiting", _at(240))]}, "prompt_undelivered"),
        ({"prompts": [_queued("waiting", _at(30)), _late("not_taken")]}, "prompt_undelivered"),
        ({"prompts": [_late("session_paused", _PAUSED)]}, "prompt_undelivered"),
        # a session paused without a holding reason (here `user_paused`) does not hold its prompts on purpose
        ({"prompts": [_queued("waiting", _at(240), _PAUSED)]}, "prompt_undelivered"),
        # a session in a credit or budget stop holds its prompts on purpose: no finding before five minutes (no mark
        # yet) or after them (the hub's `session_held`, or no mark at all)
        ({"prompts": [_queued("waiting", _at(240), _CREDIT), _queued("waiting", _at(240), _BUDGET)]}, "task_idle"),
        ({"prompts": [_late("session_held", _HELD)]}, "task_idle"),
        # 2026-12-19 (tasks #1718 and #2216): `model_quota_exhausted` alone holds nothing - it outlives the wait the
        # hub lifted; without the attention record of a wait (`test_diagnose_a_prompt_held_by_a_quota_wait`) the
        # prompt is not delivered, never `task_running`
        ({"prompts": [_queued("waiting", _at(240), _HELD)]}, "prompt_undelivered"),
        ({"prompts": [_queued("waiting", _at(400), _HELD)]}, "prompt_undelivered"),
        ({"prompts": [_late("session_paused", _HELD)]}, "prompt_undelivered"),
        # a follow-up behind a running turn waits on purpose, also past five minutes (`session_working`)
        ({"prompts": [_queued("waiting", _at(240), _WORKING)]}, "task_idle"),
        ({"prompts": [_late("session_working", _WORKING)]}, "task_idle"),
        # a device that is offline (the devices check names it), a session that holds its prompts on purpose, one
        # that is not among the task's sessions, a delivery in progress or a withdrawal is no finding
        ({"prompts": [_late("device_offline", state="waiting_for_device")]}, "task_idle"),
        ({"prompts": [_late("session_held", _PAUSED), _late("session_ending")]}, "task_idle"),
        ({"prompts": [_queued("waiting", _at(240), "01a1ee56-5e00-7242-9e24-f87629ad297c")]}, "task_idle"),
        ({"prompts": [_queued("waiting", _at(30))]}, "task_idle"),
        ({"prompts": [_queued("waiting_for_device", _at(240)), _queued("withdrawing", _at(240))]}, "task_idle"),
        ({"prompts": []}, "task_idle"),
        # rows that do not have the contract's form are left out
        ({"prompts": "x"}, "task_idle"),
        ({"prompts": ["x", _queued("waiting", _at(240), received_at="garbage"), {"state": "waiting"}]}, "task_idle"),
    ],
)
def test_diagnose_a_prompt_that_does_not_reach_the_agent(
    tool: Tool, hub: HubFake, account: User, queue: dict[str, Any], reason: str
) -> None:
    task_id = "01a1ee56-5e00-7242-9e24-f87629ad2977"
    states = {
        _IDLE: ("idle", None),
        _WORKING: ("working", None),
        _PAUSED: ("suspended", "user_paused"),
        _HELD: ("suspended", "model_quota_exhausted"),
        _CREDIT: ("suspended", "credit_exhausted"),
        _BUDGET: ("suspended", "budget_exceeded"),
    }
    sessions = [
        {"session": {"session_id": key, "state": state, "state_reason": reason}}
        for key, (state, reason) in states.items()
    ]
    hub.tasks[task_id] = {"task": {"state": "idle"}, "sessions": [*sessions, "x", {"session": "x"}], "transitions": []}
    answer = {"task_id": task_id, "withdrawals": [], **_resolved(queue)}
    hub.hooks[("GET", f"/v1/tasks/{task_id}/queue")] = lambda body, request: (200, answer)
    document = tool.run("diagnose", "--task", task_id)[1]
    found = document["findings"][-1]
    assert found["reason"] == reason
    if reason == "prompt_undelivered":
        assert "agent-platform task queue" in found["next"]
        assert document["healthy"] is False


@pytest.mark.parametrize(
    ("attention", "reason"),
    [
        # a model-quota wait reported with `session_wait` sets the hub's `wait_until` without a `state_reason`: the
        # task's attention record names it (`quota_wait`, or `quota_choice` while DFX access could take over)
        ({"reason": "quota_wait", "ref_kind": "session", "ref_id": _IDLE}, "task_idle"),
        ({"reason": "quota_choice", "ref_kind": "session", "ref_id": _IDLE}, "task_idle"),
        # a held session (the urgency rule, ADR-1148) or one whose credit is used up holds its prompts on purpose
        ({"reason": "urgency_hold", "ref_kind": "session", "ref_id": _IDLE}, "task_idle"),
        ({"reason": "credit_empty", "ref_kind": "session", "ref_id": _IDLE}, "task_idle"),
        # a quota wait of another session, another reason or no record holds nothing
        ({"reason": "quota_wait", "ref_kind": "session", "ref_id": _PAUSED}, "prompt_undelivered"),
        ({"reason": "idle", "ref_kind": None, "ref_id": None}, "prompt_undelivered"),
        (None, "prompt_undelivered"),
        # a step ended and the agent is being woken for it: neither running nor finished (KONZEPT E-106)
        ({"reason": "wake_pending", "ref_kind": "session", "ref_id": _PAUSED}, "prompt_undelivered"),
    ],
)
def test_diagnose_a_prompt_held_by_a_quota_wait(
    tool: Tool, hub: HubFake, account: User, attention: dict[str, Any] | None, reason: str
) -> None:
    task_id = "01a1ee56-5e00-7242-9e24-f87629ad2977"
    sessions = [
        {"session": {"session_id": _IDLE, "state": "idle", "state_reason": None}},
        {"session": {"session_id": _PAUSED, "state": "suspended", "state_reason": "user_paused"}},
    ]
    record = None if attention is None else {"task_id": task_id, **attention}
    hub.tasks[task_id] = {"task": {"state": "idle"}, "sessions": sessions, "transitions": [], "attention": record}
    answer = {"task_id": task_id, "withdrawals": [], **_resolved({"prompts": [_queued("waiting", _at(240))]})}
    hub.hooks[("GET", f"/v1/tasks/{task_id}/queue")] = lambda body, request: (200, answer)
    assert tool.run("diagnose", "--task", task_id)[1]["findings"][-1]["reason"] == reason


@pytest.mark.parametrize(
    ("record", "prompts", "reason"),
    [
        # ADR-1517 section 10: a silent computer is unknown and used-up wakes are a standstill, never `task_running`
        ("pulls_unheard", [], "pulls_unheard"),
        ("pulls_unfinished", [], "pulls_unfinished"),
        # a prompt that does not arrive says more
        ("pulls_unheard", [_queued("waiting", _at(240))], "prompt_undelivered"),
        # any other reason, one of a malformed record included, is no finding of its own
        ("idle", [], "task_idle"),
        (7, [], "task_idle"),
    ],
)
def test_diagnose_a_pull_request_nobody_moves_on(  # noqa: PLR0917 - the cases
    tool: Tool, hub: HubFake, account: User, record: Any, prompts: list[dict[str, Any]], reason: str
) -> None:
    task_id = "01a1ee56-5e00-7242-9e24-f87629ad2977"
    sessions = [{"session": {"session_id": _IDLE, "state": "idle", "state_reason": None}}]
    attention = {"task_id": task_id, "reason": record, "ref_kind": "session", "ref_id": _IDLE}
    hub.tasks[task_id] = {"task": {"state": "idle"}, "sessions": sessions, "transitions": [], "attention": attention}
    answer = {"task_id": task_id, "withdrawals": [], **_resolved({"prompts": prompts})}
    hub.hooks[("GET", f"/v1/tasks/{task_id}/queue")] = lambda body, request: (200, answer)
    document = tool.run("diagnose", "--task", task_id)[1]
    assert document["findings"][-1]["reason"] == reason
    if reason != "task_idle":
        assert document["healthy"] is False


@pytest.mark.usefixtures("account")
@pytest.mark.parametrize("used_up", [True, False])
def test_diagnose_names_used_up_wakes_beside_a_failure(tool: Tool, hub: HubFake, *, used_up: bool) -> None:
    """ADR-1517 section 10. Red before: only the failure was named, and nobody saw that no session starts by itself."""
    task_id = "01a1ee56-5e00-7242-9e24-f87629ad2977"
    attention = {"task_id": task_id, "reason": "session_failed", **({"pulls_unfinished": True} if used_up else {})}
    hub.tasks[task_id] = {"task": {"state": "failed"}, "sessions": [], "transitions": [], "attention": attention}
    found = tool.run("diagnose", "--task", task_id)[1]["findings"]
    named = [item["reason"] for item in found if item["check"] == "task"]
    assert named == ["task_failed", *(["pulls_unfinished"] if used_up else [])]


@pytest.mark.usefixtures("account")
@pytest.mark.parametrize(
    "case",
    [
        ("wake_pending", "task_waking", "is waking its agent"),
        ("wake_unknown", "task_wake_unknown", "whether the agent works is unknown"),
        # the hub gave the wake up: page and API show the task as stuck, and so does diagnose
        ("wake_undelivered", "task_wake_undelivered", "The task is stuck: a step it waited for has ended"),
        # a send waits for a person, who need not be the one who asks here (ADR-4759)
        ("confirmation", "task_confirmation", "waits until the person whose account sends it confirms it"),
    ],
)
@pytest.mark.parametrize("since", ["2026-12-31T10:00:00.000Z", "garbage", None])
def test_diagnose_a_task_whose_agent_is_woken_for_a_step(
    tool: Tool, hub: HubFake, case: tuple[str, str, str], since: str | None
) -> None:
    """KONZEPT E-106: a task whose step ended and whose agent is being woken neither runs nor is it finished, whether
    its agent works is unknown while its device is away, and it is stuck once the hub gave the wake up. The finding
    names the cause and the beginning, a malformed time never."""
    record, found, says = case
    task_id = "01a1ee56-5e00-7242-9e24-f87629ad2977"
    sessions = [{"session": {"session_id": _IDLE, "state": "idle", "state_reason": None}}]
    attention = {"task_id": task_id, "reason": record, "ref_kind": "session", "ref_id": _IDLE, "since": since}
    hub.tasks[task_id] = {"task": {"state": "idle"}, "sessions": sessions, "transitions": [], "attention": attention}
    answer = {"task_id": task_id, "withdrawals": [], "prompts": []}
    hub.hooks[("GET", f"/v1/tasks/{task_id}/queue")] = lambda body, request: (200, answer)
    document = tool.run("diagnose", "--task", task_id)[1]
    finding = document["findings"][-1]
    assert finding["reason"] == found
    assert says in finding["next"]
    assert finding.get("since") == (since if since != "garbage" else None)
    assert (found in diagnose.GOES_ON) is (record == "wake_pending")
    if record != "wake_pending":
        assert document["healthy"] is False


@pytest.mark.usefixtures("account")
@pytest.mark.parametrize(
    "case",
    [
        ("ended_early", "stopped before its work was finished"),
        ("end_unchecked", "nobody checked whether the last turn stopped early"),
        ("end_unchecked", "Once its pull requests are merged or closed it still does"),  # red before: never closed
        ("result_unread", "has not read that result yet"),
        ("pull_missing", "no pull request holds the changes"),
        ("terminal_open", "a terminal is attached to its session"),
        ("files_unsaved", "holds files git does not"),
        ("files_unknown", "Unknown whether git holds every file"),
    ],
)
def test_diagnose_names_why_the_hub_cannot_prove_the_end_of_a_task(
    tool: Tool, hub: HubFake, case: tuple[str, str]
) -> None:
    """ADR-4681 section 9: the page shows such a task as unknown or stopped early, and diagnose said `task_running`,
    nothing to do. The finding has the record's reason and beginning, and the task is not healthy."""
    record, says = case
    task_id, since = "01a1ee56-5e00-7242-9e24-f87629ad2977", "2026-12-31T10:00:00.000Z"
    sessions = [{"session": {"session_id": _IDLE, "state": "idle", "state_reason": None}}]
    attention = {"task_id": task_id, "reason": record, "ref_kind": "session", "ref_id": _IDLE, "since": since}
    hub.tasks[task_id] = {"task": {"state": "idle"}, "sessions": sessions, "transitions": [], "attention": attention}
    answer = {"task_id": task_id, "withdrawals": [], "prompts": []}
    hub.hooks[("GET", f"/v1/tasks/{task_id}/queue")] = lambda body, request: (200, answer)
    document = tool.run("diagnose", "--task", task_id)[1]
    finding = document["findings"][-1]
    assert (finding["reason"], finding["since"]) == (record, since)
    assert says in finding["next"]
    assert document["healthy"] is False


@pytest.mark.parametrize("reason", ["files_unsaved", "files_unknown"])
def test_the_words_for_files_say_what_helps_for_an_earlier_session(reason: str) -> None:
    """ADR-4681 section 8: an earlier main session holds the task as well. Red before: the only advice was a prompt,
    which neither saves the files of a session that ended nor makes it report."""
    for words in (diagnose.REASONS[reason], window.RECORDS["blocked", reason]):
        assert "earlier session" in words
        assert "look at what it left" in words
        assert "close the task" in words


def test_diagnose_knows_every_reason_the_window_says_for_an_unproven_end() -> None:
    """Both read the same attention record, so a reason one of them names and the other does not is a gap."""
    assert {("blocked", reason) for reason in diagnose.UNPROVEN} <= set(window.RECORDS)


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        # the wait holds: the attention record names it, or the task's open urgency hold names the session
        (({"reason": "quota_wait", "ref_kind": "session", "ref_id": _HELD}, None), "task_idle"),
        (({"reason": "urgency_hold", "ref_kind": "session", "ref_id": _HELD}, None), "task_idle"),
        (({"reason": "question", "ref_kind": "operation", "ref_id": _IDLE}, {"session_id": _HELD}), "task_idle"),
        # 2026-12-19 (tasks #1718 and #2216): the hub lifted the wait, the session stayed `suspended` with the reason
        # `model_quota_exhausted` and its prompts `waiting`; diagnose said `task_running`
        (({"reason": "idle", "ref_kind": None, "ref_id": None}, None), "prompt_undelivered"),
        ((None, None), "prompt_undelivered"),
        ((None, {"session_id": _IDLE}), "prompt_undelivered"),
        ((None, "x"), "prompt_undelivered"),
    ],
)
def test_diagnose_a_prompt_to_a_session_whose_quota_wait_was_lifted(
    tool: Tool, hub: HubFake, account: User, case: tuple[dict[str, Any] | None, Any], reason: str
) -> None:
    attention, hold = case
    task_id = "01a1ee56-5e00-7242-9e24-f87629ad2977"
    sessions = [{"session": {"session_id": _HELD, "state": "suspended", "state_reason": "model_quota_exhausted"}}]
    record = None if attention is None else {"task_id": task_id, **attention}
    hub.tasks[task_id] = {
        "task": {"state": "idle"},
        "sessions": sessions,
        "transitions": [],
        "attention": record,
        "urgency_hold": hold,
    }
    answer = {"task_id": task_id, "withdrawals": [], **_resolved({"prompts": [_queued("waiting", _at(240), _HELD)]})}
    hub.hooks[("GET", f"/v1/tasks/{task_id}/queue")] = lambda body, request: (200, answer)
    document = tool.run("diagnose", "--task", task_id)[1]
    assert document["findings"][-1]["reason"] == reason
    if reason == "prompt_undelivered":
        assert document["healthy"] is False


# --- the generic call, status, display name ---


def test_api(tool: Tool, hub: HubFake, account: User) -> None:
    assert tool.run("api", "get", "/v1/me")[1]["answer"]["user_id"] == account.id
    body = '{"model_access":"auto","model_id":null,"locale":"de"}'
    assert tool.run("api", "PUT", "/v1/me/settings", "--body", body)[1]["answer"]["locale"] == "de"
    assert tool.run("api", "PUT", "/v1/me/settings", "--body", "-", stdin=body)[1]["ok"] is True
    for argv in (["TRACE", "/v1/me"], ["GET", "v1/me"], ["PUT", "/v1/me/settings", "--body", "{"]):
        assert tool.run("api", *argv)[1]["error"] == "invalid_argument"
    assert tool.run("api", "GET", "/v1/nothing")[1]["hub_error"] == "not_found"


def test_status_with_unverifiable_profiles(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    hub.hooks[("GET", f"/v1/scopes/{org}/events")] = lambda b, r: (403, {"error": "forbidden"})
    hub.credentials[(account.id, "github")] = {"record": {"header": {"epoch": 1}}, "version": 3}
    original = hub.r_credentials
    hub.override("r_credentials", lambda r, b: (200, {"credentials": [*original(r, b)[1]["credentials"], "junk"]}))
    status = tool.run("status")[1]
    assert status["display_name"] is None
    assert status["credentials"] == [{"kind": "github", "version": 3, "epoch": 1, "updated_at": "x"}]


def test_identity_mismatch_in_me(tool: Tool, hub: HubFake, account: User) -> None:
    other = hub.add_user()
    original = hub.r_me
    hub.override(
        "r_me", lambda r, b: (200, {**original(r, b)[1], "identity": {"kem_pub": other.identity.public()["kem"]}})
    )
    assert tool.run("status")[1]["reason"] == "identity_mismatch"


def test_crypto_refusal_mapping() -> None:
    assert orgs.crypto_refusal(CryptoError("log_rights")).code == "not_admin"
    assert orgs.crypto_refusal(CryptoError("epoch_stale")).fields == {"reason": "epoch_stale"}
    with pytest.raises(PlatformError):
        orgs.display_name("x" * 81)


def test_status_without_any_display_name(tool: Tool, hub: HubFake) -> None:
    user = hub.add_user(display_name="")
    pair_user(tool, hub, user)
    hub.create_org(user, private=False, name="Second", display_name="")
    assert tool.run("status")[1]["display_name"] is None


def test_record_signed_by_the_user_for_another_author_is_unreadable(tool: Tool, hub: HubFake, account: User) -> None:
    header = new_header(
        id="01a1ee56-5e00-7242-9e24-f87629ad2977",
        owner=account.id,
        kind="claude_subscription",
        version=1,
        epoch=1,
        author="01a1ee56-5e00-7242-9e24-f87629ad2978",
        ts="2026-01-01T00:00:00.000Z",
    )
    body = body_json({"token": "t", "email": None, "kind": "login_token"})
    record = seal_credential(account.cred_keys[1], header, body, account.identity.sig)
    hub.credentials[(account.id, "claude_subscription")] = {"record": record, "version": 1}
    row = tool.run("status")[1]["credentials"][0]
    assert (row["kind"], row["token_kind"], row["use"]) == ("claude_subscription", None, None)


def test_status_shows_every_own_subscription(tool: Tool, hub: HubFake, account: User) -> None:
    """The subscriptions of both programs by their ID, with their login and whom they serve; the other credentials as
    before."""
    tool.run("credentials", "set-api-key", stdin="key-" + "x" * 10)
    login = {"token": "t", "expires_at": FOREVER, "kind": "oauth_login"}
    first, program = _own(hub, account, OWN), _own(hub, account, login, "openai_subscription")
    state_of(hub).unlisted.add(first)
    entry = {"id": first, "kind": "claude_subscription", "version": 1, "address": None, "owner_due": True}
    state_of(hub).own_addresses = [{**entry, "sealed": [], "due": []}]
    rows = tool.run("status")[1]["credentials"]
    assert set(rows[0]) == {"kind", "version", "epoch", "updated_at"}
    assert [row["kind"] for row in rows] == ["anthropic_api_key", "openai_subscription", "claude_subscription"]
    shown = {row["id"]: (row["token_kind"], row["expires_at"], row["use"]) for row in rows[1:]}
    assert shown == {
        first: ("login_token", FOREVER, SERVING),
        program: ("oauth_login", FOREVER, {"pool": False, "orgs": []}),
    }
    assert rows[2]["updated_at"] is None  # only the list names the time


def test_join_a_device_invitation_is_refused(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    org = team(tool)
    found = hub.orgs[org]
    code = invite_format.generate_code()
    secrets_of = invite_format.invite_secrets(code)
    wg = found.log.state.default_wg
    entry = {
        "type": "invite",
        "invite_id": secrets_of.invite_id,
        "pk_inv": secrets_of.pk_inv,
        "kind": "device",
        "wgs": {wg: "device"},
        "expires": "2999-01-01T00:00:00.000Z",
    }
    built = build_batch(
        found.log,
        org=org,
        author=account.id,
        identity=account.identity,
        fields=[entry],
        ts="2026-01-01T00:00:00.000Z",
        held={},
    )
    found.log = built.log
    package = {
        "org": org,
        "org_name": "Acme",
        "wg_names": {},
        "founder": found.log.state.founder,
        "head": found.log.head.to_json(),
        "keys": [{"scope": ORG, "scope_id": org, "epoch": 1, "key": b64u_encode(hub.org_key(org, account))}],
        "hub_key": hub.r_config(None, None)[1]["hub_key"],  # type: ignore[arg-type]
        "v": 1,
    }
    hub.invites[secrets_of.invite_id] = {
        "org": org,
        "package_ct": invite_format.seal_package(secrets_of, package),
        "pk_inv": secrets_of.pk_inv,
    }
    other_tool = make_tool(tmp_path / "other")
    pair_user(other_tool, hub, hub.add_user(display_name="Bob"))
    link = f"{hub.origin}/invite#{invite_format.format_code(code)}"
    assert other_tool.run("org", "join", stdin=link)[1]["reason"] == "invite_not_in_log"


def test_anonymous_answer_that_is_no_json(tool: Tool) -> None:
    class Plain(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Length", "4")
            self.end_headers()
            self.wfile.write(b"html")

        def log_message(self, format: str, *args: object) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Plain)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        result = tool.run("pair", "--hub", f"http://127.0.0.1:{server.server_address[1]}")[1]
    finally:
        server.shutdown()
        server.server_close()
    assert result["reason"] == "response_invalid"


def test_pair_reports_no_display_name_when_me_fails_later(tool: Tool, hub: HubFake) -> None:
    user = hub.add_user()
    calls: list[int] = []

    def me(body: Any, request: Any) -> tuple[int, Any] | None:
        calls.append(1)
        return None if len(calls) == 1 else (503, {"error": "unavailable"})

    hub.hooks[("GET", "/v1/me")] = me
    run, link = start_pair(tool, hub)
    assert post_form(int(link["c"]), browser_confirms(hub, user, link))[0] == 303
    result = run.join()
    assert (result["ok"], result["display_name"]) == (True, None)


def _stored(
    hub: HubFake, account: User, kind: str, body: dict[str, Any], author: tuple[str, Any] | None = None
) -> None:
    """The user's own readable record of `kind`, written by `author` (its ID and signing key), else by the user. A use
    `body` names becomes that of the own sessions, which this record serves."""
    if "use" in body:
        body = {**body, "use": {"pool": False, "orgs": [account.id]}}
    writer, key = author or (account.id, account.identity.sig)
    header = new_header(
        id=uuid7(),
        owner=account.id,
        kind=kind,
        version=1,
        epoch=1,
        author=writer,
        ts="2026-01-01T00:00:00.000Z",
    )
    record = seal_credential(account.cred_keys[1], header, body_json(body), key)
    hub.credentials[(account.id, kind)] = {"record": record, "version": 1}


@each_kind()
def test_status_shows_the_same_fields_of_every_subscription(
    tool: Tool, hub: HubFake, account: User, subscription_kind: str
) -> None:
    body = body_of(subscription_kind)
    _stored(hub, account, subscription_kind, body)
    [row] = tool.run("status")[1]["credentials"]
    assert {name: row[name] for name in ("kind", "token_kind", "expires_at", "email")} == {
        "kind": subscription_kind,
        "token_kind": "oauth_login",
        "expires_at": body["expires_at"],
        "email": body.get("email"),
    }
    assert body["token"] not in json.dumps(row)
    [listed] = tool.run("credentials", "list")[1]["credentials"]
    assert {listed["origin"], listed["expires_at"]} == {row["token_kind"], row["expires_at"]}
    assert listed["email"] == row["email"]


@each_kind()
def test_diagnose_judges_the_login_of_every_provider(
    tool: Tool, hub: HubFake, account: User, subscription_kind: str
) -> None:
    """The login of one provider is enough, whichever it is; one that does not work is named by its provider, and no
    other provider's then."""
    family = BY_KIND[subscription_kind].family
    hub.devices[account.id] = [{"device_id": "d", "online": True}]
    tool.run("settings", "set", "--model-access", "subscription")

    def reasons() -> list[str]:
        return [item["reason"] for item in tool.run("diagnose")[1]["findings"]]

    assert reasons() == MISSING
    _stored(hub, account, subscription_kind, body_of(subscription_kind))
    assert reasons() == []
    # a token no device renews, after its expiry
    fixtures = ROOT / "contracts/fixtures/credentials" / subscription_kind / "valid"
    name = "login-token" if (fixtures / "login-token.json").is_file() else "with-expiry"
    pasted = {**body_of(subscription_kind, name), "expires_at": "2000-01-01T00:00:00.000Z"}
    _stored(hub, account, subscription_kind, pasted)
    assert reasons() == [f"{family}_expired"]
    record = cast(dict[str, Any], UNREADABLE["record"])
    header = {**record["header"], "kind": subscription_kind}
    hub.credentials[(account.id, subscription_kind)] = {"record": {**record, "header": header}, "version": 1}
    assert reasons() == [f"{family}_unreadable"]
    # a login that is only measured, beside the unreadable one: the state closest to a usable login is named
    _own(hub, account, {**body_of(subscription_kind), "use": None}, subscription_kind)
    assert reasons() == [f"{family}_unused"]
    assert "agent-platform subscriptions use --id <id> --org <org_id>" in tool.run("diagnose")[1]["findings"][0]["next"]


@each_kind()
def test_a_login_a_device_stored_is_read_by_status_and_diagnose(
    tool: Tool, hub: HubFake, account: User, subscription_kind: str
) -> None:
    """A login on a platform device is stored by that device: an entitled one is an author of the record, as for
    `credentials list` (ADR-082 section 9.5); a device nobody entitled is none."""
    _org, _wg, device = assign_device(tool, hub, account)
    hub.devices[account.id] = [{"device_id": device, "online": True}]
    tool.run("settings", "set", "--model-access", "subscription")
    body, stranger = body_of(subscription_kind), hub.certify_device()[0]

    def shown(author: str) -> tuple[Any, Any, list[str]]:
        _stored(hub, account, subscription_kind, body, author=(author, hub.platform_devices[author].sig))
        [row] = tool.run("status")[1]["credentials"]
        reasons = [item["reason"] for item in tool.run("diagnose")[1]["findings"]]
        return row["token_kind"], row["expires_at"], reasons

    assert shown(device) == ("oauth_login", body["expires_at"], [])
    assert shown(stranger) == (None, None, [f"{BY_KIND[subscription_kind].family}_unreadable"])


def _rows(tool: Tool) -> tuple[dict[str, Any], dict[str, Any]]:
    """The one credential as `status` and as `credentials list` show it."""
    [row] = tool.run("status")[1]["credentials"]
    [listed] = tool.run("credentials", "list")[1]["credentials"]
    return row, listed


def _login_reasons(tool: Tool, hub: HubFake, account: User) -> list[str]:
    hub.devices[account.id] = [{"device_id": "d", "online": True}]
    tool.run("settings", "set", "--model-access", "subscription")
    return [item["reason"] for item in tool.run("diagnose")[1]["findings"]]


def _bodies(kind: str) -> dict[str, dict[str, Any]]:
    """Every body the contract of `kind` names as valid, by its fixture: the older shapes too."""
    folder = ROOT / "contracts/fixtures/credentials" / kind / "valid"
    return {path.stem: body_of(kind, path.stem) for path in sorted(folder.glob("*.json"))}


def _contract_fields(kind: str) -> set[str]:
    """Every field the contract of `kind` names, in any of its forms."""
    schema = json.loads((ROOT / "contracts/credentials" / f"{kind}.json").read_text(encoding="utf-8"))
    return {name for form in schema.get("anyOf", [schema]) for name in form["properties"]}


def _token_naming(email: str) -> str:
    """A JWT, never signed, whose payload names the address."""
    parts = [b'{"alg":"none"}', json.dumps({"email": email}).encode(), b"sig"]
    return ".".join(b64u_encode(part) for part in parts)


@each_kind()
def test_a_body_of_another_kind_is_unreadable_everywhere(
    tool: Tool, hub: HubFake, account: User, subscription_kind: str
) -> None:
    """Each body is checked against the contract of the kind its record is signed as, never of another one."""
    family = BY_KIND[subscription_kind].family
    [other] = [entry.kind for entry in SUBSCRIPTIONS if entry.kind != subscription_kind]
    own = body_of(subscription_kind)
    others = {name: value for body in _bodies(other).values() for name, value in body.items()}
    foreign = _contract_fields(other) - _contract_fields(subscription_kind)
    assert foreign
    assert foreign <= set(others)
    assert _contract_fields(other) | _contract_fields(subscription_kind) == subscriptions.NAMED_FIELDS
    mixed = [{**own, name: others[name]} for name in sorted(foreign)]
    grown = [{**body, "added_later": 1} for body in (*_bodies(other).values(), *mixed)]
    for body in (*_bodies(other).values(), *mixed, *grown, {**own, "token": 5}):
        _stored(hub, account, subscription_kind, body)
        row, listed = _rows(tool)
        assert (row["token_kind"], row["expires_at"], row["email"]) == (None, None, None), sorted(body)
        assert (listed["status"], listed["code"]) == ("unverifiable", "params_invalid"), sorted(body)
        assert _login_reasons(tool, hub, account) == [f"{family}_unreadable"], sorted(body)


@each_kind()
def test_every_shape_of_the_contract_stays_readable(
    tool: Tool, hub: HubFake, account: User, subscription_kind: str
) -> None:
    """Also with a field a later version added, which no contract names yet."""
    family = BY_KIND[subscription_kind].family
    shapes = _bodies(subscription_kind)
    grown = {f"{name} grown": {**body, "added_later": {"any": ["value"]}} for name, body in shapes.items()}
    for name, body in (shapes | grown).items():
        # a token no device renews counts until its expiry: the fixtures' days pass
        content = {**body, "expires_at": "2999-01-01T00:00:00.000Z"} if "expires_at" in body else body
        _stored(hub, account, subscription_kind, content)
        row, listed = _rows(tool)
        ended = "pasted_token" if "relogin" not in body else None
        assert listed["status"] == "verified", name
        assert row["token_kind"] == listed["origin"] == body.get("kind", ended), name
        assert row["expires_at"] == listed["expires_at"] == content.get("expires_at"), name
        assert _login_reasons(tool, hub, account) == ([] if "token" in body else [f"{family}_expired"]), name


def _held(hub: HubFake, account: User, body: dict[str, Any], kind: str) -> str:
    """A further own record with exactly this `body`, a field that is None too."""
    return add(hub, account.id, sealed(hub, account, body, kind=kind))


@each_kind()
def test_the_list_reads_a_login_by_the_same_rule(
    tool: Tool, hub: HubFake, account: User, subscription_kind: str
) -> None:
    """`subscriptions list` passes over a field a later version added and refuses one of another kind's contract and a
    value the own contract does not allow; the added field is in no answer."""
    [other] = [entry.kind for entry in SUBSCRIPTIONS if entry.kind != subscription_kind]
    others = {name: value for body in _bodies(other).values() for name, value in body.items()}
    own = body_of(subscription_kind)
    foreign = sorted(_contract_fields(other) - _contract_fields(subscription_kind))
    grown = [{**body, "added_later": "a-later-value"} for body in _bodies(subscription_kind).values()]
    refused = [{**own, name: others[name]} for name in foreign] + [{**own, "token": 5}, {**own, "expires_at": "soon"}]
    read = {_held(hub, account, body, subscription_kind) for body in (*_bodies(subscription_kind).values(), *grown)}
    closed = {_held(hub, account, body, subscription_kind) for body in (*refused, {**refused[0], "added_later": 1})}
    code, listing = tool.run("subscriptions", "list")
    assert code == 0, listing
    rows = {row["id"]: row for row in listing["subscriptions"]}
    assert {held for held, row in rows.items() if row["status"] != "unverifiable"} == read
    assert {held for held, row in rows.items() if row.get("code") == "params_invalid"} == closed
    assert "a-later-value" not in json.dumps(listing)


@each_kind()
def test_an_added_field_costs_the_list_no_stored_address_and_admits_no_address_writer(
    tool: Tool, hub: HubFake, account: User, subscription_kind: str
) -> None:
    exact = _held(hub, account, _nameless(subscription_kind), subscription_kind)
    grown = _held(hub, account, {**_nameless(subscription_kind), "added_later": 1}, subscription_kind)
    state_of(hub).own_addresses = [_kept_address(account, subscription_kind, held) for held in (exact, grown)]
    rows = {row["id"]: row["email"] for row in tool.run("subscriptions", "list")[1]["subscriptions"]}
    assert rows == dict.fromkeys((exact, grown), "hub@example.com")
    opened = Account.open(Home.from_env(tool.env))
    versions: dict[str, tuple[int, str]] = {}
    try:
        subscriptions.overview(opened, named=False, versions=versions)
    finally:
        opened.close()
    assert set(versions) == {exact}


@each_kind()
def test_a_field_added_inside_the_use_or_the_mailbox_is_passed_over(
    tool: Tool, hub: HubFake, account: User, subscription_kind: str
) -> None:
    """The login stays readable and is shown with whom it serves, never with the added field; a value the contract does
    not allow there is refused all the same, and the address writers do not take the grown one."""
    added = {"added_later": "a-later-value"}
    body = {**body_of(subscription_kind), **body_of(subscription_kind, "own-mailbox"), "use": SERVING}
    grown = {**body, "use": {**SERVING, **added}, "mailbox": {**body["mailbox"], **added}}
    held = _held(hub, account, grown, subscription_kind)
    [row] = tool.run("status")[1]["credentials"]
    assert (row["token_kind"], row["use"]) == (body.get("kind", "pasted_token"), SERVING)
    assert _login_reasons(tool, hub, account) == []
    closed = {
        _held(hub, account, {**body, **changed}, subscription_kind)
        for changed in ({"use": {"pool": False, **added}}, {"mailbox": {**body["mailbox"], **added, "imap_port": 0}})
    }
    listing = tool.run("subscriptions", "list")[1]
    rows = {entry["id"]: entry for entry in listing["subscriptions"]}
    assert (rows[held]["use"], rows[held]["mailbox"]) == (SERVING, body["mailbox"]["email"])
    assert {entry for entry, found in rows.items() if found.get("code") == "params_invalid"} == closed
    assert "a-later-value" not in json.dumps([row, listing])
    opened = Account.open(Home.from_env(tool.env))
    versions: dict[str, tuple[int, str]] = {}
    try:
        subscriptions.overview(opened, named=False, versions=versions)
    finally:
        opened.close()
    assert versions == {}


@each_kind()
def test_a_login_with_any_stored_mailbox_is_read(
    tool: Tool, hub: HubFake, account: User, subscription_kind: str
) -> None:
    """Every mailbox `mailbox.json` allows, also one with the provider's own sign-in and no password, keeps its login
    readable in every command that shows it; one that contract does not allow does not."""
    own, boxes = body_of(subscription_kind), own_mailboxes()
    held = {_held(hub, account, {**own, "mailbox": box}, subscription_kind): box["email"] for box in boxes.values()}
    basic = boxes["basic"]
    unsigned = {name: value for name, value in basic.items() if name != "imap_password"}
    doubled = {**basic, "oauth": boxes["provider-sign-in"]["oauth"]}
    refused = (unsigned, doubled, {**basic, "smtp_port": 0}, {**basic, "name": "No Such Name"}, None)
    closed = {_held(hub, account, {**own, "mailbox": box}, subscription_kind) for box in refused}
    listing = tool.run("subscriptions", "list")[1]
    rows = {row["id"]: row for row in listing["subscriptions"]}
    assert {entry for entry, row in rows.items() if row.get("code") == "params_invalid"} == closed
    assert {entry: rows[entry]["mailbox"] for entry in held} == held
    for entry in (*held, *closed):
        del state_of(hub).records[entry]
    for name, box in boxes.items():
        _stored(hub, account, subscription_kind, {**own, "mailbox": box})
        row, listed = _rows(tool)
        assert (row["token_kind"], listed["status"], listed["origin"]) == (own["kind"], "verified", own["kind"]), name
        assert _login_reasons(tool, hub, account) == [], name
        assert not any(text in json.dumps([listing, row, listed]) for text in ("a-later-value", "-placeholder")), name


@each_kind()
@pytest.mark.parametrize(
    ("expiry", "refresh", "usable"),
    [
        ("2000-01-01T00:00:00.000Z", True, True),
        ("2000-01-01T00:00:00.000Z", False, False),
        ("2999-01-01T00:00:00.000Z", False, True),
        (None, True, True),
        (None, False, True),
    ],
)
def test_diagnose_asks_whether_a_login_can_be_renewed(
    tool: Tool, hub: HubFake, account: User, subscription_kind: str, *, expiry: str | None, refresh: bool, usable: bool
) -> None:
    """A device renews a login only with its refresh token: without one it ends with its access token."""
    dropped = {"expires_at", *(() if refresh else ("refresh_token",))}
    body = {name: value for name, value in body_of(subscription_kind).items() if name not in dropped}
    _stored(hub, account, subscription_kind, body if expiry is None else {**body, "expires_at": expiry})
    expected = [] if usable else [f"{BY_KIND[subscription_kind].family}_expired"]
    assert _login_reasons(tool, hub, account) == expected


@each_kind()
def test_the_address_a_token_names_is_shown(tool: Tool, hub: HubFake, account: User, subscription_kind: str) -> None:
    """A pasted token may name its account without the record doing so, where the provider's token names one."""
    name = "basic" if "email" not in body_of(subscription_kind, "basic") else "variant-1"
    token = _token_naming("named@example.com")
    _stored(hub, account, subscription_kind, {**body_of(subscription_kind, name), "token": token})
    shown = "named@example.com" if source_of(subscription_kind).token else None
    row, listed = _rows(tool)
    assert (row["email"], listed["email"]) == (shown, shown)
    assert token not in json.dumps([row, listed])


@each_kind()
def test_a_stored_address_that_stands_in_for_an_unreadable_token_says_so(
    tool: Tool, hub: HubFake, account: User, subscription_kind: str
) -> None:
    body = {**body_of(subscription_kind), "token": "opaque-token", "email": "kept@example.com"}
    _stored(hub, account, subscription_kind, body)
    fallback = "token_unreadable" if source_of(subscription_kind).token else None
    for row in _rows(tool):
        assert (row["email"], row.get("address_fallback")) == ("kept@example.com", fallback)


def _nameless(kind: str) -> dict[str, Any]:
    """A valid body of `kind` that names no address."""
    return body_of(kind, "basic" if "email" not in body_of(kind, "basic") else "variant-1")


def _kept_address(account: User, kind: str, held: str, *, version: int = 1, key: bytes | None = None) -> dict[str, Any]:
    """The hub's entry of the address it stores for the owner of a record."""
    text = seal_owner_address(
        key or account.cred_keys[1], owner_id=account.id, epoch=1, record_id=held, email="hub@example.com"
    )
    address = {"address": {"epoch": 1, "sealed": text}, "owner_due": False}
    return {"id": held, "kind": kind, "version": version, "sealed": [], "due": [], **address}


@each_kind()
@pytest.mark.parametrize("case", ["stored", "of another version", "not opened"])
def test_the_address_the_hub_keeps_names_a_login_that_names_none(
    tool: Tool, hub: HubFake, account: User, subscription_kind: str, case: str
) -> None:
    """The address the hub stores is opened and counts only for the version that was opened."""
    _stored(hub, account, subscription_kind, _nameless(subscription_kind))
    held = hub.credentials[(account.id, subscription_kind)]["record"]["header"]["id"]
    version, key = 1 + (case == "of another version"), b"x" * 32 if case == "not opened" else None
    state_of(hub).own_addresses = [_kept_address(account, subscription_kind, held, version=version, key=key)]
    shown = "hub@example.com" if case == "stored" else None
    row, listed = _rows(tool)
    assert (row["email"], listed["email"], listed["status"]) == (shown, shown, "verified")


@pytest.mark.parametrize("refused", [False, True])
def test_the_stored_addresses_are_read_once_for_a_whole_command(
    tool: Tool, hub: HubFake, account: User, *, refused: bool
) -> None:
    """However many logins of whichever kind name no address. A hub that refuses the list costs `credentials list` the
    addresses alone, and is not asked again either."""
    held = []
    for entry in SUBSCRIPTIONS:
        _stored(hub, account, entry.kind, _nameless(entry.kind))
        held.append((entry.kind, hub.credentials[(account.id, entry.kind)]["record"]["header"]["id"]))
        for _ in range(2):
            record = sealed(hub, account, _nameless(entry.kind), kind=entry.kind)
            held.append((entry.kind, add(hub, account.id, record)))
    state_of(hub).own_addresses = [_kept_address(account, kind, record_id) for kind, record_id in held]

    def reads(*command: str) -> tuple[int, list[Any]]:
        before = len(hub.requests)
        rows = tool.run(*command)[1]["credentials"]
        asked = [item for item in hub.requests[before:] if (item.method, item.path) == ("GET", "/v1/me/subscriptions")]
        return len(asked), [row["email"] for row in rows]

    if refused:
        hub.hooks[("GET", "/v1/me/subscriptions")] = lambda body, request: (403, {"error": "forbidden"})
    else:
        assert reads("status") == (1, ["hub@example.com"] * len(held))
    shown = None if refused else "hub@example.com"
    assert reads("credentials", "list") == (1, [shown] * len(SUBSCRIPTIONS))


@each_kind()
@pytest.mark.parametrize("access", ["api_key", "auto"])
def test_diagnose_takes_the_api_key_of_every_provider(
    tool: Tool, hub: HubFake, account: User, subscription_kind: str, access: str
) -> None:
    hub.devices[account.id] = [{"device_id": "d", "online": True}]
    tool.run("settings", "set", "--model-access", access)
    assert tool.run("diagnose")[1]["healthy"] is False
    hub.credentials[(account.id, BY_KIND[subscription_kind].api_key_kind)] = UNREADABLE
    assert tool.run("diagnose")[1]["healthy"] is True
