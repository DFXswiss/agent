"""Devices (stage a, 11-agent-access.md section 8.4; 06-web.md section 7.3): `device list|unassign|rename|invite`
and the owed work after a decertification (`org rotate`), against the hub fake. An unassigned device gets no wrap of
the new epochs and, once it lost access to the user's credential key, no wrap of the new `CK` either."""

from __future__ import annotations

import contextlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agent_platform import devices
from agent_platform.account import Account
from agent_platform.reader import VERIFIED, Settled
from agent_platform.state import Home
from agent_runner.crypto import invite as invite_format
from agent_runner.crypto.credential import open_credential
from agent_runner.crypto.encoding import b64u_decode, parse_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.state import ORG, WG
from agent_runner.crypto.wrap import unwrap_key

from .conftest import Tool
from .fakes.membership import extra
from .hubfake import HubFake, User
from .teams import assign, decertify, grant_platform_access, join, private_org, team, wg_create

FIGURES = Path(__file__).parents[3] / "contracts/fixtures/api/org-devices.response/valid/capacity-figures.json"


def own_ck(hub: HubFake, user: User, epoch: int) -> bytes:
    wrap = next(
        w
        for w in hub.wraps
        if (w["scope"], w["scope_id"], w["epoch"], w["recipient_id"]) == ("cred", user.id, epoch, user.id)
    )
    return unwrap_key(
        user.identity.kem, scope="cred", scope_id=user.id, epoch=epoch, recipient=user.id, wrap=wrap["wrap"]
    )


