"""`agent-platform device retire` and the retired devices of `device list` (ADR-1006 C1, C2, C6, C10, ADR-5845): a
device is retired through `POST /v1/platform/devices/{device}/retire`, online or offline; the arguments are checked
before the hub is asked, the hub's switch `features.device_retirement` of `GET /v1/config` before the route is, the
hub's refusals are passed on, an answer that does not fit the contract is not taken, and the result counts the sessions
and VMs the retirement ended and names what a key holder still owes (`next`). The device list leaves a retired device
out and shows an admin the owed removal of a retired org device."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_platform import deviceretire
from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.membership import extra
from .hubfake import HubFake, User
from .teams import assign, grant_platform_access, join, private_org, team
from .test_resource_choice import org_device

REASON = "Mac mini in office 2 is broken for good"
AT = "2026-12-12T10:15:30.123Z"
NO_BREAK_SPACE = chr(0xA0)
FIXTURES = Path(__file__).parents[3] / "contracts/fixtures/api"
"""The contract's fixtures (`platform-device-retire.response`, `org-devices.response`) the hub's tests produce."""


def fixtures(name: str, kind: str) -> list[Path]:
    found = sorted((FIXTURES / name / kind).glob("*.json"))
    assert found, (name, kind)
    return found


@pytest.fixture(autouse=True)
def switched_on(hub: HubFake) -> None:
    """A hub with the retirement on, set by the test (a test that needs it off sets its own `features`)."""
    hub.features = {"work_management": True, "device_retirement": True}


def path(device: str) -> str:
    return f"/v1/platform/devices/{device}/retire"


def route(device: str) -> tuple[str, str]:
    return ("POST", path(device))


def mark(by: str, reason: str = REASON) -> dict[str, str]:
    return {"at": AT, "by": by, "reason": reason}


def org_answer(device: str, by: str, org: str, *, changed: bool = True, owed: bool = True) -> dict[str, Any]:
    return {
        "device_id": device,
        "changed": changed,
        "retired": mark(by),
        "kind": "org",
        "owner_org": org,
        "owed": {"platform_decertify": False, "org_removal": [org] if owed else []},
        "sessions": 3 if changed else 0,
        "vms": 2 if changed else 0,
    }


def platform_answer(device: str, by: str, *, owed: bool = True) -> dict[str, Any]:
    return {
        "device_id": device,
        "changed": True,
        "retired": mark(by),
        "kind": "platform",
        "owner_org": None,
        "owed": {"platform_decertify": owed, "org_removal": []},
        "sessions": 0,
        "vms": 0,
    }


def answering(status: int, answer: Any, sent: list[Any] | None = None) -> Callable[[Any, Any], tuple[int, Any]]:
    """A hook of the fake hub that answers `status` with `answer` and keeps each body it got."""

    def hook(body: Any, request: Any) -> tuple[int, Any]:
        if sent is not None:
            sent.append(body)
        return status, answer

    return hook


def retire_requests(hub: HubFake) -> list[Any]:
    return [request for request in hub.requests if request.path.startswith("/v1/platform/devices/")]


def retire(tool: Tool, device: str, reason: str = REASON) -> dict[str, Any]:
    return tool.run("device", "retire", "--device", device, "--reason", reason)[1]


# --- device retire ---


def test_retire_an_org_device_names_the_removal_its_admins_owe(tool: Tool, hub: HubFake, account: User) -> None:
    device, org = uuid7(), uuid7()
    sent: list[Any] = []
    hub.hooks[route(device)] = answering(200, org_answer(device, account.id, org), sent)
    code, shown = tool.run("device", "retire", "--device", device, "--reason", REASON)
    assert code == 0, shown
    assert sent == [{"reason": REASON, "confirm": device}]
    assert shown == {
        "ok": True,
        **org_answer(device, account.id, org),
        "next": [f"agent-platform member remove --org {org} --user {device}"],
    }
    # a repeat: retired before, nothing owed any more (an admin removed it meanwhile)
    hub.hooks[route(device)] = answering(200, org_answer(device, account.id, org, changed=False, owed=False))
    shown = retire(tool, device)
    assert (shown["changed"], shown["owed"], shown["next"]) == (
        False,
        {"platform_decertify": False, "org_removal": []},
        [],
    )


def test_retire_a_platform_device_names_the_roots_decertification(tool: Tool, hub: HubFake, account: User) -> None:
    device = uuid7()
    hub.hooks[route(device)] = answering(200, platform_answer(device, account.id))
    shown = retire(tool, device)
    assert (shown["kind"], shown["owner_org"]) == ("platform", None)
    assert shown["next"] == [f"agent-hub platform decertify --key-file <key> --hub {hub.origin} --device {device}"]
    # decertified already: nothing is owed
    hub.hooks[route(device)] = answering(200, platform_answer(device, account.id, owed=False))
    assert retire(tool, device)["next"] == []


def test_arguments_are_checked_before_the_hub(tool: Tool, hub: HubFake, account: User) -> None:
    device = uuid7()
    configs = len([request for request in hub.requests if request.path == "/v1/config"])
    for bad_device, reason, why in (
        ("not-a-uuid", REASON, "device"),
        (device.upper(), REASON, "device"),
        (device, "", "reason"),
        (device, "   ", "reason"),
        (device, "x" * 201, "reason"),
        (device, "two\nlines", "reason"),
        (device, "tab\tseparated", "reason"),
        (device, "del\x7f", "reason"),
    ):
        shown = retire(tool, bad_device, reason)
        assert (shown["error"], shown["reason"]) == ("invalid_argument", why), (bad_device, reason)
    assert not retire_requests(hub)
    assert len([request for request in hub.requests if request.path == "/v1/config"]) == configs  # not the switch
    # the hub's rule: these reach the hub
    org = uuid7()
    hub.hooks[route(device)] = answering(200, org_answer(device, account.id, org))
    reached = ("ä" * 200, " broken ", NO_BREAK_SPACE)
    for reason in reached:
        assert retire(tool, device, reason)["ok"] is True, reason
    sent = [json.loads(request.raw) for request in retire_requests(hub)]
    assert sent == [{"reason": reason, "confirm": device} for reason in reached]


@pytest.mark.parametrize("features", [None, {}, {"device_retirement": False}, {"device_retirement": "true"}, []])
def test_switched_off_sends_nothing(tool: Tool, hub: HubFake, account: User, features: Any) -> None:
    device = uuid7()
    hub.features = features
    hub.hooks[route(device)] = answering(200, org_answer(device, account.id, uuid7()))
    shown = retire(tool, device)
    assert (shown["error"], shown["reason"]) == ("hub_refused", "device_retirement_off")
    assert "device pause" in shown["next"]
    assert not retire_requests(hub)
    hub.features = {"device_retirement": True}
    assert retire(tool, device)["ok"] is True


def test_the_switch_is_read_from_the_config(tool: Tool, hub: HubFake, account: User) -> None:
    hub.features = {"work_management": True, "device_retirement": True}
    hub.hooks[("GET", "/v1/config")] = answering(200, {"features": "on"})
    device = uuid7()
    assert retire(tool, device)["reason"] == "device_retirement_off"
    hub.hooks[("GET", "/v1/config")] = answering(503, {"error": "unavailable"})
    shown = retire(tool, device)
    assert (shown["error"], shown["hub_error"]) == ("hub_refused", "unavailable")  # a failure stays what it is
    assert not retire_requests(hub)


@pytest.mark.parametrize(
    "refusal",
    [
        (400, "request_invalid", {"pointers": ["/confirm"]}),
        (403, "forbidden", None),
        (404, "not_found", None),
        (409, "conflict", {"reason": "something_else"}),
        (409, "conflict", None),
    ],
)
def test_the_hubs_refusals_are_passed_on(tool: Tool, hub: HubFake, account: User, refusal: Any) -> None:
    status, error, detail = refusal
    device = uuid7()
    hub.features = {"device_retirement": True}
    answer = {"error": error, **({} if detail is None else {"detail": detail})}
    hub.hooks[route(device)] = answering(status, answer)
    shown = retire(tool, device)
    assert (shown["error"], shown["hub_error"], shown["status"]) == ("hub_refused", error, status)
    assert "reason" not in shown


def test_an_older_hub_sends_no_counts(tool: Tool, hub: HubFake, account: User) -> None:
    """A hub from before ADR-5845: the counts are unknown, not 0."""
    device = uuid7()
    answer = org_answer(device, account.id, uuid7())
    del answer["sessions"], answer["vms"]
    hub.hooks[route(device)] = answering(200, answer)
    shown = retire(tool, device)
    assert (shown["ok"], shown["sessions"], shown["vms"]) == (True, None, None)


def test_a_network_error_stays_what_it_is(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    device = uuid7()
    hub.features = {"device_retirement": True}
    real = Account.call

    def lost(self: Account, method: str, where: str, body: object | None = None) -> dict[str, Any]:
        if where == path(device):
            raise PlatformError("hub_unreachable")
        return real(self, method, where, body)

    monkeypatch.setattr(Account, "call", lost)
    assert retire(tool, device)["error"] == "hub_unreachable"


def wrong_answers(device: str, by: str, org: str) -> list[tuple[str, dict[str, Any]]]:
    good = org_answer(device, by, org)
    owed = good["owed"]
    platform = platform_answer(device, by)
    return [
        ("another device", {**good, "device_id": uuid7()}),
        ("no flag", {**good, "changed": "yes"}),
        ("no mark", {**good, "retired": None}),
        ("mark not an object", {**good, "retired": "yes"}),
        ("mark with a further key", {**good, "retired": {**mark(by), "x": 1}}),
        ("mark without a time", {**good, "retired": {"by": by, "reason": REASON}}),
        ("time not text", {**good, "retired": {**mark(by), "at": 1}}),
        ("operator not text", {**good, "retired": {**mark(by), "by": 7}}),
        ("operator no UUIDv7", {**good, "retired": {**mark(by), "by": "not-a-uuid"}}),
        ("reason not text", {**good, "retired": {**mark(by), "reason": None}}),
        ("unknown kind", {**good, "kind": "cloud"}),
        ("no owed", {**good, "owed": None}),
        ("decertify not a flag", {**good, "owed": {**owed, "platform_decertify": None}}),
        ("removal not a list", {**good, "owed": {**owed, "org_removal": org}}),
        ("org device without owner", {**good, "owner_org": None}),
        ("org device owner no UUIDv7", {**good, "owner_org": "acme"}),
        ("org device owes a decertification", {**good, "owed": {**owed, "platform_decertify": True}}),
        ("org device owed in another org", {**good, "owed": {**owed, "org_removal": [uuid7()]}}),
        ("org device owed twice", {**good, "owed": {**owed, "org_removal": [org, org]}}),
        ("sessions below 0", {**good, "sessions": -1}),
        ("sessions null", {**good, "sessions": None}),
        ("sessions a flag", {**good, "sessions": True}),
        ("VMs not whole", {**good, "vms": 1.5}),
        ("platform device with an owner", {**platform, "owner_org": org}),
        ("platform device owes a removal", {**platform, "owed": {"platform_decertify": True, "org_removal": [org]}}),
    ]


def test_answers_out_of_the_contract_are_not_taken(tool: Tool, hub: HubFake, account: User) -> None:
    device, org = uuid7(), uuid7()
    hub.features = {"device_retirement": True}
    for why, wrong in wrong_answers(device, account.id, org):
        hub.hooks[route(device)] = answering(200, wrong)
        shown = retire(tool, device)
        assert (shown["error"], shown["reason"]) == ("hub_refused", "response_invalid"), why


def test_the_contracts_fixtures(tool: Tool, hub: HubFake, account: User) -> None:
    """Every valid answer of `contracts/fixtures/api/platform-device-retire.response` is taken as it is, every invalid
    one is not."""
    for valid in fixtures("platform-device-retire.response", "valid"):
        answer = json.loads(valid.read_text())
        device = answer["device_id"]
        hub.hooks[route(device)] = answering(200, answer)
        shown = retire(tool, device)
        assert shown["ok"] is True, (valid.name, shown)
        assert {key: shown[key] for key in answer} == answer, valid.name
        assert len(shown["next"]) == answer["owed"]["platform_decertify"] + len(answer["owed"]["org_removal"])
    for invalid in fixtures("platform-device-retire.response", "invalid"):
        answer = json.loads(invalid.read_text())
        hub.hooks[route(answer["device_id"])] = answering(200, answer)
        assert retire(tool, answer["device_id"])["reason"] == "response_invalid", invalid.name


def test_the_command_is_found_and_documented(tool: Tool) -> None:
    code, found = tool.run("search", "gerät", "stilllegen")
    assert code == 0, found
    assert any(hit["command"] == "device retire" for hit in found["results"]), found
    assert deviceretire.remove_command("o", "d") == "agent-platform member remove --org o --user d"


# --- device list ---


def retired_rows(hub: HubFake, org: str, marks: dict[str, Any]) -> None:
    """The hub's org device list with `retired` set per device (`marks`), every other row `retired: null`."""

    def hook(body: Any, request: Any) -> tuple[int, Any]:
        status, answer = hub.route(request, body)
        rows = [{**row, "retired": marks.get(row["device_id"])} for row in answer["devices"]]
        return status, {**answer, "devices": rows}

    hub.hooks[("GET", f"/v1/orgs/{org}/devices")] = hook


