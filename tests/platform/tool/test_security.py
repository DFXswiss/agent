"""`passkey list|remove|add`, `recovery new`, `agents list|revoke`, `platform invite|list|revoke` and `security`
against the hub double."""

from __future__ import annotations

import base64
import hashlib
import json
import stat
import uuid
from functools import partial
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from cryptography.hazmat.primitives import serialization

from agent_platform import security
from agent_platform.errors import PlatformError
from agent_platform.state import SELF_REVOKED_REASON
from agent_runner.crypto.bundle import RECOVERY_SLOT, open_bundle, seal_bundle
from agent_runner.crypto.encoding import P, b64u_decode
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.kdf import hkdf, kek_from_recovery_code
from agent_runner.crypto.keys import ed25519_seed
from agent_runner.crypto.recovery import generate_recovery_code, parse_recovery_code, recovery_id

from .conftest import Tool, wait_for
from .fakes.account_views import grant_inviter, platform_entry, views
from .hubfake import AgentRow, HubFake, User, now_ms_text

FLEET = Path(__file__).parents[3] / "contracts/fixtures/api/platform-fleet.response/valid/figures.json"


def passkey(credential: str) -> dict[str, Any]:
    return {"credential_id": credential, "created_at": now_ms_text(), "last_used_at": None, "prf_seen": True}


def test_passkeys(tool: Tool, hub: HubFake, account: User) -> None:
    views(hub).passkeys[account.id] = [passkey("AAAA"), passkey("BBBB")]
    code, listed = tool.run("passkey", "list")
    assert code == 0, listed
    assert ([row["credential_id"] for row in listed["passkeys"]], listed["recovery_code"]) == (["AAAA", "BBBB"], False)
    assert tool.run("passkey", "remove", "--id", "BBBB")[1]["removed"] == "BBBB"
    assert tool.run("passkey", "remove", "--id", "AAAA")[1]["hub_error"] == "last_passkey"
    assert tool.run("passkey", "remove", "--id", "CCCC")[1]["hub_error"] == "not_found"
    for bad in ("a/b", ""):
        assert tool.run("passkey", "remove", "--id", bad)[1]["error"] == "invalid_argument"
    original = hub.r_me
    hub.override("r_me", lambda request, body: (200, {**original(request, body)[1], "passkeys": None}))
    assert tool.run("passkey", "list")[1]["reason"] == "response_invalid"
    hub.override("r_me", original)
    seen = len(tool.opened())
    code, added = tool.run("passkey", "add")
    assert (code, added["opened"]) == (0, f"{hub.origin}/settings#settings-passkeys")
    assert wait_for(lambda: tool.opened()[seen:]) == [added["opened"]]


def test_recovery_code(tool: Tool, hub: HubFake, account: User) -> None:
    # the unset slot of a registration without code: no recovery code
    nonce = hkdf(ed25519_seed(account.identity.sig), P + b"recovery-unset\x00" + account.id.encode())[:12]
    unset = seal_bundle(
        kek_from_recovery_code(generate_recovery_code()), account.id, RECOVERY_SLOT, account.identity, nonce
    )
    views(hub).bundles[account.id] = {"bundle_ct": unset, "recovery_id": "x"}
    assert tool.run("passkey", "list")[1]["recovery_code"] is False
    code, made = tool.run("recovery", "new")
    assert code == 0, made
    assert made["secret_fields"] == ["recovery_code"]
    raw = parse_recovery_code(made["recovery_code"])
    stored = views(hub).bundles[account.id]
    assert stored["recovery_id"] == recovery_id(raw)
    opened = open_bundle(kek_from_recovery_code(raw), account.id, RECOVERY_SLOT, stored["bundle_ct"])
    assert opened.public() == account.identity.public()
    assert all(made["recovery_code"].encode() not in body for body in hub.bodies)
    assert tool.run("passkey", "list")[1]["recovery_code"] is True
    # a lost answer: the repeat is refused, but the stored slot is ours
    put = ("PUT", "/v1/me/bundles/recovery")

    def stored_then_refused(body: Any, request: Any) -> tuple[int, Any]:
        views(hub).bundles[account.id] = {"bundle_ct": body["bundle_ct"], "recovery_id": body["new_recovery_id"]}
        return 403, {"error": "forbidden"}

    hub.hooks[put] = stored_then_refused
    assert tool.run("recovery", "new")[1]["ok"] is True
    hub.hooks[put] = lambda body, request: (403, {"error": "forbidden"})
    assert tool.run("recovery", "new")[1]["hub_error"] == "forbidden"
    hub.hooks[put] = lambda body, request: (409, {"error": "id_conflict"})
    assert tool.run("recovery", "new")[1]["hub_error"] == "id_conflict"
    hub.hooks[("GET", "/v1/me/bundles/recovery")] = lambda body, request: (200, {"bundle_ct": "!"})
    assert tool.run("passkey", "list")[1]["reason"] == "response_invalid"
    hub.hooks[("GET", "/v1/me/bundles/recovery")] = lambda body, request: (500, {"error": "unavailable"})
    assert tool.run("passkey", "list")[1]["hub_error"] == "unavailable"


