"""The field `ci_checks` of `GET /v1/device/state` (ADR-1316 P11b): the checks of the hub's own queue placed on the
device (`agent_hub.cicontrol.store.device_orders`), for a runner that announced `ci.hub_check`. The field is absent
while there is none. One indexed read (`ci_placement_target`), counted with the other lists of the device state, so a
device without such a check takes no statement of its own."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.cicontrol import store
from agent_hub.ciplace.store import HUB_FEATURE
from agent_hub.crypto.encoding import format_time
from agent_hub.db.kept import Read
from agent_hub.device.state import OMIT, Section, StateRequest


def provide(request: StateRequest) -> Mapping[str, Any]:
    if not request.announced(HUB_FEATURE):
        return {"ci_checks": OMIT}
    orders = [
        {**order, **{name: format_time(order[name]) for name in ("queued_at", "placed_at")}}
        for order in store.device_orders(request.connection, request.device_id)
    ]
    return {"ci_checks": orders or OMIT}


def lists(request: StateRequest) -> tuple[Read, ...]:
    return (store.orders_read(request.device_id),)


SECTION = Section(fields=("ci_checks",), provide=provide, lists=lists)
