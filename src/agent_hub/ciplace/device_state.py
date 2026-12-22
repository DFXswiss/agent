"""The field `ci_placements` of `GET /v1/device/state` (ML-20, `agent_hub.ciplace.store.device_orders`).

A device that announced `ci.placed_check` reads the CI checks the hub placed on it and that have not ended: ID,
workgroup, key epoch, cores, state, the controller's cancel and the order sealed under the workgroup key. While the
switch `ci_check_anywhere` is on it gets the field always (also empty: the source's area reads it as the switch); while
the switch is off only as long as checks placed on it have not ended, so a placement made before the switch went off
finishes and is reported (`store` "The switch", Review 2 defect 3). Every other device gets no field. One indexed
statement (`ci_placement_target`, only the open placements of the device).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.ciplace import store
from agent_hub.device.features import announced
from agent_hub.device.state import OMIT, Section, StateRequest
from agent_hub.features import CI_CHECK_ANYWHERE


def provide(request: StateRequest) -> Mapping[str, Any]:
    """`ci_placements` for a runner of `ci.placed_check` (module docstring)."""
    if not announced(request.connection, request.device_id, store.FEATURE):
        return {"ci_placements": OMIT}
    orders = store.device_orders(request.connection, request.device_id)
    switches = request.config.features
    if not orders and (switches is None or not switches.enabled(CI_CHECK_ANYWHERE)):
        return {"ci_placements": OMIT}
    return {"ci_placements": orders}


SECTION = Section(fields=("ci_placements",), provide=provide)