def test_list_leaves_retired_devices_out_and_names_the_owed_removal(
    tool: Tool, hub: HubFake, account: User, tmp_path: Any
) -> None:
    org = team(tool)
    grant_platform_access(hub, org)
    wg = hub.orgs[org].log.state.default_wg
    kept = org_device(hub, org, account, [wg])
    retired = org_device(hub, org, account, [wg])
    platform, _seq = assign(tool, hub, wg)
    retired_rows(hub, org, {retired: mark(account.id), platform: mark(account.id, "gone")})
    listed = tool.run("device", "list", "--org", org)[1]["orgs"][0]
    assert [row["device_id"] for row in listed["devices"]] == [kept]
    assert "retired" not in listed["devices"][0]["hub"]
    # only the org device: the root's decertification takes a platform device out of the log by itself
    assert listed["retired"] == [
        {
            "device_id": retired,
            "retired": mark(account.id),
            "next": f"agent-platform member remove --org {org} --user {retired}",
        }
    ]
    # the command of `next` takes it out of the log, and then it is gone from the list
    removed = tool.run("member", "remove", "--org", org, "--user", retired)[1]
    assert removed["ok"] is True, removed
    again = tool.run("device", "list", "--org", org)[1]["orgs"][0]
    assert ([row["device_id"] for row in again["devices"]], "retired" in again) == ([kept], False)
    # a member who is no admin sees the device left out, but no owed removal
    second = org_device(hub, org, account, [wg])
    retired_rows(hub, org, {second: mark(account.id)})
    bob_tool, _ = join(hub, tool, org, tmp_path, "Bob")
    bobs = bob_tool.run("device", "list", "--org", org)[1]["orgs"][0]
    assert (sorted(row["device_id"] for row in bobs["devices"]), "retired" in bobs) == (sorted([kept, platform]), False)
    assert tool.run("device", "list", "--org", org)[1]["orgs"][0]["retired"][0]["device_id"] == second


