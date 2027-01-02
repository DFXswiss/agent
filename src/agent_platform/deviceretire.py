"""`agent-platform device retire`: a platform operator, or an admin of the organization that owns the device, retires a
device for good, online or offline (`POST /v1/platform/devices/{device}/retire`, ADR-1006, ADR-5845, feature
`device_retirement`; the web's twin is the confirmed action at the end of `/platform/fleet/:device`).

- `device retire --device <id> --reason <text>`: the hub marks the device retired for good (it stays as a row, E-66),
  refuses its key from then on, ends its connection and its sessions, marks its VMs deleted, fails its open device
  requests, revokes its DFX key and audits `device.retire`. The device is not asked and takes no step. The hub decides
  who may (`403 forbidden`). The device ID and the reason are checked before the hub is asked (`invalid_argument`,
  reasons `device` and `reason`; the reason rule of the pause, `devicepause.reason_ok`). The command asks no question
  of its own (E-11): the user's call is the order, and the body repeats the device as `confirm`.
- The feature is the hub's switch (ADR-906 section 11): `features.device_retirement` of `GET /v1/config` is read
  first, and while it is not true the command ends as `hub_refused`, `reason` `device_retirement_off`, before the
  route is asked.
- The answer is idempotent by its effect (`changed` false: retired before, the first user, time and reason stay),
  counts the sessions and VMs the retirement ended (`sessions`, `vms`; null from a hub that does not send them yet)
  and names what only a key holder can still do (`owed`); the result adds `next`, the commands for them: the platform
  root's `agent-hub platform decertify` for a platform device the platform log still certifies, and for each
  organization of `owed.org_removal` the `member remove` an admin of that organization runs.
"""

from __future__ import annotations

from typing import Any

from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.devicepause import reason_ok
from agent_platform.errors import PlatformError
from agent_platform.hub import segment
from agent_runner.crypto.ids import is_uuid7

FEATURE = "device_retirement"
CONFIG = "/v1/config"
SWITCHED_OFF = "device_retirement_off"
KINDS = ("platform", "org")
COUNTS = ("sessions", "vms")


def enabled(account: Account) -> bool:
    """Whether the hub has the retirement switched on: `features.device_retirement` of its signed `GET /v1/config` is
    true. Anything else - false, no `features` (a hub from before the switch), another value - is off; a failure of the
    request stays what it is (an unreachable hub is not a switched-off one)."""
    features = account.call("GET", CONFIG).get("features")
    return isinstance(features, dict) and features.get(FEATURE) is True


def remove_command(org: str, device: str) -> str:
    """What an admin of `org` runs to remove a retired org device from the membership log (with the rotation it
    owes)."""
    return f"agent-platform member remove --org {org} --user {device}"


def decertify_command(origin: str, device: str) -> str:
    """What the platform root runs to decertify a retired platform device (runbooks/device-certification.md)."""
    return f"agent-hub platform decertify --key-file <key> --hub {origin} --device {device}"


def retirement(row: dict[str, Any]) -> dict[str, str] | None:
    """The hub's retirement mark of a row of `GET /v1/orgs/{org}/devices` (ADR-1006 C6,
    `common.json#/$defs/device_retirement`): `{at, by, reason}`, or None for a device that is not retired
    (`retired: null`, or no field: a hub from before the retirement). A mark of another form does not verify
    (`response_invalid`)."""
    mark = row.get("retired")
    if mark is None:
        return None
    if not (
        isinstance(mark, dict)
        and set(mark) == {"at", "by", "reason"}
        and all(isinstance(mark[key], str) for key in ("at", "by", "reason"))
    ):
        raise unverified("response_invalid")
    return {"at": mark["at"], "by": mark["by"], "reason": mark["reason"]}


def org_rows(account: Account, org: str) -> list[dict[str, Any]]:
    """The rows of the hub's org device list (`GET /v1/orgs/{org}/devices`), each an object with a `device_id`."""
    rows = account.call("GET", f"/v1/orgs/{segment(org)}/devices").get("devices")
    if not isinstance(rows, list) or not all(isinstance(row, dict) and "device_id" in row for row in rows):
        raise unverified("response_invalid")
    return rows


