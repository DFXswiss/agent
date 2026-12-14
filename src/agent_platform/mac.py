"""The dedicated Macs of a session (17-dedicated-mac.md sections 8 and 9, ADR-325; twin of `web/src/core/mac/state.ts`
and the chat item `mac.state`).

- `parse_state`: a decrypted `mac.state` body checked against `contracts/events/objects.json` (every field required, no
  other field); anything else is None and counted as `invalid`;
- `mac_runtime`: per dedicated Mac the `runtime_ms` of its `released` event, else `now - started_at` while it is
  assigned (a wait that ended without a box costs nothing);
- `session mac --session`: the current state of each dedicated Mac of the session (`waiting` with its place and reason,
  `assigned` with box, model, chip and `until`, `released` with its reason), newest first, and the runtime of the
  session's and of the task's Macs. The events are the task's `mac.state` events of the workgroup scope, opened and
  verified like the chat. There is no release command: only the session requests or releases its Mac.
- `mac restore --device --box`: the device request `mac.restore` (the emergency path, ADR-325 section 6b); the device
  answers `done` with the box's state (`erasing`, or `failed` with the reason) or `failed` (`forbidden` for anyone
  who is not an operator of the device's dedicated Macs).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, cast

from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.devicereq import choose_device, finish, submit, wait
from agent_platform.eventio import open_all, pull
from agent_platform.orgs import find_org
from agent_platform.sessions import session_row
from agent_platform.weblinks import task_url
from agent_platform.workvm import (
    _COUNT,
    Check,
    _integer,
    _matches,
    _ms,
    _nullable,
    _one_of,
    _pattern,
    _time,
    now_ms,
)
from agent_runner.crypto.log.state import WG

STATE_KIND = "mac.state"
RESTORE_KIND = "mac.restore"
STATES = ("waiting", "assigned", "released")
REASONS = (
    "all_assigned",
    "erasing",
    "no_stock",
    "released",
    "idle",
    "expired",
    "session_ended",
    "task_closed",
    "credit_exhausted",
    "failed",
    "timeout",
)


def _purpose(value: object) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 500


def _name(value: object) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 64


STATE_SHAPE: Mapping[str, Check] = {
    "mac_id": _pattern(r"mac-[0-9a-f]{8}"),
    "state": _one_of(*STATES),
    "scope": _one_of("task", "session"),
    "purpose": _purpose,
    "box": _nullable(_pattern(r"[a-z][a-z0-9-]{0,31}")),
    "model": _nullable(_name),
    "chip": _nullable(_name),
    "position": _nullable(_integer(1, 100_000)),
    "reason": _nullable(_one_of(*REASONS)),
    "until": _nullable(_time),
    "started_at": _time,
    "ended_at": _nullable(_time),
    "runtime_ms": _COUNT,
}


def parse_state(body: object) -> dict[str, Any] | None:
    """A `mac.state` body, or None when it does not follow the contract."""
    return cast(dict[str, Any], body) if _matches(body, STATE_SHAPE) else None


def current(states: Iterable[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """Per dedicated Mac its latest state (`released` stays: nothing follows a release)."""
    found: dict[str, Mapping[str, Any]] = {}
    for state in states:
        if found.get(state["mac_id"], {}).get("state") != "released":
            found[state["mac_id"]] = state
    return found


def mac_runtime(states: Iterable[Mapping[str, Any]], now: int) -> int:
    """The summed runtime (ms) of the dedicated Macs of `states`."""
    total = 0
    for state in current(states).values():
        if state["state"] == "released":
            total += int(state["runtime_ms"])
        elif state["state"] == "assigned":
            total += max(0, now - _ms(state["started_at"]))
    return total


def session_macs(account: Account, session: str) -> dict[str, Any]:
    row = session_row(account, session)["session"]
    wg, task = str(row["wg_id"]), row.get("task_id")
    if not isinstance(task, str):
        raise unverified("response_invalid")
    items, _last = pull(account, wg, {"kinds": STATE_KIND, "task": task})
    org = find_org(account, wg)
    events, skipped = open_all(account, org, (WG, wg), items)
    invalid = 0
    of_task: list[Mapping[str, Any]] = []
    of_session: list[Mapping[str, Any]] = []
    for event in sorted(events, key=lambda found: int(found["seq"])):
        if event.get("locked"):
            continue
        if event["task"] != task or event["kind"] != STATE_KIND:
            skipped += 1  # slipped in by the hub
            continue
        state = parse_state(event.get("body"))
        if state is None:
            invalid += 1
            continue
        of_task.append(state)
        if event["session"] == session:
            of_session.append(state)
    now = now_ms()
    macs = sorted(current(of_session).values(), key=lambda state: -_ms(state["started_at"]))
    return {
        "session_id": session,
        "task_id": task,
        "url": task_url(account, org, task),  # the task's page (`agent_platform.weblinks`)
        "macs": macs,
        "runtime": {"session_ms": mac_runtime(of_session, now), "task_ms": mac_runtime(of_task, now)},
        "locked": sum(1 for event in events if event.get("locked")),
        "invalid": invalid,
        "unverified": skipped,
    }


def _macs(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return session_macs(account, args.session)


def _restore(account: Account, args: Any, context: Context) -> dict[str, Any]:
    """The device request `mac.restore`: the DFU restore of a box from the device that controls it (ADR-325 §6b)."""
    prepared = submit(account, choose_device(account, args.device), RESTORE_KIND, {"box": args.box})
    found = wait(account, prepared, args.wait, frozenset({"done", "failed"}))
    return {"box": args.box, **finish(prepared, found)}


def register(tree: Tree) -> None:
    group = tree.group("session", "sessions of tasks")
    sub = tree.command(
        group,
        "mac",
        _macs,
        "the session's dedicated Macs: waiting, assigned (box, until) or released, and their runtime",
        example="agent-platform session mac --session <session_id>",
        words="mac macmini dedizierter mac apple xcode kiste box laufzeit",
    )
    sub.add_argument("--session", required=True)
    macs = tree.group("mac", "dedicated Macs of the devices you operate")
    sub = tree.command(
        macs,
        "restore",
        _restore,
        "the emergency path: DFU restore of a box from the device that controls it (only for its operators)",
        writes=True,
        example="agent-platform mac restore --device <device_id> --box mini-01",
        words="mac wiederherstellen dfu cfgutil notweg neu aufsetzen restore recovery box startet nicht",
    )
    sub.add_argument("--device", help="the device that controls the box (default: the only eligible one)")
    sub.add_argument("--box", required=True)
    sub.add_argument("--wait", type=int, default=60, help="seconds to wait for the device's answer")