def test_list_of_a_hub_before_the_retirement(tool: Tool, hub: HubFake, account: User) -> None:
    """A row without `retired` (a hub from before ADR-1006) is a device that is not retired."""
    org = private_org(hub, account)
    device, _seq = assign(tool, hub, hub.orgs[org].log.state.default_wg)
    listed = tool.run("device", "list", "--org", org)[1]["orgs"][0]
    assert ([row["device_id"] for row in listed["devices"]], "retired" in listed) == ([device], False)


@pytest.mark.parametrize(
    "wrong",
    [
        "yes",
        {"at": AT, "by": "x"},
        {"at": AT, "by": "x", "reason": REASON, "more": 1},
        {"at": AT, "by": 1, "reason": REASON},
        {"at": None, "by": "x", "reason": REASON},
        {"at": AT, "by": "x", "reason": 3},
    ],
)
def test_list_does_not_take_a_malformed_mark(tool: Tool, hub: HubFake, account: User, wrong: Any) -> None:
    org = private_org(hub, account)
    device, _seq = assign(tool, hub, hub.orgs[org].log.state.default_wg)
    extra(hub).hub_devices.append({"device_id": "unknown-to-the-log", "retired": wrong})
    assert tool.run("device", "list", "--org", org)[1]["reason"] == "response_invalid"
    extra(hub).hub_devices[-1]["retired"] = None
    assert [row["device_id"] for row in tool.run("device", "list", "--org", org)[1]["orgs"][0]["devices"]] == [device]


