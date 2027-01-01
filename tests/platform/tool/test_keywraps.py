"""`org catch-up`: the wraps the hub offers as missing are created only when the verified logs confirm them."""

from __future__ import annotations

import secrets
from pathlib import Path
from typing import Any

import pytest

from agent_platform import keywraps
from agent_platform.batch import make_wrap
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.wraps import WrapSlot
from agent_runner.crypto.wrap import unwrap_key

from .conftest import Tool
from .hubfake import HubFake, User
from .seeding import assign_device, reader
from .teams import assign, decertify, grant_platform_access


def test_catch_up_wraps_what_the_logs_confirm(tool: Tool, hub: HubFake, account: User) -> None:
    org, wg, device = assign_device(tool, hub, account)
    code, nothing = tool.run("org", "catch-up", "--org", org)
    assert code == 0, nothing
    assert (nothing["offered"], nothing["wrapped"]) == (0, 0)
    hub.wraps[:] = [wrap for wrap in hub.wraps if wrap["recipient_id"] != device]
    code, done = tool.run("org", "catch-up", "--org", org)
    assert code == 0, done
    assert (done["offered"], done["wrapped"]) == (3, 3)
    slots = {(w["scope"], w["scope_id"]) for w in hub.wraps if w["recipient_id"] == device}
    assert slots == {("org", org), ("wg", wg), ("cred", account.id)}
    # a hub that asks for wraps to outsiders, for old epochs or in odd shapes gets nothing, nor does one that asks for
    # the organization's credential key, which the actor holds, for an assigned device (KM-35)
    held = WrapSlot("cred", org, 1, account.id)
    wrap = make_wrap(account.identity, held, account.identity.kem_public(), secrets.token_bytes(32))
    hub.wraps.append({**wrap, "wrapped_by": account.id, "created_at": "2026-12-26T12:00:00.000Z"})
    stranger = uuid7()
    offer = [
        {"scope": "cred", "scope_id": org, "epoch": 1, "recipient_id": device},
        {"scope": "org", "scope_id": org, "epoch": 1, "recipient_id": stranger},
        {"scope": "wg", "scope_id": wg, "epoch": 2, "recipient_id": device},
        {"scope": "cred", "scope_id": account.id, "epoch": 2, "recipient_id": device},
        {"scope": "cred", "scope_id": uuid7(), "epoch": 1, "recipient_id": device},
        {"scope": "cred", "scope_id": account.id, "epoch": 1, "recipient_id": stranger},
        {"scope": "org", "scope_id": org, "epoch": True, "recipient_id": device},
        {"scope": "org", "scope_id": 5, "epoch": 1, "recipient_id": device},
        "x",
    ]
    hub.hooks[("GET", f"/v1/orgs/{org}/catch-up")] = lambda body, request: (200, {"missing": offer})
    before = len(hub.wraps)
    assert tool.run("org", "catch-up", "--org", org)[1] == {"ok": True, "org_id": org, "offered": 6, "wrapped": 0}
    assert len(hub.wraps) == before
    assert tool.run("org", "catch-up", "--org", "x")[1]["error"] == "invalid_argument"


def test_catch_up_without_a_credential_key(tool: Tool, hub: HubFake, account: User) -> None:
    org, _wg, device = assign_device(tool, hub, account)
    hub.wraps[:] = [wrap for wrap in hub.wraps if wrap["recipient_id"] != device and wrap["scope"] != "cred"]
    done = tool.run("org", "catch-up", "--org", org)[1]
    assert (done["offered"], done["wrapped"]) == (4, 2)


