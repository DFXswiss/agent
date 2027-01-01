"""The default workgroup is named like its organization (`orgname.py`): a new org names it so, `org rename` takes it
along while it still has the old org name or "Default", and an admin's `org show` renames a default workgroup still
called "Default" once; the private organization and its default workgroup are named "Privat <own name>" and follow a
new own name."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_platform import orgname
from agent_platform.orgname import Plan, plan
from agent_platform.orgs import LEGACY_PRIVATE_NAMES, LEGACY_WG_NAMES, private_name

from .conftest import Tool, make_tool, pair_user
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
        created = tool.run("org", "create", "--session-vm-cpus", "4", "--name", f" Example {locale} ")[1]
        assert wg_names(tool, created["org_id"]) == {created["default_wg"]: f"Example {locale}"}


def test_rename_takes_the_default_workgroup_along(tool: Tool, hub: HubFake, account: User) -> None:
    created = tool.run("org", "create", "--session-vm-cpus", "4", "--name", "Example")[1]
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
    created = tool.run("org", "create", "--session-vm-cpus", "4", "--name", "Example")[1]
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


def own_name(hub: HubFake, user: User, org: str, name: str) -> None:
    """A new own display name of the user in the org, written by another client."""
    found = hub.orgs[org]
    key = hub.org_key(org, user)
    hub.add_event(org, user, key, "member.profile", {"display_name": name}, lh=found.log.head.seq, ref=user.id)


def test_the_plan() -> None:
    names = ["Ada", "Ada Example"]
    # a team org: only a default workgroup with an earlier default name follows the org
    assert plan(False, "Example", "Default", names) == Plan(wg="Example")
    assert plan(False, "Example", "Operations", names) == Plan()
    assert plan(False, "Example", "Example", names) == Plan()
    assert plan(False, None, "Default", names) == Plan()
    assert plan(False, "Example", None, names) == Plan()
    # a private org: "Privat <own name>" for the org and a default workgroup that follows it
    assert plan(True, "Private", "Default", names) == Plan(org="Privat Ada Example", wg="Privat Ada Example")
    assert plan(True, "Privat", "Private", names) == Plan(org="Privat Ada Example", wg="Privat Ada Example")
    assert plan(True, "Privat Ada", "Privat Ada", names) == Plan(org="Privat Ada Example", wg="Privat Ada Example")
    assert plan(True, "Private", "Privat Ada Example", names) == Plan(org="Privat Ada Example")
    assert plan(True, "Privat Ada Example", "Standard", names) == Plan(wg="Privat Ada Example")
    assert plan(True, "Privat Ada Example", "Privat Ada Example", names) == Plan()
    assert plan(True, "Private", "Operations", names) == Plan(org="Privat Ada Example")
    # a private org named on purpose is left alone (its default workgroup follows it as in a team org)
    assert plan(True, "Family", "Default", names) == Plan(wg="Family")
    assert plan(True, "Family", "Privat Ada", names) == Plan()
    # without an own name (or an org name) only the team rule applies
    assert plan(True, "Private", "Default", []) == Plan(wg="Private")
    assert plan(True, None, "Default", names) == Plan()
    # the name stays a valid org name
    assert private_name(" " + "x" * 80) == "Privat " + "x" * 73
    assert all(name in LEGACY_PRIVATE_NAMES for name in ("Private", "Privat"))


def test_an_admin_opening_names_the_private_org_after_the_own_name(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    assert wg_names(tool, org)[wg] == "Default"  # as earlier clients named it, the org "Private"
    shown = tool.run("org", "show", "--org", org)[1]
    assert shown["org_names"] == "renamed"
    assert shown["name"] == "Privat Ada"
    assert {row["wg_id"]: row["name"] for row in shown["workgroups"]}[wg] == "Privat Ada"
    # once: nothing is left to do at the next opening
    written = len(hub.events[org])
    assert tool.run("org", "show", "--org", org)[1]["org_names"] == "kept"
    assert len(hub.events[org]) == written
    # a new own display name: both follow at the next opening
    own_name(hub, account, org, "Ada Example")
    shown = tool.run("org", "show", "--org", org)[1]
    assert (shown["org_names"], shown["name"]) == ("renamed", "Privat Ada Example")
    assert wg_names(tool, org)[wg] == "Privat Ada Example"


def test_another_admin_opening_leaves_the_private_org_name_to_its_founder(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path
) -> None:
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    hub.anchor_user(account)
    carol = hub.add_user(display_name="Carol", anchor="certify")
    carol_tool = make_tool(tmp_path / "carol")
    pair_user(carol_tool, hub, carol)
    argv = ("org", "admit", "--org", org, "--user", carol.id, "--role", "admin", "--name", "Carol")
    assert tool.run(*argv)[1]["ok"] is True
    # Carol, a second admin, opens the private org still called "Private": its name stays, only the workgroup rule
    shown = carol_tool.run("org", "show", "--org", org)[1]
    assert (shown["role"], shown["org_names"], shown["name"]) == ("admin", "renamed", "Private")
    assert wg_names(tool, org)[wg] == "Private"
    assert carol_tool.run("org", "show", "--org", org)[1]["org_names"] == "kept"
    # the founder's opening names both after the founder
    shown = tool.run("org", "show", "--org", org)[1]
    assert (shown["org_names"], shown["name"]) == ("renamed", "Privat Ada")
    assert wg_names(tool, org)[wg] == "Privat Ada"


def test_a_workgroup_renamed_by_hand_keeps_its_name_and_the_org_follows(
    tool: Tool, hub: HubFake, account: User
) -> None:
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    name_default_wg(hub, account, org, "Privat Ada")
    shown = tool.run("org", "show", "--org", org)[1]
    assert (shown["org_names"], shown["name"]) == ("renamed", "Privat Ada")
    assert wg_names(tool, org)[wg] == "Privat Ada"
    # a private org renamed on purpose stays, and so does its own default workgroup name
    tool.run("org", "rename", "--org", org, "--name", "Family")
    name_default_wg(hub, account, org, "Operations")
    own_name(hub, account, org, "Ada Example")
    assert tool.run("org", "show", "--org", org)[1]["org_names"] == "kept"
    assert (tool.run("org", "show", "--org", org)[1]["name"], wg_names(tool, org)[wg]) == ("Family", "Operations")


def test_an_admin_opening_renames_a_default_workgroup_still_called_default(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other, _bob, team, _wg = reader(tool, hub, tmp_path)
    wg = hub.orgs[team].log.state.default_wg
    name_default_wg(hub, account, team, "Default")  # as earlier clients named it
    assert other.run("org", "show", "--org", team)[1]["org_names"] == "not_admin"
    assert wg_names(tool, team)[wg] == "Default"
    # an opening that fails to write still shows the org, and names what it did not write
    hub.hooks[("POST", "/v1/events")] = lambda b, r: (200, {"results": []})
    shown = tool.run("org", "show", "--org", team)[1]
    assert (shown["ok"], shown["org_names"], shown["name"]) == (False, "failed", "Acme")
    assert "org_names" in [item["step"] for item in shown["refused"]]
    del hub.hooks[("POST", "/v1/events")]
    assert tool.run("org", "show", "--org", team)[1]["org_names"] == "renamed"
    assert wg_names(tool, team)[wg] == "Acme"
    assert tool.run("org", "show", "--org", team)[1]["org_names"] == "kept"
    # a name chosen on purpose stays
    name_default_wg(hub, account, team, "Operations")
    assert tool.run("org", "show", "--org", team)[1]["org_names"] == "kept"
    # without the current org key nothing is written
    name_default_wg(hub, account, team, "Default")
    monkeypatch.setattr(orgname, "_post", lambda *args: False)
    assert tool.run("org", "show", "--org", team)[1]["org_names"] == "no_key"