def test_org_show_leaves_retired_devices_out(tool: Tool, hub: HubFake, account: User) -> None:
    """`org show` counts no retired device: neither among its members nor among a workgroup's devices nor among the
    devices of the whole organization, although the verified log still names them (C6); `wg list` shows the same
    workgroups. A mark only ever hides a device: a hub row that marks a user hides nobody."""
    org = team(tool)
    wg = hub.orgs[org].log.state.default_wg
    kept, retired = org_device(hub, org, account, [wg]), org_device(hub, org, account, [wg])
    whole = org_device(hub, org, account, [])
    assert tool.run("device", "assign", "--org", org, "--device", whole)[1]["ok"] is True
    extra(hub).hub_devices.append({"device_id": account.id})  # a row naming the admin, marked below

    def shown() -> tuple[list[str], list[str], list[str]]:
        document = tool.run("org", "show", "--org", org)[1]
        (default,) = [item for item in document["workgroups"] if item["wg_id"] == wg]
        assert tool.run("wg", "list", "--org", org)[1]["workgroups"] == document["workgroups"]
        members = sorted(item["principal_id"] for item in document["members"])
        return default["devices"], document["org_devices"], members

    everyone = sorted([account.id, kept, retired, whole])
    assert shown() == (sorted([kept, retired, whole]), [whole], everyone)  # the org's device reaches every workgroup
    retired_rows(hub, org, {retired: mark(account.id), whole: mark(account.id), account.id: mark(account.id)})
    assert shown() == ([kept], [], sorted([account.id, kept]))
    retired_rows(hub, org, {})
    assert shown() == (sorted([kept, retired, whole]), [whole], everyone)
    hub.hooks[("GET", f"/v1/orgs/{org}/devices")] = answering(200, {"devices": [{"device_id": kept, "retired": 1}]})
    assert tool.run("org", "show", "--org", org)[1]["reason"] == "response_invalid"


