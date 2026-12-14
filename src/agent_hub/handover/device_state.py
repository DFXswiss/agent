"""The sections `handed_runs` and `ci_handovers` of `GET /v1/device/state` (ADR-631 section 8,
contracts/changes/ADR-631.md).

- `handed_runs`: the `test.run`s of sessions of other devices the hub handed to this device and that have not started
  and those it must end with `cancel` (`agent_hub.handover.runs.listing`);
- `ci_handovers`: the CI checks other devices handed to this device that are `booked` or `running`, with the
  controller's `cancel` once the source asked for it (`agent_hub.handover.checks.listing`);
- `ci_handovers_out`: the CI checks this device handed away that are open or ended in the last hour, with their state
  and result, from which it answers the controller (`agent_hub.handover.checks.listing_out`).

- `handed_runs_out`: the runs this device handed away that ended in the last hour, with the hub's state, error code
  and result event (`agent_hub.handover.runs.listing_out`);
- `handover_room: true` behind the gate: this device is short for a CI check and a candidate of one of its
  workgroups has room for the largest CI size with the bookings (the inputs of `checks.hand`), so its CI area may
  answer `capacity` with `fits` (`agent_hub.handover.target.room_hint`).

Each is left out while empty, so an older runner and a device without handed work see no change.

- `ci_retry`: always - the hub's retry schedule of the CI controller's checks that ended in a fault of the
  infrastructure (`agent_hub.handover.ci_retry`, contracts/changes/CI-RETRY.md); the device's CI area hands it to the
  controller, which carries it out and repeats nothing without it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.device.state import OMIT, Section, StateRequest
from agent_hub.handover import checks, ci_retry, runs, target


def provide(request: StateRequest) -> Mapping[str, Any]:
    """Both fields for the device of `request` (module docstring)."""
    handed = runs.listing(request.connection, request.device_id, request.now)
    found = checks.listing(request.connection, request.device_id)
    away = checks.listing_out(request.connection, request.device_id, request.now)
    ended = runs.listing_out(request.connection, request.device_id, request.now)
    gate = runs.gate(request.config)
    room = gate.enabled and target.room_hint(request.connection, request.view, request.now, gate.online_seconds)
    return {
        "handed_runs": handed or OMIT,
        "ci_handovers": found or OMIT,
        "ci_handovers_out": away or OMIT,
        "handed_runs_out": ended or OMIT,
        "handover_room": True if room else OMIT,
        "ci_retry": ci_retry.policy(),
    }


SECTION = Section(
    fields=("handed_runs", "ci_handovers", "ci_handovers_out", "handed_runs_out", "handover_room", "ci_retry"),
    provide=provide,
)
