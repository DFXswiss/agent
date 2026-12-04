"""The sections `handed_runs` and `ci_handovers` of `GET /v1/device/state` (ADR-631 section 8,
contracts/changes/ADR-631.md).

- `handed_runs`: the `test.run`s of sessions of other devices the hub handed to this device and that have not started
  (`agent_hub.handover.runs.listing`);
- `ci_handovers`: the CI checks other devices handed to this device that are `booked` or `running`, with the
  controller's `cancel` once the source asked for it (`agent_hub.handover.checks.listing`);
- `ci_handovers_out`: the CI checks this device handed away, with their state and result, from which it answers the
  controller (`agent_hub.handover.checks.listing_out`).

Each is left out while empty, so an older runner and a device without handed work see no change.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.device.state import OMIT, Section, StateRequest
from agent_hub.handover import checks, runs


def provide(request: StateRequest) -> Mapping[str, Any]:
    """Both fields for the device of `request` (module docstring)."""
    handed = runs.listing(request.connection, request.device_id)
    found = checks.listing(request.connection, request.device_id)
    away = checks.listing_out(request.connection, request.device_id)
    return {"handed_runs": handed or OMIT, "ci_handovers": found or OMIT, "ci_handovers_out": away or OMIT}


SECTION = Section(fields=("handed_runs", "ci_handovers", "ci_handovers_out"), provide=provide)
