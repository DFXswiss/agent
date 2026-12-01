"""The default workgroup is named like its organization (`orgname.py`): a new org names it so, `org rename` takes it
along while it still has the old org name or "Default", and an admin's `org show` renames a default workgroup still
called "Default" once."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_platform.orgs import LEGACY_WG_NAMES

from .conftest import Tool
from .hubfake import HubFake, User
from .seeding import private_org, reader


def wg_names(tool: Tool, org: str) -> dict[str, str]:
    return {row["wg_id"]: row["name"] for row in tool.run("wg", "list", "--org", org)[1]["workgroups"]}


def name_default_wg(hub: HubFake, user: User, org: str, name: str) -> None:
    """A `wg.profile` of the default workgroup written by another client of the user."""
    found = hub.orgs[org]
    key = hub.org_key(org, user)
    hub.add_event(org, user, key, "wg.profile", {"name": name}, lh=found.log.head.seq, wg=found.log.state.default_wg)


def test_a_new_org_names_its_default_workgroup_like_itself(tool: Tool, hub: HubFake, account: User) -> None:
    for locale in ("en", "de"):
        account.settings["locale"] = locale
        created = tool.run("org", "create", "--name", f" Example {locale} ")[1]
        assert wg_names(tool, created["org_id"]) == {created["default_wg"]: f"Example {locale}"}


def test_rename_takes_the_default_workgroup_along(tool: Tool, hub: HubFake, account: User) -> None:
    created = tool.run("org", "create", "--name", "Example")[1]
    org, wg = created["org_id"], created["default_wg"]
    code, renamed = tool.run("org", "rename", "--org", org, "--name", "  Example Labs ")
    assert code == 0, renamed
    assert renamed == {
        "ok": True,
        "org_id": org,
        "name": "Example Labs",
        "default_wg": wg,
        "default_wg_name": "Example Labs",
        "default_wg_renamed": True,
    }
    assert tool.run("org", "show", "--org", org)[1]["name"] == "Example Labs"
    assert wg_names(tool, org) == {wg: "Example Labs"}
    # the same name again: only the org profile is written
    assert tool.run("org", "rename", "--org", org, "--name", "Example Labs")[1]["default_wg_renamed"] is False


@pytest.mark.parametrize("legacy", sorted(LEGACY_WG_NAMES))
def test_rename_takes_a_legacy_default_name_along(tool: Tool, hub: HubFake, account: User, legacy: str) -> None:
    org = private_org(hub, account)
    name_default_wg(hub, account, org, legacy)
    renamed = tool.run("org", "rename", "--org", org, "--name", "Home")[1]
    assert (renamed["default_wg_name"], renamed["default_wg_renamed"]) == ("Home", True)
    assert wg_names(tool, org)[hub.orgs[org].log.state.default_wg] == "Home"


def test_rename_keeps_a_name_chosen_on_purpose(tool: Tool, hub: HubFake, account: User) -> None:
    created = tool.run("org", "create", "--name", "Example")[1]
    org, wg = created["org_id"], created["default_wg"]
    assert tool.run("wg", "rename", "--wg", wg, "--name", "Operations")[1]["name"] == "Operations"
    renamed = tool.run("org", "rename", "--org", org, "--name", "Example Labs")[1]
    assert (renamed["default_wg_name"], renamed["default_wg_renamed"]) == ("Operations", False)
    assert wg_names(tool, org) == {wg: "Operations"}
    assert tool.run("org", "show", "--org", org)[1]["name"] == "Example Labs"


def test_rename_needs_an_admin_a_name_and_the_key(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    other, _bob, org, _wg = reader(tool, hub, tmp_path)
    assert other.run("org", "rename", "--org", org, "--name", "Mine")[1]["error"] == "not_admin"
    assert tool.run("org", "rename", "--org", org, "--name", " ")[1]["error"] == "invalid_argument"
    hub.hooks[("POST", "/v1/events")] = lambda b, r: (200, {"results": []})
    assert tool.run("org", "rename", "--org", org, "--name", "X")[1]["reason"] == "response_invalid"
    del hub.hooks[("POST", "/v1/events")]
    hub.wraps[:] = [wrap for wrap in hub.wraps if wrap["scope"] != "org" or wrap["recipient_id"] != account.id]
    assert tool.run("org", "rename", "--org", org, "--name", "X")[1]["reason"] == "key_missing"


def test_an_admin_opening_renames_a_default_workgroup_still_called_default(
    tool: Tool, hub: HubFake, account: User
) -> None:
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    assert wg_names(tool, org)[wg] == "Default"  # as earlier clients named it
    shown = tool.run("org", "show", "--org", org)[1]
    assert shown["default_wg_name"] == "renamed"
    assert {row["wg_id"]: row["name"] for row in shown["workgroups"]}[wg] == "Private"
    # once: nothing is left to do at the next opening
    written = len(hub.events[org])
    assert tool.run("org", "show", "--org", org)[1]["default_wg_name"] == "kept"
    assert len(hub.events[org]) == written


def test_opening_keeps_other_names_and_needs_an_admin(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    org = private_org(hub, account)
    name_default_wg(hub, account, org, "Operations")
    assert tool.run("org", "show", "--org", org)[1]["default_wg_name"] == "kept"
    assert wg_names(tool, org)[hub.orgs[org].log.state.default_wg] == "Operations"
    other, _bob, team, _wg = reader(tool, hub, tmp_path)
    name_default_wg(hub, account, team, "Default")
    assert other.run("org", "show", "--org", team)[1]["default_wg_name"] == "not_admin"
    assert wg_names(tool, team)[hub.orgs[team].log.state.default_wg] == "Default"
    # an opening that fails to write still shows the org
    hub.hooks[("POST", "/v1/events")] = lambda b, r: (200, {"results": []})
    shown = tool.run("org", "show", "--org", team)[1]
    assert (shown["ok"], shown["default_wg_name"]) == (True, "failed")
    del hub.hooks[("POST", "/v1/events")]
    assert tool.run("org", "show", "--org", team)[1]["default_wg_name"] == "renamed"