def test_a_promoted_member_gets_every_epoch_of_the_organizations_key(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1892, "Admin added": no step of a person. The command that promotes the member delivers the organization's
    credential key right after it (`upkeep.follow_up`), in every epoch the promoting admin opens."""
    _other, bob, org, _wg = reader(tool, hub, tmp_path)
    keys = {epoch: secrets.token_bytes(32) for epoch in (1, 2)}
    for epoch, key in keys.items():
        slot = WrapSlot("cred", org, epoch, account.id)
        wrap = make_wrap(account.identity, slot, account.identity.kem_public(), key)
        hub.wraps.append({**wrap, "wrapped_by": account.id, "created_at": "2026-12-26T12:00:00.000Z"})

    def delivered() -> dict[int, bytes]:
        found = [w for w in hub.wraps if (w["scope"], w["scope_id"], w["recipient_id"]) == ("cred", org, bob.id)]
        return {
            w["epoch"]: unwrap_key(
                bob.identity.kem, scope="cred", scope_id=org, epoch=w["epoch"], recipient=bob.id, wrap=w["wrap"]
            )
            for w in found
        }

    # a member that is no admin gets none of it, whatever the hub asks for
    slots = [{"scope": "cred", "scope_id": org, "epoch": epoch, "recipient_id": bob.id} for epoch in (1, 2, 3)]
    hub.hooks[("GET", f"/v1/orgs/{org}/catch-up")] = lambda body, request: (200, {"missing": slots})
    assert tool.run("org", "catch-up", "--org", org)[1]["wrapped"] == 0
    del hub.hooks[("GET", f"/v1/orgs/{org}/catch-up")]
    assert delivered() == {}
    code, done = tool.run("member", "role", "--org", org, "--user", bob.id, "--role", "admin")
    assert code == 0, done
    assert delivered() == keys
    # an epoch the promoting admin does not hold is never sent
    hub.wraps[:] = [w for w in hub.wraps if w["scope_id"] != org or w["scope"] != "cred" or w["recipient_id"] != bob.id]
    hub.hooks[("GET", f"/v1/orgs/{org}/catch-up")] = lambda body, request: (200, {"missing": slots})
    # and each request carries at most `WRAPS_PER_REQUEST` wraps, so the hub answers it within the maximum (ADR-1191)
    sizes: list[int] = []

    def counted(body: Any, _request: Any) -> None:
        sizes.append(len(body["wraps"]))

    hub.hooks[("POST", "/v1/wraps")] = counted
    monkeypatch.setattr(keywraps, "WRAPS_PER_REQUEST", 1)
    assert tool.run("org", "catch-up", "--org", org)[1] == {"ok": True, "org_id": org, "offered": 3, "wrapped": 2}
    assert sizes == [1, 1]
    assert delivered() == keys


def test_catch_up_hands_on_no_key_of_a_decertified_device(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path
) -> None:
    """The organization's key is handed on only from a wrap whose maker counts today, as in the web client
    (`readOrgKeys` with the excluded devices of the verified platform log)."""
    _other, bob, org, wg = reader(tool, hub, tmp_path)
    grant_platform_access(hub, org)
    device, _seq = assign(tool, hub, wg)
    code, promoted = tool.run("member", "role", "--org", org, "--user", bob.id, "--role", "admin")
    assert code == 0, promoted
    slot = WrapSlot("cred", org, 1, account.id)
    wrap = make_wrap(hub.platform_devices[device], slot, account.identity.kem_public(), secrets.token_bytes(32))
    hub.wraps.append({**wrap, "wrapped_by": device, "created_at": "2026-12-26T12:00:00.000Z"})
    missing = [{"scope": "cred", "scope_id": org, "epoch": 1, "recipient_id": bob.id}]
    hub.hooks[("GET", f"/v1/orgs/{org}/catch-up")] = lambda body, request: (200, {"missing": missing})
    assert tool.run("org", "catch-up", "--org", org)[1]["wrapped"] == 1
    decertify(hub, device)
    assert tool.run("org", "catch-up", "--org", org)[1]["wrapped"] == 0
    # the platform log alone decides: the organization's own log still assigns the device
    assert (device, wg) in hub.orgs[org].log.state.assignments


def test_catch_up_skips_orgs_whose_log_fails(tool: Tool, hub: HubFake, account: User) -> None:
    org, _wg, device = assign_device(tool, hub, account)
    hub.wraps[:] = [wrap for wrap in hub.wraps if not (wrap["recipient_id"] == device and wrap["scope"] == "cred")]
    original = hub.r_me
    hub.override(
        "r_me",
        lambda request, body: (
            200,
            {**original(request, body)[1], "orgs": [{"org_id": uuid7()}, *original(request, body)[1]["orgs"]]},
        ),
    )
    assert tool.run("org", "catch-up", "--org", org)[1]["wrapped"] == 1
