"""The field `ci_placements` of `GET /v1/device/state` (ML-20, `agent_hub.ciplace.store.device_orders`).

While the switch `ci_check_anywhere` is on, a device that announced `ci.placed_check` reads the CI checks the hub
placed on it and that have not ended: ID, workgroup, key epoch, cores, state, the controller's cancel and the order
sealed under the workgroup key. Every other device, and every device while the switch is off, gets no field. One
indexed statement (`ci_placement_target`, only the open placements of the device).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.ciplace import store
from agent_hub.device.features import announced
from agent_hub.device.state import OMIT, Section, StateRequest
from agent_hub.features import CI_CHECK_ANYWHERE


def provide(request: StateRequest) -> Mapping[str, Any]:
    """`ci_placements` for a runner of `ci.placed_check` while the switch is on (module docstring)."""
    switches = request.config.features
    if switches is None or not switches.enabled(CI_CHECK_ANYWHERE):
        return {"ci_placements": OMIT}
    if not announced(request.connection, request.device_id, store.FEATURE):
        return {"ci_placements": OMIT}
    return {"ci_placements": store.device_orders(request.connection, request.device_id)}


SECTION = Section(fields=("ci_placements",), provide=provide)