def test_an_agent_never_replaces_the_persons_own_code(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-5003 section 8: the slot of an account with a passkey is the person's; a new code for it is ordered, and no
    browser is opened for it. The agent's own code is `test_standby.py`."""
    refusal = {"error": "forbidden", "detail": {"reason": "human_only"}}
    hub.hooks[("PUT", "/v1/me/bundles/recovery")] = lambda body, request: (403, refusal)
    seen = len(tool.opened())
    code, ordered = tool.run("recovery", "new")
    page = f"{hub.origin}/settings#settings-passkeys"
    assert (code, ordered["ordered"], ordered["created"], ordered["page"]) == (0, True, False, page)
    assert "recovery_code" not in ordered
    assert views(hub).ordered == 1
    assert tool.opened()[seen:] == []


def test_an_agent_adds_a_passkey_of_its_own(tool: Tool, hub: HubFake, account: User) -> None:
    """The fake checks the registration as the hub does. The key stays in the state directory, readable by this account
    alone, in the form a browser's virtual authenticator loads, and goes with the agent's other keys."""
    code, made = tool.run("passkey", "add-own")
    assert code == 0, made
    path = Path(made["file"])
    kept = json.loads(path.read_text(encoding="utf-8"))
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert base64.b64decode(kept["credentialId"]) == b64u_decode(made["added"])
    assert base64.b64decode(kept["userHandle"]) == uuid.UUID(account.id).bytes
    private = serialization.load_der_private_key(base64.b64decode(kept["privateKey"]), None)
    public = private.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    assert views(hub).own_passkeys == {made["added"]: public}
    assert made["signs_in"] == "agent"
    assert kept["privateKey"] not in json.dumps(made)
    # a refused registration leaves no key behind
    hub.hooks[("POST", "/v1/passkeys/register/finish")] = lambda body, request: (400, {"error": "credential_invalid"})
    assert tool.run("passkey", "add-own")[1]["hub_error"] == "credential_invalid"
    assert list(path.parent.glob("passkey-*.json")) == [path]
    # an answer about another user or another site is no registration of this agent
    for odd in ({"user_id": uuid7()}, {"options": {"rp": {"id": "other.test"}}}, {"options": None}):
        base = {"ceremony_id": uuid7(), "user_id": account.id, "options": {"rp": {"id": "127.0.0.1"}, "challenge": "x"}}
        answer: dict[str, Any] = {**base, **odd}
        hub.hooks[("POST", "/v1/passkeys/register/begin")] = partial(lambda found, body, request: (200, found), answer)
        assert tool.run("passkey", "add-own")[1]["reason"] == "response_invalid"
    agent = tool.run("agents", "list")[1]["agents"][0]["agent_id"]
    assert tool.run("agents", "revoke", "--id", agent)[0] == 0
    assert not path.exists()


def test_agents(tool: Tool, hub: HubFake, account: User) -> None:
    other = uuid7()
    hub.agents[other] = AgentRow(other, b"k" * 32, b"s" * 32, state="active", user=account.id, label_ct="AAAA")
    hosted, session = uuid7(), uuid7()
    hub.agents[hosted] = AgentRow(
        hosted, b"k" * 32, b"s" * 32, state="active", user=account.id, label_ct="AAAA", session_id=session
    )
    code, listed = tool.run("agents", "list")
    assert code == 0, listed
    # every orchestrator of the person at once (ADR-432): name, kind, place, last use and state
    rows = {row["agent_id"]: row for row in listed["agents"]}
    me = next(row for row in rows.values() if row["this"])
    assert me["label"] == {"name": "Claude Code", "host": "mac"}
    assert (me["name"], me["kind"], me["place"], me["state"]) == ("Claude Code", "local", "mac", "active")
    assert "last_used_at" in me
    assert "replaces" not in me
    assert (rows[other]["label"], rows[other]["this"], rows[other]["kind"], rows[other]["place"]) == (
        None,
        False,
        "local",
        None,
    )
    assert (rows[hosted]["kind"], rows[hosted]["place"], rows[hosted]["name"]) == ("platform", session, None)
    del hub.agents[hosted]
    hub.hooks[("GET", "/v1/me/agents")] = lambda body, request: (200, {"agents": [{"agent_id": 1}, "x"]})
    assert tool.run("agents", "list")[1]["agents"] == []
    del hub.hooks[("GET", "/v1/me/agents")]
    revoked = tool.run("agents", "revoke", "--id", other)[1]
    assert (revoked["revoked"], revoked["this_agent_revoked"], hub.agents[other].state) == (1, False, "revoked")
    assert tool.run("agents", "revoke", "--id", uuid7())[1]["hub_error"] == "not_found"
    for argv in ((), ("--id", other, "--all"), ("--id", "x")):
        assert tool.run("agents", "revoke", *argv)[1]["error"] == "invalid_argument", argv
    hub.hooks[("DELETE", "/v1/me/agents")] = lambda body, request: (200, {})
    assert tool.run("agents", "revoke", "--all")[1]["revoked"] is None
    assert tool.run("status")[1]["error"] == "not_paired"


def test_revoking_all_agents_and_itself(tool: Tool, hub: HubFake, account: User) -> None:
    itself = next(row.id for row in hub.agents.values() if row.user == account.id)
    done = tool.run("agents", "revoke", "--id", itself)[1]
    assert done["this_agent_revoked"] is True
    assert not (tool.home / "state.json").exists()
    # the deletion is journaled first, like a state revoked at the hub (ADR-082 section 9.14)
    lines = [json.loads(line) for line in (tool.home / "replacements.jsonl").read_text().splitlines()]
    assert [(line["replaced"], line["agent_id"], line["reason"]) for line in lines] == [
        (itself, None, SELF_REVOKED_REASON)
    ]


@pytest.mark.parametrize("argv", [("--all",), ("--id", "itself")])
def test_an_unsound_journal_stops_revoking_itself_before_the_hub(
    tool: Tool, hub: HubFake, account: User, argv: tuple[str, ...]
) -> None:
    itself = next(row.id for row in hub.agents.values() if row.user == account.id)
    journal = tool.home / "replacements.jsonl"
    journal.write_text("")
    journal.chmod(0o644)
    argv = tuple(itself if arg == "itself" else arg for arg in argv)
    assert tool.run("agents", "revoke", *argv)[1]["error"] == "state_damaged"
    assert {row.state for row in hub.agents.values()} == {"active"}
    assert (tool.home / "state.json").exists()


def test_revoke_all(tool: Tool, hub: HubFake, account: User) -> None:
    done = tool.run("agents", "revoke", "--all")[1]
    assert (done["revoked"], done["this_agent_revoked"]) == (1, True)
    assert {row.state for row in hub.agents.values()} == {"revoked"}


def test_the_open_switch_lets_every_user_invite(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-079: with `open_platform_invites` on, a user without the role invites; `platform settings` shows why."""
    shown = tool.run("platform", "settings")[1]
    assert shown["policies"] == {"open_platform_access": False, "open_platform_invites": False}
    assert (shown["roles"], shown["may_invite"], shown["operator_subscriptions"]) == ([], False, [])
    org = uuid7()
    platform_entry(hub, type="platform_policy", name="open_platform_invites", on=True)
    platform_entry(hub, type="org_operator_subscriptions", org=org, granted=True)
    platform_entry(hub, type="org_operator_subscriptions", org=uuid7(), granted=False)
    grant_inviter(hub, account.id, "operator")
    shown = tool.run("platform", "settings")[1]
    assert shown["policies"] == {"open_platform_access": False, "open_platform_invites": True}
    assert (shown["roles"], shown["may_invite"], shown["operator_subscriptions"]) == (["operator"], True, [org])
    code, invited = tool.run("platform", "invite")
    assert code == 0, invited


def test_platform_invitations(tool: Tool, hub: HubFake, account: User) -> None:
    for argv in (("invite",), ("list",), ("revoke", "--id", "AAAA")):
        assert tool.run("platform", *argv)[1]["error"] == "not_inviter", argv
    grant_inviter(hub, account.id)
    code, invited = tool.run("platform", "invite", "--expires-hours", "720")
    assert code == 0, invited
    # the tool sends the hours and prints the expiry the hub set by its own clock
    stored = views(hub).platform_invites[invited["invite_id"]]
    assert (stored["body"]["hours"], "expires_at" in stored["body"]) == (720, False)
    assert invited["expires_at"] == stored["row"]["expires_at"]
    assert invited["invite_link"].startswith(f"{hub.origin}/invite#")
    assert invited["secret_fields"] == ["invite_link"]
    secret = invited["invite_link"].split("#", 1)[1]
    assert all(secret.encode() not in body for body in hub.bodies)
    listed = tool.run("platform", "list")[1]["invites"]
    assert [(row["invite_id"], row["state"]) for row in listed] == [(invited["invite_id"], "open")]
    assert tool.run("platform", "revoke", f"--id={invited['invite_id']}")[1]["revoked"] == invited["invite_id"]
    assert tool.run("platform", "list")[1]["invites"][0]["state"] == "revoked"
    assert tool.run("platform", "revoke", "--id", "AAAAAAAAAAAAAAAAAAAAAA")[1]["hub_error"] == "not_found"
    used = tool.run("platform", "invite")[1]["invite_id"]
    views(hub).platform_invites[used]["row"]["state"] = "used"
    # `--id=<id>`: a random base64url ID starts with "-" one time in 64, which argparse reads as an option
    assert tool.run("platform", "revoke", f"--id={used}")[1]["hub_error"] == "invite_consumed"
    for argv in (("invite", "--expires-hours", "0"), ("invite", "--expires-hours", "721"), ("revoke", "--id", "a b")):
        assert tool.run("platform", *argv)[1]["error"] == "invalid_argument", argv
    # an answer without the expiry is not taken
    hub.hooks[("POST", "/v1/platform/invites")] = lambda body, request: (200, {})
    assert tool.run("platform", "invite")[1]["reason"] == "response_invalid"


def test_platform_fleet(tool: Tool, hub: HubFake, account: User) -> None:
    """`platform fleet` reads every device and VM as the hub sends them to a platform admin; the hub refuses others."""
    hub.hooks[("GET", "/v1/platform/fleet")] = lambda body, request: (403, {"error": "forbidden"})
    assert tool.run("platform", "fleet")[1]["hub_error"] == "forbidden"
    # the central work starts that wait for the device, as the hub counted them (WORK-DISK.md): printed as they came
    waits = {"waiting": 2, "oldest_since": "2026-12-18T03:40:00.000Z", "oldest_seconds": 240, "reasons": {"disk": 2}}
    device = {"device_id": uuid7(), "kind": "platform", "work_starts": waits}
    summary = {"devices": 1, "online": 1, "vms": 1, "memory_alarms": 0}
    lists = {"devices": [device, "x"], "vms": [{"vm_id": "vm-0a1b2c3d"}], "orgs": []}
    answer = {**lists, "summary": summary, "vms_truncated": True}
    hub.hooks[("GET", "/v1/platform/fleet")] = lambda body, request: (200, answer)
    code, shown = tool.run("platform", "fleet")
    assert code == 0, shown
    shown.pop("ok", None)  # the tool's own success flag
    assert shown == {
        "devices": [device],
        "vms": [{"vm_id": "vm-0a1b2c3d"}],
        "orgs": [],
        "summary": summary,
        "vms_truncated": True,
    }
    cut = {**answer, "devices_truncated": True, "orgs_truncated": True}
    hub.hooks[("GET", "/v1/platform/fleet")] = lambda body, request: (200, cut)
    shown = tool.run("platform", "fleet")[1]
    assert (shown["devices_truncated"], shown["orgs_truncated"]) == (True, True)
    hub.hooks[("GET", "/v1/platform/fleet")] = lambda body, request: (200, {"devices": {}})
    assert tool.run("platform", "fleet")[1]["error"] in ("response_invalid", "hub_refused")
    # an answer without the hub's summary is refused
    hub.hooks[("GET", "/v1/platform/fleet")] = lambda body, request: (200, lists)
    assert tool.run("platform", "fleet")[1]["reason"] == "response_invalid"


FLEET_DEVICE = "01930014-0000-7000-8000-000000000301"


def test_platform_fleet_series(tool: Tool, hub: HubFake, account: User) -> None:
    """`platform fleet-series` reads the platform's series of a range, or with `--device` one device's, and prints the
    hub's answer as it came; the hub refuses others than platform admins, and an answer without `points` is invalid."""
    asked: list[tuple[str, dict[str, str]]] = []

    def answer(points: Any) -> Any:
        def hook(body: Any, request: Any) -> tuple[int, Any]:
            asked.append((request.path, dict(request.query)))
            return 200, {"range": "24h", "step": 300, "points": points}

        return hook

    step = {"ts": "2026-12-27T10:00:00.000Z", "computed": True, "load_pct": 40}
    hub.hooks[("GET", "/v1/platform/fleet/series")] = answer([step])
    code, shown = tool.run("platform", "fleet-series", "--range", "24h")
    assert (code, shown["points"]) == (0, [step]), shown
    assert asked[-1] == ("/v1/platform/fleet/series", {"range": "24h"})
    # the device path: its ID in the path, written as the hub's UUID
    route = f"/v1/platform/fleet/{FLEET_DEVICE}/series"
    hub.hooks[("GET", route)] = answer([])
    code, shown = tool.run("platform", "fleet-series", "--range", "7d", "--device", FLEET_DEVICE.upper())
    assert (code, shown["points"]) == (0, []), shown
    assert asked[-1] == (route, {"range": "7d"})
    # an answer without `points` (or with something else in its place) is invalid, never printed as a series
    for broken in (None, {"ts": "x"}):
        hub.hooks[("GET", route)] = answer(broken)
        assert tool.run("platform", "fleet-series", "--range", "7d", "--device", FLEET_DEVICE)[1]["reason"] == (
            "response_invalid"
        )
    hub.hooks[("GET", route)] = lambda body, request: (200, {"range": "7d"})
    assert tool.run("platform", "fleet-series", "--range", "7d", "--device", FLEET_DEVICE)[1]["reason"] == (
        "response_invalid"
    )
    # the hub answers platform admins only
    hub.hooks[("GET", "/v1/platform/fleet/series")] = lambda body, request: (403, {"error": "forbidden"})
    assert tool.run("platform", "fleet-series", "--range", "24h")[1]["hub_error"] == "forbidden"
    reads = len(asked)
    # a malformed device ID and a range the hub does not know are refused before any read
    for bad in ("not-a-device", "../fleet", ""):
        shown = tool.run("platform", "fleet-series", "--range", "24h", "--device", bad)[1]
        assert shown["error"] == "invalid_argument", bad
    with pytest.raises(PlatformError) as refused:
        security.platform_fleet_series(cast(Any, None), "2d")
    assert refused.value.code == "invalid_argument"
    assert tool.run("platform", "fleet-series", "--range", "2d")[0] != 0
    assert len(asked) == reads


OPERATIONS_ROUTE = ("GET", "/v1/platform/operations")


def test_platform_operations(tool: Tool, hub: HubFake, account: User) -> None:
    """`platform operations` prints the stored items as the hub sends them to a platform admin; the hub refuses others,
    and an answer without the hub's clock, its items or a readable summary is invalid."""
    asked: list[dict[str, str]] = []
    item = {"key": "hub", "kind": "hub", "state": "ok", "colour": "green", "stale_at": "2026-12-31T10:01:00.000Z"}
    whole = {
        "as_of": "2026-12-31T10:00:00.000Z",
        "summary": {"total": 1, "green": 1, "yellow": 0, "red": 0, "grey": 0},
        "items": [item],
        "truncated": False,
    }

    def answer(**changes: Any) -> Any:
        def hook(body: Any, request: Any) -> tuple[int, Any]:
            asked.append(dict(request.query))
            return 200, {**whole, **changes}

        return hook

    hub.hooks[OPERATIONS_ROUTE] = answer()
    code, shown = tool.run("platform", "operations")
    assert code == 0, shown
    shown.pop("ok", None)
    assert shown == {name: whole[name] for name in ("as_of", "summary", "items")}
    assert asked[-1] == {"order": "state"}
    hub.hooks[OPERATIONS_ROUTE] = answer(summary=None, items=[], truncated=True)
    shown = tool.run("platform", "operations", "--order", "kind")[1]
    assert (shown["summary"], shown["items"], shown["truncated"]) == (None, [], True)
    assert asked[-1] == {"order": "kind"}
    for broken in ({"as_of": None}, {"as_of": "now"}, {"summary": 3}, {"items": None}):
        hub.hooks[OPERATIONS_ROUTE] = answer(**broken)
        assert tool.run("platform", "operations")[1]["reason"] == "response_invalid", broken
    hub.hooks[OPERATIONS_ROUTE] = lambda body, request: (403, {"error": "forbidden"})
    assert tool.run("platform", "operations")[1]["hub_error"] == "forbidden"
    reads = len(asked)
    assert tool.run("platform", "operations", "--order", "name")[0] != 0
    assert len(asked) == reads


def test_platform_operations_search(tool: Tool, hub: HubFake, account: User) -> None:
    """`--search` finds the one device the list of 500 leaves out: the hub chooses among all its items, and the text
    goes in the body, never in the address. A text that is a code finds the items of that code too."""
    asked: list[tuple[dict[str, str], Any]] = []
    listed = [{"key": f"device:{number}", "kind": "device", "name": f"device {number}"} for number in range(500)]
    last = {"key": "device:500", "kind": "device", "name": "the last one"}
    answer = {"as_of": "2026-12-31T10:00:00.000Z", "summary": None, "truncated": True}

    def search(body: Any, request: Any) -> tuple[int, Any]:
        asked.append((dict(request.query), body))
        return 200, {**answer, "items": [last], "truncated": False}

    hub.hooks[OPERATIONS_ROUTE] = lambda body, request: (200, {**answer, "items": listed})
    hub.hooks[("POST", "/v1/platform/operations/search")] = search
    shown = tool.run("platform", "operations")[1]
    assert (last in shown["items"], shown["truncated"]) == (False, True)
    code, shown = tool.run("platform", "operations", "--search", "The last", "--order", "kind")
    assert (code, shown["items"], "truncated" in shown) == (0, [last], False), shown
    assert asked.pop() == ({}, {"q": "The last", "order": "kind", "kinds": [], "states": [], "rules": []})
    for text, codes, rules in (("offline", ["offline"], ["offline"]), ("agent-hub-down", [], ["agent-hub-down"])):
        assert tool.run("platform", "operations", "--search", text)[0] == 0
        assert asked.pop()[1] == {"q": text, "order": "state", "kinds": codes, "states": codes, "rules": rules}
    assert tool.run("platform", "operations", "--search", "ok")[0] == 0
    assert asked.pop()[1]["states"] == ["ok", "quiet"]  # also the alert rules, which the hub calls quiet
    for bad in ("", "  ", "a\nb", "x" * 129):
        assert tool.run("platform", "operations", "--search", bad)[1]["error"] == "invalid_argument", bad
    assert asked == []


def test_platform_alerts(tool: Tool, hub: HubFake, account: User) -> None:
    """`platform alerts` prints the rules in the hub's order; a row whose evaluation no longer counts is `unknown`,
    never `ok`, with the state it had; the hub refuses others than platform admins, and a row without its end is
    invalid."""
    route = ("GET", "/v1/platform/alerts")
    hub.hooks[route] = lambda body, request: (403, {"error": "forbidden"})
    assert tool.run("platform", "alerts")[1]["hub_error"] == "forbidden"
    current = {"rule": "agent-hub-data-volume-warning", "state": "ok", "stale_at": "2999-01-01T00:00:00.000Z"}
    ended = {"rule": "agent-runner-hub-disconnected", "state": "ok", "stale_at": "2026-01-01T00:00:00.000Z"}
    hub.hooks[route] = lambda body, request: (200, {"alerts": [ended, current]})
    code, shown = tool.run("platform", "alerts")
    unknown = {**ended, "state": "unknown", "last_state": "ok", "stale": True}
    assert (code, shown["alerts"]) == (0, [unknown, {**current, "stale": False}]), shown
    broken: dict[str, Any] = {}
    hub.hooks[route] = lambda body, request: (200, {"alerts": [{**current, **broken}]})
    for stale_at in (None, "soon"):
        broken["stale_at"] = stale_at
        assert tool.run("platform", "alerts")[1]["reason"] == "response_invalid", stale_at


FLEET_ROUTE = ("GET", "/v1/platform/fleet")
FLEET_SUMMARY = {"devices": 0, "online": 0, "vms": 0, "memory_alarms": 0}


def fleet_answers(hub: HubFake, *answers: tuple[Any, ...]) -> list[int]:
    """The hub answers `GET /v1/platform/fleet` with `answers` in turn, the last one again and again; the reads it got,
    one entry each."""
    reads: list[int] = []

    def answer(body: Any, request: Any) -> tuple[Any, ...]:
        reads.append(1)
        return answers[min(len(reads), len(answers)) - 1]

    hub.hooks[FLEET_ROUTE] = answer
    return reads


def stand(built_at: str, outdated: bool) -> tuple[int, dict[str, Any]]:
    """A `200` of the platform overview built for `built_at`, `outdated` or not."""
    lists: dict[str, Any] = {"devices": [], "vms": [], "orgs": []}
    return 200, {**lists, "summary": FLEET_SUMMARY, "built_at": built_at, "outdated": outdated}


UNAVAILABLE = (503, {"error": "unavailable"}, {"Retry-After": "1"})
"""The hub's answer while it holds no answer yet (`agent_hub.platform.fleet_store`)."""


def test_platform_fleet_carries_the_time_of_the_answer_and_reads_again_while_it_is_outdated(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`platform fleet` prints `built_at` and `outdated` as the hub sends them; while the answer is `outdated` it reads
    again after `FLEET_PAUSE_S`, at most `FLEET_REREADS` times, then prints the last answer with its `outdated`."""
    assert (security.FLEET_PAUSE_S, security.FLEET_REREADS) == (1.0, 5)
    monkeypatch.setattr(security, "FLEET_PAUSE_S", 0.01)
    old, new = "2026-12-26T10:00:00.000Z", "2026-12-26T10:07:00.000Z"
    reads = fleet_answers(hub, stand(old, True), stand(old, True), stand(new, False))
    code, shown = tool.run("platform", "fleet")
    assert code == 0, shown
    assert (shown["built_at"], shown["outdated"], len(reads)) == (new, False, 3)
    reads = fleet_answers(hub, stand(old, True))
    shown = tool.run("platform", "fleet")[1]
    assert (shown["built_at"], shown["outdated"], len(reads)) == (old, True, 1 + security.FLEET_REREADS)
    reads = fleet_answers(hub, stand(new, False))
    assert (tool.run("platform", "fleet")[1]["outdated"], len(reads)) == (False, 1)  # a current answer: one read


def test_platform_fleet_reads_again_while_the_hub_holds_no_answer_yet(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub's `503 unavailable` with `Retry-After` (no answer stored yet, the read asked for the first build): the
    tool reads again after `FLEET_PAUSE_S`, at most `FLEET_REREADS` times, and then fails with the hub's refusal; a
    `503` without `Retry-After` and every other refusal fail at once."""
    monkeypatch.setattr(security, "FLEET_PAUSE_S", 0.01)
    built_at = "2026-12-26T10:00:00.000Z"
    reads = fleet_answers(hub, UNAVAILABLE, stand(built_at, False))
    shown = tool.run("platform", "fleet")[1]
    assert (shown["built_at"], shown["outdated"], len(reads)) == (built_at, False, 2)
    reads = fleet_answers(hub, UNAVAILABLE)
    shown = tool.run("platform", "fleet")[1]
    assert (shown["hub_error"], shown["status"], shown["retry_after"]) == ("unavailable", 503, 1)
    assert len(reads) == 1 + security.FLEET_REREADS
    reads = fleet_answers(hub, (503, {"error": "unavailable"}))
    assert (tool.run("platform", "fleet")[1]["hub_error"], len(reads)) == ("unavailable", 1)
    reads = fleet_answers(hub, (500, {"error": "unavailable"}, {"Retry-After": "1"}))
    assert (tool.run("platform", "fleet")[1]["hub_error"], len(reads)) == ("unavailable", 1)


@pytest.mark.parametrize(
    "fields",
    [{"built_at": 5}, {"built_at": "2026-12-26"}, {"outdated": "yes"}, {"outdated": None}],
    ids=["time-not-text", "time-not-the-format", "outdated-not-a-flag", "outdated-null"],
)
def test_platform_fleet_refuses_a_time_or_flag_of_another_type(
    tool: Tool, hub: HubFake, account: User, fields: dict[str, Any]
) -> None:
    answer = {"devices": [], "vms": [], "orgs": [], "summary": FLEET_SUMMARY, **fields}
    hub.hooks[FLEET_ROUTE] = lambda body, request: (200, answer)
    assert tool.run("platform", "fleet")[1]["reason"] == "response_invalid"


def test_platform_fleet_prints_the_figures_of_the_shared_fixture(tool: Tool, hub: HubFake, account: User) -> None:
    """M6 (`contracts/fixtures/api/platform-fleet.response/valid/figures.json`, which the hub tests produce and the
    web client renders): the tool prints the hub's group of every VM, the counts per group, the CPU share and the
    summary of the whole platform as they came, and computes none of them."""
    answer = json.loads(FLEET.read_text())
    hub.hooks[("GET", "/v1/platform/fleet")] = lambda body, request: (200, answer)
    shown = tool.run("platform", "fleet")[1]
    assert (
        shown["summary"]
        == answer["summary"]
        == {
            "devices": 3,
            "online": 2,
            "paused": 0,
            "vms": 7,
            "memory_alarms": 1,
            "active_vms": 1,
            "active_sessions": 2,
            # ADR-1836: the test VMs apart from the ordinary work, as the hub counted them
            "test_vms": {"ci": 0, "test_run": 0},
            "active_test_vms": {"ci": 0, "test_run": 0},
        }
    )
    assert [vm["group"] for vm in shown["vms"]] == ["agent", "pool", "stopped", "broken", "work"]
    device = shown["devices"][0]
    assert (device["cpu_share"], device["group_counts"]) == (0.25, answer["devices"][0]["group_counts"])
    # the work the device carries now, apart from its inventory, as the hub counted it
    assert device["active"] == {"sessions": 2, "vms": 1, "tests": 0}
    assert shown["devices"] == answer["devices"]
    # a VM's footprint over its RAM and the shares of its sample, the hub's as they came
    vm = shown["vms"][0]
    latest = vm["latest"]
    assert (vm["memory_share"], latest["mem_share"], latest["guest_mem_available_share"]) == (0.5, 0.5, 0.125)


def test_security_page(tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch) -> None:
    fingerprint = hashlib.sha256(b64u_decode(hub.root_text, 32)).hexdigest()
    manifest = {"version": "1.2.3", "commit": "abc", "root_key_fingerprint": fingerprint}
    hub.hooks[("GET", "/build-manifest.json")] = lambda body, request: (200, manifest)
    code, shown = tool.run("security")
    assert code == 0, shown
    raw = json.dumps(manifest, separators=(",", ":")).encode()
    assert shown["build"] == {"hash": hashlib.sha256(raw).hexdigest(), **manifest}
    assert (shown["build_matches_root_key"], shown["root_key_fingerprint"]) == (True, fingerprint)
    assert shown["hub_key"]["id"] == "hub-test"
    answers: list[tuple[int, Any]] = [(200, {**manifest, "commit": ""}), (200, ["x"]), (404, {"error": "not_found"})]
    for answer in answers:

        def fixed(body: Any, request: Any, answer: tuple[int, Any] = answer) -> tuple[int, Any]:
            return answer

        hub.hooks[("GET", "/build-manifest.json")] = fixed
        shown = tool.run("security")[1]
        assert (shown["build"], shown["build_matches_root_key"]) == (None, False)
    assert security._manifest(b"\xff") is None
    state_file = tool.home / "state.json"
    state = json.loads(state_file.read_text())
    del state["platform_root_key"]
    state_file.write_text(json.dumps(state))
    assert tool.run("security")[1]["root_key_fingerprint"] is None

    def unreachable(*args: Any, **kwargs: Any) -> Any:
        raise httpx.ConnectError("down")

    monkeypatch.setattr(httpx.Client, "get", unreachable)
    assert tool.run("security")[1]["error"] == "hub_unreachable"

    def late(*args: Any, **kwargs: Any) -> Any:
        raise httpx.ReadTimeout("late")

    monkeypatch.setattr(httpx.Client, "get", late)
    assert tool.run("security")[1]["error"] == "hub_timeout"
