"""The refusal of a VM's start as the device reports it (ADR-5880 sections 2 and 4, contracts/changes/VM-REFUSAL.md).

For want of room a device refuses only the order to make or start a VM for which memory or disk is short now. The
refusal names the resource, what the VM needs and what the device measured; the `failed` transition of the start it
refused carries it to the hub (`sessions.events.fail`). The hub decides what follows: the device weighs nothing. An
incomplete or malformed order, and one that fails the checks against a dishonest hub, are refused as such and carry no
figures (ADR-820 sections 3 and 4).

- `VmRefused`: the error of a refused slot; `refusal_of` reads the figures of any error, None for one that is no
  measured shortage of `MEASURED` (a start that did not get its turn, a device without a golden).
- `reported`: whether the hub of a device state reads the refusal and the counter `CONTAINER_STARTING` of the heartbeat
  (`refusal_reports`, `agent_hub.scheduler.refusals`); an older hub refuses both.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_runner.errors import RunnerError

REASON = "capacity_exhausted"
"""The code of a refused start, a session failure reason."""
MEASURED = frozenset({"memory", "disk"})
"""The resources a refusal is reported with to the hub; a start turned away for its turn names no shortage of the VM."""
REPORTS = "refusal_reports"
CONTAINER_STARTING = "disk_container_starting_mib"
"""The heartbeat's counter of what the VMs being started are charged in the container (`diskfit.Figures.heartbeat`)."""


class VmRefused(RunnerError):
    """A VM the device cannot hold now: `capacity_exhausted` with the resource as its name and the figures."""

    def __init__(self, resource: str, need_mib: int, free_mib: int) -> None:
        super().__init__(REASON, resource)
        self.refusal: dict[str, str | int] = {
            "resource": resource,
            "need_mib": need_mib,
            "free_mib": max(free_mib, 0),
        }


def refusal_of(exc: BaseException) -> Mapping[str, str | int] | None:
    """The figures of a VM refused for memory or disk (`MEASURED`); None for every other error."""
    return exc.refusal if isinstance(exc, VmRefused) and exc.name in MEASURED else None


def reported(desired: Any) -> bool:
    """Whether the hub of the device state `desired` reads refusals (module docstring)."""
    return isinstance(desired, Mapping) and desired.get(REPORTS) is True
