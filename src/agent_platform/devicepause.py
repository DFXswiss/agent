"""`agent-platform device pause|resume`: a platform operator closes a device for new sessions or opens it again
(`PUT /v1/platform/devices/{device}/pause`, 03-api.md section 4.11, ADR-075 addendum 11; twin of nothing in
the web - the command line is the operator's way, the platform overview `platform fleet` shows the result).

- `device pause --device <id> --reason <text>`: the device takes no new session from then on (a new task, a follow-up
  after a stop, the next attempt after a refusal, a move after a device failure); what runs on it goes on. The reason
  is one line of 1-200 characters without control characters and not only spaces (U+0020), the rule of the hub,
  checked here before the hub is asked; the overview shows it beside the device.
- `device resume --device <id>`: the device takes new sessions again.

Only a user with the platform role `operator` is served (the hub answers anyone else `forbidden`). Both are
idempotent: the answer says with `changed` whether this call changed the device, and `pause` is its state afterwards
(null while open; a device closed already keeps its time, operator and reason).
"""

from __future__ import annotations

from typing import Any

from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import is_uuid7

REASON_MAX = 200
"""Characters of a reason (the hub's limit, `agent_hub.platform.pause.REASON_MAX`)."""


def reason_ok(reason: str) -> bool:
    """The hub's rule of a reason (`common.json#/$defs/placement_pause_reason`, also the retirement's, ADR-1006 C2):
    1-200 characters, no control character, and at least one that is not the space U+0020 (other Unicode spaces count
    as characters, as at the hub)."""
    return (
        0 < len(reason) <= REASON_MAX
        and any(c != " " for c in reason)
        and all(ord(c) >= 0x20 and ord(c) != 0x7F for c in reason)
    )


def set_pause(account: Account, device: str, reason: str | None) -> dict[str, Any]:
    """Close the device (`reason` given) or open it (`reason` None); the hub's answer, checked."""
    if not is_uuid7(device):
        raise PlatformError("invalid_argument", reason="device")
    if reason is not None and not reason_ok(reason):
        raise PlatformError("invalid_argument", reason="reason")
    body: dict[str, Any] = {"paused": True, "reason": reason} if reason is not None else {"paused": False}
    answer = account.call("PUT", f"/v1/platform/devices/{device}/pause", body)
    pause = answer.get("pause")
    if (
        answer.get("device_id") != device
        or not isinstance(answer.get("changed"), bool)
        or (pause is None) == (reason is not None)
        or not (pause is None or isinstance(pause, dict))
    ):
        raise unverified("response_invalid")
    return {"device_id": device, "changed": answer["changed"], "pause": pause}


def _pause(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return set_pause(account, args.device, args.reason)


def _resume(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return set_pause(account, args.device, None)


def register(tree: Tree) -> None:
    group = tree.group("device", "execution devices")
    sub = tree.command(
        group,
        "pause",
        _pause,
        "close a device for new sessions; what runs on it goes on (platform operators)",
        example='agent-platform device pause --device <device_id> --reason "hardware maintenance"',
        words="gerät pausieren schliessen sperren keine neuen sessions wartung drain cordon close maintenance",
        then="agent-platform platform fleet",
    )
    sub.add_argument("--device", required=True, help="the device ID (`platform fleet`)")
    sub.add_argument("--reason", required=True, help="why, one line of at most 200 characters")
    sub = tree.command(
        group,
        "resume",
        _resume,
        "open a closed device for new sessions again (platform operators)",
        example="agent-platform device resume --device <device_id>",
        words="gerät fortsetzen öffnen freigeben wieder neue sessions uncordon open reopen",
        then="agent-platform platform fleet",
    )
    sub.add_argument("--device", required=True, help="the device ID (`platform fleet`)")