def test_a_retired_device_counts_as_none_for_the_first_task(tool: Tool, hub: HubFake, account: User) -> None:
    """Rule E-05 (`tasks.ensure_device`): a workgroup whose only assigned device is retired gets a device assigned
    before an admin's task, as one without any; one that still has a device that is not retired gets none."""
    org = private_org(hub, account)
    wg = hub.orgs[org].log.state.default_wg
    first, seq = hub.certify_device()
    hub.candidates[wg] = [{"device_id": first, "platform_seq": seq}]
    assert tool.run("task", "create", "--wg", wg, "--text", "One")[1]["assigned_device"] == first
    # a usable device is assigned: a further candidate is not taken
    spare, spare_seq = hub.certify_device()
    hub.candidates[wg] = [{"device_id": spare, "platform_seq": spare_seq}]
    assert tool.run("task", "create", "--wg", wg, "--text", "Two")[1]["assigned_device"] is None
    assert not hub.orgs[org].log.state.assigned(spare, wg)
    retired_rows(hub, org, {first: mark(account.id)})
    created = tool.run("task", "create", "--wg", wg, "--text", "Three")[1]
    assert created.get("assigned_device") == spare, created
    assert hub.orgs[org].log.state.assigned(spare, wg)
    # the retired one is still assigned in the log, the new one is not retired: a further candidate is not taken
    third, seq = hub.certify_device()
    hub.candidates[wg] = [{"device_id": third, "platform_seq": seq}]
    assert tool.run("task", "create", "--wg", wg, "--text", "Four")[1]["assigned_device"] is None
    assert not hub.orgs[org].log.state.assigned(third, wg)


def test_a_member_who_is_no_admin_assigns_nothing(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    """Only an admin's task assigns a device (E-05); a writer's task in a workgroup without a device waits."""
    org = team(tool)
    grant_platform_access(hub, org)
    wg = hub.orgs[org].log.state.default_wg
    device, seq = hub.certify_device()
    hub.candidates[wg] = [{"device_id": device, "platform_seq": seq}]
    bob_tool, _ = join(hub, tool, org, tmp_path, "Bob", "--wg", f"{wg}:write")
    created = bob_tool.run("task", "create", "--wg", wg, "--text", "Wait")[1]
    assert (created["ok"], created["assigned_device"]) == (True, None), created
    assert not hub.orgs[org].log.state.assigned(device, wg)


def test_list_of_the_contracts_fixtures(tool: Tool, hub: HubFake, account: User) -> None:
    """The rows of `contracts/fixtures/api/org-devices.response` with a retirement, as the hub serves them, under the
    IDs of devices of this org's log: the valid one leaves its retired org device out and names it for the admin, the
    one whose mark has no reason is not taken."""
    org = team(tool)
    wg = hub.orgs[org].log.state.default_wg
    retired, kept = org_device(hub, org, account, [wg]), org_device(hub, org, account, [wg])
    served = json.loads((FIXTURES / "org-devices.response/valid/retired.json").read_text())["devices"]
    rows = [{**served[0], "device_id": retired}, {**served[1], "device_id": kept}]
    hub.hooks[("GET", f"/v1/orgs/{org}/devices")] = lambda b, r: (200, {"devices": rows})
    listed = tool.run("device", "list", "--org", org)[1]["orgs"][0]
    assert [row["device_id"] for row in listed["devices"]] == [kept]
    assert listed["retired"] == [
        {"device_id": retired, "retired": served[0]["retired"], "next": deviceretire.remove_command(org, retired)}
    ]
    invalid = json.loads((FIXTURES / "org-devices.response/invalid/retired-without-reason.json").read_text())
    broken = [{**invalid["devices"][0], "device_id": retired}]
    hub.hooks[("GET", f"/v1/orgs/{org}/devices")] = lambda b, r: (200, {"devices": broken})
    assert tool.run("device", "list", "--org", org)[1]["reason"] == "response_invalid"