def test_list_and_rename(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    device, seq = assign(tool, hub, wg)
    extra(hub).online[device] = True
    extra(hub).hub_devices.append({"device_id": "unknown-to-the-log", "online": True})
    code, renamed = tool.run("device", "rename", "--device", device, "--name", " Mac mini ")
    assert code == 0, renamed
    assert (renamed["org_id"], renamed["label"]) == (org, "Mac mini")
    # a forged label is ignored
    forged: Any = json.loads(json.dumps(hub.events[org][-1]))
    forged["event"]["ct"] = forged["event"]["ct"][:-4] + "AAAA"
    hub.events[org].append({**forged, "scope_seq": len(hub.events[org]) + 1})
    listed = tool.run("device", "list", "--org", org)[1]["orgs"]
    row = listed[0]["devices"][0]
    assert row == {
        "device_id": device,
        "label": "Mac mini",
        "kind": "platform",
        "platform_seq": seq,
        "decertified": False,
        "workgroups": [wg],
        "organization": False,
        "hub": {
            "online": True,
            "last_seen_at": None,
            "agent_version": "1.0.0",
            "capacity": row["hub"]["capacity"],
            "capacity_low": False,
            "capacity_reasons": [],
            "memory_use": {"used_mib": 0, "budget_mib": 8192, "share": 0, "short": False, "low_below_mib": 819.2},
            "load": None,
            "session_limit": None,
            "state": "active",
            "vms": [],
        },
    }
    assert tool.run("device", "rename", "--device", device, "--name", "Studio", "--org", org)[1]["label"] == "Studio"
    decertify(hub, device)
    everything = tool.run("device", "list")[1]["orgs"]
    assert [(item["org_id"], [d["label"] for d in item["devices"]]) for item in everything] == [(org, ["Studio"])]
    assert everything[0]["devices"][0]["decertified"] is True
    hub.hooks[("GET", f"/v1/orgs/{org}/devices")] = lambda b, r: (200, {"devices": ["x"]})
    assert tool.run("device", "list", "--org", org)[1]["reason"] == "response_invalid"


def test_list_prints_the_capacity_figures_of_the_shared_fixture(tool: Tool, hub: HubFake, account: User) -> None:
    """M6 (`contracts/fixtures/api/org-devices.response/valid/capacity-figures.json`, which the hub tests produce and
    the web client renders): for each capacity of the fixture the tool prints exactly the hub's figures - why the
    capacity is low, the memory use, the session limit per VM - and the device's load (ADR-819: the score, its CPU
    and RAM use, the time and whether it is fresh, `-` in no form: null without a measurement), and computes none of
    them. `cpu_use` left the output."""
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    device, _seq = assign(tool, hub, wg)
    keys = ("capacity", "capacity_low", "capacity_reasons", "memory_use", "load", "session_limit")
    rows = json.loads(FIGURES.read_text())["devices"]
    assert {row["load"] is None for row in rows} == {True, False}  # with a measurement and without one
    for row in rows:
        extra(hub).capacities[device] = row["capacity"]
        extra(hub).loads[device] = row["load"]
        shown = tool.run("device", "list", "--org", org)[1]["orgs"][0]["devices"][0]["hub"]
        assert {key: shown[key] for key in keys} == {key: row[key] for key in keys}, row["device_id"]
        assert "cpu_use" not in shown
    stale = {**rows[0]["load"], "fresh": False}
    extra(hub).loads[device] = stale
    assert tool.run("device", "list", "--org", org)[1]["orgs"][0]["devices"][0]["hub"]["load"] == stale


def test_list_shows_whom_a_platform_device_serves(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-471: the hub's `serves` of a platform device (organizations, joined by itself, sessions, VMs) is shown."""
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    device, _seq = assign(tool, hub, wg)
    serves = {"orgs": 3, "joined_by_itself": False, "sessions": 2, "vms": 1}
    row = {
        "device_id": device,
        "kind": "platform",
        "state": "active",
        "online": True,
        "last_seen_at": None,
        "agent_version": "1.0.0",
        "capacity": {},
        "capacity_low": False,
        "assigned_wgs": [wg],
        "assigned_org": False,
        "vms": [],
        "serves": serves,
    }
    hub.hooks[("GET", f"/v1/orgs/{org}/devices")] = lambda b, r: (200, {"devices": [row]})
    listed = tool.run("device", "list", "--org", org)[1]["orgs"][0]
    assert listed["devices"][0]["hub"]["serves"] == serves
    # a hub before CAPACITY-STATE names no reasons: the tool says so with null, it decides none itself
    assert listed["devices"][0]["hub"]["capacity_reasons"] is None


M6_ROW = Path(__file__).resolve().parents[3] / "contracts/fixtures/api/org-devices.response/valid/capacity-reasons.json"
"""The M6 of the owner's report as the hub serves it (the hub's own test produces it from the runner's heartbeat,
tests/platform/hub/stream/test_capacity_state.py; the web's device card shows the same row)."""


def test_list_shows_what_the_hub_names_short(tool: Tool, hub: HubFake, account: User) -> None:
    """CAPACITY-STATE: `device list` shows the hub's reasons and figures as they are - the M6 waits for its queue, its
    RAM is not short - the same state the web's device card shows."""
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    device, _seq = assign(tool, hub, wg)
    served = json.loads(M6_ROW.read_text())["devices"][0]
    hub.hooks[("GET", f"/v1/orgs/{org}/devices")] = lambda b, r: (200, {"devices": [{**served, "device_id": device}]})
    shown = tool.run("device", "list", "--org", org)[1]["orgs"][0]["devices"][0]["hub"]
    assert (shown["capacity_low"], shown["capacity_reasons"]) == (True, ["queued"])
    assert shown["capacity"] == served["capacity"]
    assert (shown["capacity"]["memory_measured_free_mib"], shown["capacity"]["memory_queued_mib"]) == (11818, 16384)


def test_list_names_devices_without_a_label_by_their_hardware_once(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    unnamed, _ = assign(tool, hub, wg)
    labelled, _ = assign(tool, hub, wg)
    malformed, _ = assign(tool, hub, wg)
    extra(hub).name_hints.update({unnamed: " Mac Studio M5 Ultra ", labelled: "Mac mini M4", malformed: "x" * 101})
    assert tool.run("device", "rename", "--device", labelled, "--name", "Build machine")[1]["label"] == "Build machine"
    listed = tool.run("device", "list", "--org", org)[1]["orgs"][0]
    assert listed["named"] == [unnamed]
    rows = {row["device_id"]: row for row in listed["devices"]}
    assert (rows[unnamed]["label"], rows[unnamed]["hub"]["name_hint"]) == ("Mac Studio M5 Ultra", "Mac Studio M5 Ultra")
    assert rows[labelled]["label"] == "Build machine"  # the label a person set stays
    assert (rows[malformed]["label"], "name_hint" in rows[malformed]["hub"]) == (None, False)
    # written into the log: the next list reads it and writes nothing
    again = tool.run("device", "list", "--org", org)[1]["orgs"][0]
    assert "named" not in again
    labels = {row["device_id"]: row["label"] for row in again["devices"]}
    assert labels == {unnamed: "Mac Studio M5 Ultra", labelled: "Build machine", malformed: None}


def test_list_names_devices_by_their_host_names(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-3033: a device without a label gets "<host name> · <hardware>", the host name alone without a hardware name,
    the hardware name alone while the hub knows no (well-formed) host name."""
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    both, host_only, malformed = (assign(tool, hub, wg)[0] for _ in range(3))
    extra(hub).name_hints.update({both: "Mac mini M4", malformed: "Mac mini M4"})
    extra(hub).host_names.update({both: "runner-07", host_only: "runner-08", malformed: "runner-09.example.org"})
    listed = tool.run("device", "list", "--org", org)[1]["orgs"][0]
    rows = {row["device_id"]: row for row in listed["devices"]}
    assert sorted(listed["named"]) == sorted([both, host_only, malformed])
    assert {device: rows[device]["label"] for device in rows} == {
        both: "runner-07 · Mac mini M4",
        host_only: "runner-08",
        malformed: "Mac mini M4",
    }
    assert (rows[both]["hub"]["host_name"], "host_name" in rows[malformed]["hub"]) == ("runner-07", False)


def test_list_relabels_a_hardware_only_label_once(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-3033: a device whose newest verified label is exactly its hardware name gets "<host name> · <hardware>"
    once; a label a person wrote, a device without a host name and a label too long to add the host to stay."""
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    hardware, person, no_host, long = (assign(tool, hub, wg)[0] for _ in range(4))
    hint = {hardware: "Mac mini M4", person: "Mac mini M4", no_host: "Mac mini M4", long: "x" * 95}
    extra(hub).name_hints.update(hint)
    extra(hub).host_names.update({hardware: "runner-07", person: "runner-08", long: "runner-10"})
    for device, label in {**hint, person: "Build machine"}.items():
        assert tool.run("device", "rename", "--device", device, "--name", label)[1]["label"] == label
    listed = tool.run("device", "list", "--org", org)[1]["orgs"][0]
    assert listed["named"] == [hardware]
    labels = {row["device_id"]: row["label"] for row in listed["devices"]}
    assert labels == {
        hardware: "runner-07 · Mac mini M4",
        person: "Build machine",
        no_host: "Mac mini M4",
        long: "x" * 95,
    }
    # written into the log: the next list reads the new label and writes nothing
    again = tool.run("device", "list", "--org", org)[1]["orgs"][0]
    assert "named" not in again
    assert {row["device_id"]: row["label"] for row in again["devices"]} == labels


def test_list_names_a_device_without_a_model_by_its_host_name_alone(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-3033: a computer without a model proposes its host name as its hardware name; the label is the host name
    once, and a label that is that name, also equal but for case, is never replaced."""
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    unlabelled, labelled, cased = (assign(tool, hub, wg)[0] for _ in range(3))
    extra(hub).name_hints.update({unlabelled: "runner-07.example.org", labelled: "runner-08", cased: "Runner-09"})
    extra(hub).host_names.update({unlabelled: "runner-07", labelled: "runner-08", cased: "runner-09"})
    for device, label in {labelled: "runner-08", cased: "Runner-09"}.items():
        assert tool.run("device", "rename", "--device", device, "--name", label)[1]["label"] == label
    listed = tool.run("device", "list", "--org", org)[1]["orgs"][0]
    assert listed["named"] == [unlabelled]
    labels = {row["device_id"]: row["label"] for row in listed["devices"]}
    assert labels == {unlabelled: "runner-07", labelled: "runner-08", cased: "Runner-09"}
    assert "named" not in tool.run("device", "list", "--org", org)[1]["orgs"][0]


def test_list_never_replaces_a_label_set_between_its_read_and_its_write(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-3033: a label a person sets after the labels were read and before the write stays: the labels are read
    again directly before each write, for a device without a label and for a hardware-only one."""
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    unlabelled, hardware = (assign(tool, hub, wg)[0] for _ in range(2))
    extra(hub).name_hints.update({unlabelled: "Mac mini M4", hardware: "Mac mini M4"})
    extra(hub).host_names.update({unlabelled: "runner-07", hardware: "runner-08"})
    assert tool.run("device", "rename", "--device", hardware, "--name", "Mac mini M4")[1]["label"] == "Mac mini M4"
    first_labelled, first_newest = devices.labelled, devices.newest_labels
    reads = {"labelled": 0, "newest": 0}

    def person(account_now: Account, org_id: str, device: str, label: str) -> None:
        devices.device_rename(account_now, device, label, org_id)

    def labelled(account_now: Account, org_id: str) -> frozenset[str] | None:
        found = first_labelled(account_now, org_id)
        reads["labelled"] += 1
        if reads["labelled"] == 1:
            person(account_now, org_id, unlabelled, "Build machine")
        return found

    def newest_labels(account_now: Account, org_id: str) -> dict[str, str | None]:
        found = first_newest(account_now, org_id)
        reads["newest"] += 1
        if reads["newest"] == 1:
            person(account_now, org_id, hardware, "Studio by the window")
        return found

    monkeypatch.setattr(devices, "labelled", labelled)
    monkeypatch.setattr(devices, "newest_labels", newest_labels)
    listed = tool.run("device", "list", "--org", org)[1]["orgs"][0]
    assert "named" not in listed
    # both decisions were taken on the stale read, and both writes were held back by the fresh one
    assert reads["labelled"] >= 2
    assert reads["newest"] >= 2
    monkeypatch.undo()
    again = tool.run("device", "list", "--org", org)[1]["orgs"][0]
    assert "named" not in again
    labels = {row["device_id"]: row["label"] for row in again["devices"]}
    assert labels == {unlabelled: "Build machine", hardware: "Studio by the window"}


@pytest.mark.parametrize(
    ("hint", "expected"),
    [
        ("runner-07", True),
        (" Runner-07 ", True),
        ("RUNNER-07.Example.Org", True),
        ("runner-070", False),
        ("runner-07 box", False),
        ("example.runner-07", False),
        ("Mac mini M4", False),
        (None, False),
    ],
)
def test_is_host_hint(hint: str | None, expected: bool) -> None:
    assert devices.is_host_hint("runner-07", hint) is expected
    assert devices.is_host_hint(None, hint) is False
    proposed = "runner-07" if expected or hint is None else f"runner-07 · {hint}"
    assert devices.proposed_label("runner-07", hint) == proposed


def test_list_never_relabels_by_a_label_it_cannot_verify(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-3033: the newest `device.profile` decides; an unverifiable one is never replaced, also when an older
    verified label is the hardware name."""
    org = private_org(hub, account)
    device, _ = assign(tool, hub, hub.orgs[org].log.state.default_wg)
    extra(hub).name_hints[device] = "Mac mini M4"
    extra(hub).host_names[device] = "runner-07"
    for _ in range(2):
        assert tool.run("device", "rename", "--device", device, "--name", "Mac mini M4")[1]["label"] == "Mac mini M4"
    forge_last_event(hub, org)
    listed = tool.run("device", "list", "--org", org)[1]["orgs"][0]
    assert ("named" in listed, listed["devices"][0]["label"]) == (False, "Mac mini M4")
    with account_of(tool) as account_now:
        assert devices.newest_labels(account_now, org) == {device: None}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (" runner-07 ", "runner-07"),
        ("büro-07", "büro-07"),
        ("runner-07.example.org", None),
        ("runner 07", None),
        ("LocalHost", None),
        ("", None),
        (7, None),
    ],
)
def test_host_name(value: object, expected: str | None) -> None:
    assert devices.host_name(value) == expected


def test_proposed_label() -> None:
    assert devices.proposed_label("runner-07", "Mac mini M4") == "runner-07 · Mac mini M4"
    assert devices.proposed_label("runner-07", None) == "runner-07"
    assert devices.proposed_label(None, "Mac mini M4") == "Mac mini M4"
    assert devices.proposed_label(None, None) is None
    long = "x" * (devices.LABEL_MAX - 3)
    assert devices.proposed_label("runner-07", long) == long
    assert devices.proposed_label("runner-07", long, fallback=False) is None


def test_newest_labels_takes_the_newest_verified_profile_of_each_device(
    tool: Tool, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = {"kind": "device.profile", "ref": "d1"}
    settled = {
        1: Settled(1, profile, VERIFIED, header=profile, body={"label": "old"}),
        2: Settled(2, profile, VERIFIED, header=profile, body={"label": "new"}),
        3: Settled(3, {**profile, "ref": "d2"}, VERIFIED, header=profile, body={"label": "other's"}),
        4: Settled(4, {**profile, "ref": "d3"}, VERIFIED, header={**profile, "ref": "d3"}, body=None),
        5: Settled(5, {**profile, "ref": "d4"}, VERIFIED, header={**profile, "ref": "d4"}, body={"label": 7}),
        6: Settled(6, {"kind": "device.profile"}, VERIFIED),
    }
    # the pages in another order than their positions: the newest by position wins
    monkeypatch.setattr(devices, "scope_events", lambda *args: [2, 1, 3, 4, 5, 6])
    monkeypatch.setattr(devices, "settle", lambda account, org, item, ring: settled[item])
    monkeypatch.setattr(Account, "keys", lambda self, org: {})
    with account_of(tool) as account_now:
        assert devices.newest_labels(account_now, "org") == {"d1": "new", "d2": None, "d3": None, "d4": None}


def forge_last_event(hub: HubFake, org: str) -> None:
    """Breaks the ciphertext of the newest stored event of the org scope: it stays stored but no longer verifies."""
    stored: Any = hub.events[org][-1]
    stored["event"]["ct"] = stored["event"]["ct"][:-4] + "AAAA"


def test_list_never_names_a_device_with_an_unverifiable_label(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    device, _ = assign(tool, hub, hub.orgs[org].log.state.default_wg)
    assert tool.run("device", "rename", "--device", device, "--name", "Build machine")[1]["label"] == "Build machine"
    forge_last_event(hub, org)
    extra(hub).name_hints[device] = "Mac Studio M5 Ultra"
    listed = tool.run("device", "list", "--org", org)[1]["orgs"][0]
    assert ("named" in listed, listed["devices"][0]["label"]) == (False, None)
    with account_of(tool) as account_now:
        assert devices.labels(account_now, org) == {}
        assert devices.labelled(account_now, org) == frozenset({device})
    # a profile event whose header names no device: no device counts as unnamed
    hub.events[org][-1]["event"]["header"].pop("ref")
    assert "named" not in tool.run("device", "list", "--org", org)[1]["orgs"][0]
    with account_of(tool) as account_now:
        assert devices.labelled(account_now, org) is None


@pytest.mark.parametrize(
    "item",
    [
        None,
        {"event": None},
        {"event": {"header": {"kind": "task.meta", "ref": "x"}}},
        {"event": {"header": {}}},
        {"event": {"header": {"kind": "device.profile", "ref": ""}}},
    ],
)
def test_labelled_counts_nothing_as_unnamed_for_an_event_without_a_device(
    tool: Tool, account: User, monkeypatch: pytest.MonkeyPatch, item: object
) -> None:
    good = {"event": {"header": {"kind": "device.profile", "ref": "d1"}}}
    monkeypatch.setattr(devices, "scope_events", lambda *args: [good])
    with account_of(tool) as account_now:
        assert devices.labelled(account_now, "org") == frozenset({"d1"})
        monkeypatch.setattr(devices, "scope_events", lambda *args: [good, item])
        assert devices.labelled(account_now, "org") is None


@contextlib.contextmanager
def account_of(tool: Tool) -> Iterator[Account]:
    found = Account.open(Home.from_env(tool.env))
    try:
        yield found
    finally:
        found.close()


def test_list_names_only_as_an_admin_and_leaves_a_refused_write(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path
) -> None:
    org = team(tool)
    grant_platform_access(hub, org)
    device, _ = assign(tool, hub, hub.orgs[org].log.state.default_wg)
    extra(hub).name_hints[device] = "Mac Studio M5 Ultra"
    bob_tool, _ = join(hub, tool, org, tmp_path, "Bob")
    listed = bob_tool.run("device", "list", "--org", org)[1]["orgs"][0]
    assert ("named" in listed, listed["devices"][0]["label"]) == (False, None)
    hub.hooks[("POST", "/v1/events")] = lambda b, r: (200, {"results": []})
    listed = tool.run("device", "list", "--org", org)[1]["orgs"][0]
    assert ("named" in listed, listed["devices"][0]["label"]) == (False, None)
    del hub.hooks[("POST", "/v1/events")]
    assert tool.run("device", "list", "--org", org)[1]["orgs"][0]["named"] == [device]


def test_list_without_the_platform_root_key(tool: Tool, hub: HubFake, account: User) -> None:
    org = team(tool)
    state_file = tool.home / "state.json"
    state = json.loads(state_file.read_text())
    del state["platform_root_key"]
    state_file.write_text(json.dumps(state))
    assert tool.run("device", "list", "--org", org)[1]["orgs"] == [{"org_id": org, "devices": []}]


def test_rename_refusals(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    device, seq = assign(tool, hub, wg)
    for name in ("  ", "two\nlines", "x" * 101):
        assert tool.run("device", "rename", "--device", device, "--name", name)[1]["error"] == "invalid_argument"
    unknown = "01a1ee56-5e00-7242-9e24-f87629ad2977"
    assert tool.run("device", "rename", "--device", unknown, "--name", "x")[1]["error"] == "not_found"
    assert tool.run("device", "rename", "--device", unknown, "--name", "x", "--org", org)[1]["error"] == "not_found"
    hub.hooks[("POST", "/v1/events")] = lambda b, r: (200, {"results": []})
    assert tool.run("device", "rename", "--device", device, "--name", "x")[1]["reason"] == "response_invalid"
    del hub.hooks[("POST", "/v1/events")]
    # the same device in a team org with platform access: the org must be named; a member may not rename
    shared = team(tool)
    grant_platform_access(hub, shared)
    assign(tool, hub, hub.orgs[shared].log.state.default_wg, device, seq)
    assert tool.run("device", "rename", "--device", device, "--name", "x")[1]["reason"] == "org_ambiguous"
    bob_tool, _ = join(hub, tool, shared, tmp_path, "Bob")
    assert bob_tool.run("device", "rename", "--device", device, "--name", "x", "--org", shared)[1]["error"] == (
        "not_admin"
    )
    hub.wraps[:] = [w for w in hub.wraps if not (w["scope"] == ORG and w["recipient_id"] == account.id)]
    assert tool.run("device", "rename", "--device", device, "--name", "x", "--org", org)[1]["reason"] == "epoch_stale"


def test_unassign_rotates_and_the_credential_key_moves_on(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    assert tool.run("credentials", "set-api-key", stdin="sk-test-" + "k" * 20)[1]["stored"] is True
    device, _ = assign(tool, hub, wg)
    code, unassigned = tool.run("device", "unassign", "--wg", wg, "--device", device)
    assert code == 0, unassigned
    assert unassigned["rotated"] == [
        {"scope": ORG, "scope_id": org, "epoch": 2},
        {"scope": WG, "scope_id": wg, "epoch": 2},
    ]
    credentials = unassigned["credentials"]
    assert (credentials["status"], credentials["epoch"], credentials["records"], credentials["dropped"]) == (
        "rotated",
        2,
        1,
        [],
    )
    assert (credentials["recipients"], credentials["lost_devices"]) == (1, [device])
    # the device has no wrap of any new epoch: neither of the org and workgroup keys nor of CK_2
    assert not any(w["recipient_id"] == device and w["epoch"] == 2 for w in hub.wraps)
    assert {w["recipient_id"] for w in hub.wraps if w["scope"] == "cred" and w["epoch"] == 2} == {account.id}
    record = hub.credentials[(account.id, "anthropic_api_key")]
    assert (record["version"], record["record"]["header"]["epoch"]) == (2, 2)
    body = parse_json(open_credential(own_ck(hub, account, 2), record["record"], account.identity.sig_public()))
    assert body == {"key": "sk-test-" + "k" * 20}
    assert "k" * 20 not in json.dumps(unassigned)
    # done once
    assert tool.run("device", "unassign", "--wg", wg, "--device", device)[1]["changed"] is False
    assert tool.run("device", "unassign", "--wg", wg, "--device", "x")[1]["error"] == "invalid_argument"


def test_unassign_needs_an_admin(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    org = team(tool)
    grant_platform_access(hub, org)
    wg = hub.orgs[org].log.state.default_wg
    device, _ = assign(tool, hub, wg)
    bob_tool, _ = join(hub, tool, org, tmp_path, "Bob")
    assert bob_tool.run("device", "unassign", "--wg", wg, "--device", device)[1]["error"] == "not_admin"


def test_decertified_device_is_unassigned_by_org_rotate(tool: Tool, hub: HubFake, account: User) -> None:
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    device, _ = assign(tool, hub, wg)
    decertify(hub, device)
    code, rotated = tool.run("org", "rotate", "--org", org)
    assert code == 0, rotated
    assert (rotated["batches"], rotated["unassigned_devices"]) == (1, [device])
    assert [item["scope"] for item in rotated["rotated"]] == [ORG, WG]
    assert rotated["credentials"]["status"] == "rotated"
    assert not hub.orgs[org].log.state.assigned(device, wg)
    assert not any(w["recipient_id"] == device and w["epoch"] == 2 for w in hub.wraps)


def test_device_invite(tool: Tool, hub: HubFake, account: User) -> None:
    org = team(tool)
    wg = wg_create(tool, org)
    default = hub.orgs[org].log.state.default_wg
    code, invited = tool.run("device", "invite", "--org", org, "--wg", wg, "--wg", default)
    assert code == 0, invited
    assert invited["secret_fields"] == ["code", "enroll_command"]
    assert invited["enroll_command"] == f"agent-runner enroll --hub {hub.origin} --code {invited['code']}"
    assert invited["wgs"] == sorted([wg, default])
    assert all(invited["code"].encode() not in body for body in hub.bodies)
    found = hub.orgs[org].log.state.invites[invited["invite_id"]]
    assert (found.kind, dict(found.wgs)) == ("device", {wg: "device", default: "device"})
    package = invite_format.open_package(
        invite_format.invite_secrets(invite_format.parse_code(invited["code"])),
        hub.invites[invited["invite_id"]]["package_ct"],
    )
    keys = {(k["scope"], k["scope_id"]): b64u_decode(k["key"], 32) for k in package["keys"]}  # type: ignore[attr-defined]
    assert keys == {
        (ORG, org): hub.org_key(org, account),
        (WG, wg): hub.org_key(org, account, WG, wg),
        (WG, default): hub.org_key(org, account, WG, default),
    }
    assert package["wg_names"] == {wg: "Research", default: "Acme"}
    assert "device" in [i["kind"] for i in tool.run("org", "show", "--org", org)[1]["open_invites"]]


def test_device_invite_refusals(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    org = team(tool)
    wg = wg_create(tool, org)
    for argv in ((), ("--wg", "x"), ("--wg", wg, "--expires-hours", "0")):
        assert tool.run("device", "invite", "--org", org, *argv)[1]["error"] == "invalid_argument", argv
    bob_tool, _ = join(hub, tool, org, tmp_path, "Bob")
    assert bob_tool.run("device", "invite", "--org", org, "--wg", wg)[1]["error"] == "not_admin"
    hub.hooks[("POST", f"/v1/orgs/{org}/invites")] = lambda b, r: (200, {"invite_id": "x", "seq": 0})
    assert tool.run("device", "invite", "--org", org, "--wg", wg)[1]["reason"] == "response_invalid"
    del hub.hooks[("POST", f"/v1/orgs/{org}/invites")]

    def refused(*args: Any, **kwargs: Any) -> Any:
        raise CryptoError("log_rights")

    monkeypatch.setattr(devices, "build_batch", refused)
    assert tool.run("device", "invite", "--org", org, "--wg", wg)[1]["error"] == "not_admin"
    monkeypatch.undo()
    hub.wraps[:] = [w for w in hub.wraps if not (w["scope_id"] == wg and w["recipient_id"] == account.id)]
    assert tool.run("device", "invite", "--org", org, "--wg", wg)[1]["reason"] == "epoch_stale"
    tool.run("wg", "archive", "--wg", wg)
    assert tool.run("device", "invite", "--org", org, "--wg", wg)[1]["error"] == "invalid_argument"