def retired_devices(account: Account, org: str) -> frozenset[str]:
    """The devices of the org whose hub row carries a retirement mark: in no list, count or choice of a client (C6),
    although the verified log still names them until an admin removes them."""
    return frozenset(str(row["device_id"]) for row in org_rows(account, org) if retirement(row) is not None)


def _retirement(value: object) -> bool:
    """`common.json#/$defs/device_retirement`: `{at, by, reason}` with the ID of the user who retired it as `by`."""
    return (
        isinstance(value, dict)
        and set(value) == {"at", "by", "reason"}
        and isinstance(value["at"], str)
        and isinstance(value["by"], str)
        and is_uuid7(value["by"])
        and isinstance(value["reason"], str)
    )


def _counts(answer: dict[str, Any]) -> bool:
    """Each count the answer has is a whole number from 0 on (`common.json#/$defs/count`); an older hub sends none."""
    return all(type(answer[key]) is int and answer[key] >= 0 for key in COUNTS if key in answer)


def _valid(answer: dict[str, Any], device: str) -> bool:
    kind = answer.get("kind")
    owner = answer.get("owner_org")
    owed = answer.get("owed")
    if not (
        answer.get("device_id") == device
        and isinstance(answer.get("changed"), bool)
        and _retirement(answer.get("retired"))
        and kind in KINDS
        and _counts(answer)
        and isinstance(owed, dict)
        and isinstance(owed.get("platform_decertify"), bool)
        and isinstance(owed.get("org_removal"), list)
    ):
        return False
    removal = owed["org_removal"]
    if kind == "platform":
        # a platform device has no owner org, and its decertification makes every org's admins unassign it
        return owner is None and removal == []
    # an org device: no platform log entry, and only its own org can owe its removal
    return (
        isinstance(owner, str) and is_uuid7(owner) and owed["platform_decertify"] is False and removal in ([], [owner])
    )


def retire(account: Account, device: str, reason: str) -> dict[str, Any]:
    """Retire the device; the hub's answer, checked, with `next`."""
    if not is_uuid7(device):
        raise PlatformError("invalid_argument", reason="device")
    if not reason_ok(reason):
        raise PlatformError("invalid_argument", reason="reason")
    if not enabled(account):
        raise PlatformError("hub_refused", reason=SWITCHED_OFF)
    answer = account.call("POST", f"/v1/platform/devices/{device}/retire", {"reason": reason, "confirm": device})
    if not _valid(answer, device):
        raise unverified("response_invalid")
    owed = answer["owed"]
    steps = [decertify_command(account.origin, device)] if owed["platform_decertify"] else []
    steps += [remove_command(org, device) for org in owed["org_removal"]]
    return {
        "device_id": device,
        "changed": answer["changed"],
        "retired": answer["retired"],
        "kind": answer["kind"],
        "owner_org": answer["owner_org"],
        "owed": {"platform_decertify": owed["platform_decertify"], "org_removal": list(owed["org_removal"])},
        **{key: answer.get(key) for key in COUNTS},
        "next": steps,
    }


def _retire(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return retire(account, args.device, args.reason)


def register(tree: Tree) -> None:
    group = tree.group("device", "execution devices")
    sub = tree.command(
        group,
        "retire",
        _retire,
        "retire a device for good, online or offline (platform operators; an org's admins for its own devices)",
        example='agent-platform device retire --device <device_id> --reason "Mac mini broken for good"',
        words="gerät stilllegen ausmustern entfernen endgültig kaputt defekt retire decommission dead broken gone",
        then="agent-platform platform fleet",
    )
    sub.add_argument("--device", required=True, help="the device ID (`platform fleet`, `device list`)")
    sub.add_argument("--reason", required=True, help="why, one line of at most 200 characters")
