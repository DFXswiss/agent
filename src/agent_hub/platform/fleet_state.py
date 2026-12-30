"""The one state of a device of the platform overview (`GET /v1/platform/fleet`, contracts/changes/FLEET-STATE.md,
ADR-3035): `status` of every device row and `summary.states`.

**One state, every reason.** A device has exactly one state, by the precedence `offline` > `paused` > `restricted` >
`online` (`STATES`, `state_of`):

- `offline` while it is not online (the presence of `agent_hub.scheduler.load.online_after`, the device row's
  `online`);
- `paused` while a platform operator or a production release closed it for new sessions (`pause` set,
  `hub.device.placement_paused_at`, `agent_hub.platform.pause`);
- `restricted` while it is online and not paused but the hub finds it limited (`RESTRICTIONS`): the capacity warning
  (`capacity_low`, `agent_hub.scheduler.core.Capacity.low`), a runner below the minimum version, which gets no work
  (`below_minimum_version`, `agent_hub.device.runner_version.below`), a device state other than `active`, which the
  scheduler never places on (`not_active`, `agent_hub.scheduler.load`), and a newest sample that says it is not
  reachable (`not_reachable`);
- `online` otherwise.

Failed starts are no reason of a state (08-monitoring.md section 1.2, "VM lifecycle failures are no host health"): the
hub's count of them (`start_failures` of the row, `agent_hub.scheduler.health`) is a detail of the scheduling, which
also counts starts without a model access because of the device, and changes neither `status` nor `summary.states`.

`reasons` names every reason that applies, in the order of `REASONS` - also those a state of higher precedence hides,
so an offline device that is also paused says both -, each with the time since when it applies where the hub knows it
(the last contact of an offline device, the pause, the newest sample of an unreachable one). The state follows from the
reasons alone (`state_of`): one pure function, whose every combination
`tests/platform/hub/monitoring/test_fleet_state.py` checks against its table.

The state is computed from the fields the device row of the answer carries already (`status_of`), in the build of the
answer and again for a device whose pause or state an operator changed since (`agent_hub.platform.fleet_pages.moved`),
so the answer never shows a state that contradicts its own fields. The existing fields `online`, `pause`,
`summary.online` and `summary.paused` stay for older clients.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

OFFLINE, PAUSED, RESTRICTED, ONLINE = "offline", "paused", "restricted", "online"
STATES = (OFFLINE, PAUSED, RESTRICTED, ONLINE)
"""The states of a device, in the order of their precedence: the first that applies is the device's state."""
CAPACITY_LOW = "capacity_low"
BELOW_MINIMUM_VERSION = "below_minimum_version"
NOT_ACTIVE = "not_active"
NOT_REACHABLE = "not_reachable"
RESTRICTIONS = (CAPACITY_LOW, BELOW_MINIMUM_VERSION, NOT_ACTIVE, NOT_REACHABLE)
"""The reasons that make an online, open device `restricted`."""
REASONS = (OFFLINE, PAUSED, *RESTRICTIONS)
"""Every reason of a state, in the order `reasons` lists them (the precedence of the states, then `RESTRICTIONS`)."""
ACTIVE = "active"
"""The device state the scheduler places on (`agent_hub.scheduler.load`: a candidate's `device.state` is `active`)."""


def state_of(codes: Iterable[str]) -> str:
    """The one state of a device with the reasons `codes` (module docstring): `offline` before `paused` before
    `restricted`, `online` without a reason."""
    found = set(codes)
    unknown = found.difference(REASONS)
    if unknown:
        raise ValueError(f"unknown reasons of a device state: {sorted(unknown)}")
    if OFFLINE in found:
        return OFFLINE
    if PAUSED in found:
        return PAUSED
    return RESTRICTED if found else ONLINE


def reason(code: str, since: str | None = None) -> dict[str, Any]:
    """One reason of `status`: its code and, where the hub knows it, `since`."""
    return {"code": code} if since is None else {"code": code, "since": since}


def status(reasons: list[dict[str, Any]]) -> dict[str, Any]:
    """`status` of a device from its reasons, put in the order of `REASONS`."""
    ordered = sorted(reasons, key=lambda item: REASONS.index(item["code"]))
    return {"state": state_of(item["code"] for item in ordered), "reasons": ordered}


def status_of(device: Mapping[str, Any]) -> dict[str, Any]:
    """`status` of a device row of the fleet's answer (module docstring), from the fields the row carries: `online`,
    `last_seen_at`, `pause`, `capacity_low`, `runner_version`, `state` and the newest sample `latest` (a
    `agent_hub.platform.fleet.Latest`, a sample dict or None); never `start_failures` (module docstring)."""
    found: list[dict[str, Any]] = []
    if not device["online"]:
        found.append(reason(OFFLINE, device.get("last_seen_at")))
    pause = device.get("pause")
    if pause is not None:
        found.append(reason(PAUSED, pause.get("at")))
    if device.get("capacity_low"):
        found.append(reason(CAPACITY_LOW))
    version = device.get("runner_version") or {}
    if version.get("state") == BELOW_MINIMUM_VERSION:
        found.append(reason(BELOW_MINIMUM_VERSION))
    if device.get("state") != ACTIVE:
        found.append(reason(NOT_ACTIVE))
    latest = device.get("latest")
    if latest is not None and latest.get("reachable") is False:
        found.append(reason(NOT_REACHABLE, latest.get("ts")))
    return status(found)


def capacity_low_of(devices: Iterable[Mapping[str, Any]]) -> int:
    """`summary.capacity_low` over device rows: the devices the hub flags as low on capacity (`capacity_low`), whatever
    their state - so it is no count of `restricted` devices, which also counts the other restrictions and leaves out a
    paused or offline device whose capacity is low."""
    return sum(1 for device in devices if device.get("capacity_low"))


def usable(status: Mapping[str, Any]) -> bool:
    """Whether a device with this `status` is usable, by its state alone: it is `online`, or `restricted` by
    `CAPACITY_LOW` and nothing else, which is a warning. A device that is offline, paused, below the minimum version,
    not active or not reachable is not usable. A device whose starts keep failing still is: failed starts are no reason
    of a state (module docstring), though the scheduler passes it over while another device can take the work."""
    return all(item["code"] == CAPACITY_LOW for item in status["reasons"])


def usable_of(devices: Iterable[Mapping[str, Any]]) -> int:
    """`summary.usable` over device rows: the devices usable by their state (`usable`), each judged from its `status`
    and a row without one from its fields, as `counts_of` does."""
    return sum(1 for device in devices if usable(device.get("status") or status_of(device)))


def counts_of(devices: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    """`summary.states` over device rows: each device in exactly one state, so the counts add up to the devices. A row
    without `status` (an answer a hub before FLEET-STATE stored) is judged from its fields (`status_of`)."""
    found = dict.fromkeys((ONLINE, PAUSED, RESTRICTED, OFFLINE), 0)
    for device in devices:
        found[(device.get("status") or status_of(device))["state"]] += 1
    return found
