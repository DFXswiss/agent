"""The fields `ci_placements` and `ci_place` of `GET /v1/device/state` (ML-20, `agent_hub.ciplace.store.device_orders`).

A device that announced `ci.placed_check` reads the CI checks the hub placed on it and that have not ended: ID,
workgroup, key epoch, cores, state, the controller's cancel and the order sealed under the workgroup key. While the
switch `ci_check_anywhere` is on it gets the field always (also empty); while the switch is off only as long as checks
placed on it have not ended, so a placement made before the switch went off finishes and is reported (`store` "The
switch", Review 2 defect 3). Every other device gets no field. One indexed read (`ci_placement_target`, only the open
placements of the device), counted with the other lists of the device state; the feature comes from the request's one read of the device (`StateRequest.device`).

`ci_place` comes with `ci_placements` and only with it: true only while the switch is on (Review 1 pass 10, defect
2). It is the source's own signal: the controller's device asks `room` and hands a check to the hub only while it is
true, never because `ci_placements` is present (which it also is while the switch is off and placements are open).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.ciplace import store
from agent_hub.db.kept import Read
from agent_hub.device.state import OMIT, Section, StateRequest
from agent_hub.features import CI_CHECK_ANYWHERE

ABSENT = {"ci_placements": OMIT, "ci_place": OMIT}


def provide(request: StateRequest) -> Mapping[str, Any]:
    """`ci_placements` and `ci_place` for a runner of `ci.placed_check` (module docstring)."""
    # from the request's one read of the device (`StateRequest.device`, ADR-1191, V1): no statement of its own
    if not request.announced(store.FEATURE):
        return ABSENT
    orders = store.device_orders(request.connection, request.device_id)
    switches = request.config.features
    on = switches is not None and switches.enabled(CI_CHECK_ANYWHERE)
    if not orders and not on:
        return ABSENT
    return {"ci_placements": orders, "ci_place": on}


def lists(request: StateRequest) -> tuple[Read, ...]:
    return (store.orders_read(request.device_id),)


SECTION = Section(fields=("ci_placements", "ci_place"), provide=provide, lists=lists)
