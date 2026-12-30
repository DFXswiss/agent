"""The field `measuring` of `GET /v1/device/state` (ADR-2852): the VMs of the measuring runs placed on the device
(`agent_hub.measuring.orders.listed`), for a runner that announced `ci.measuring`; every other device gets no field. One
indexed read (`measuring_job_device`), counted with the other lists of the device state."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.db.kept import Read
from agent_hub.device.state import OMIT, Section, StateRequest
from agent_hub.measuring import orders
from agent_hub.measuring.place import FEATURE


def provide(request: StateRequest) -> Mapping[str, Any]:
    if not request.announced(FEATURE):
        return {"measuring": OMIT}
    return {"measuring": orders.listed(request.connection, request.device_id)}


def lists(request: StateRequest) -> tuple[Read, ...]:
    return (orders.listed_read(request.device_id),)


SECTION = Section(fields=("measuring",), provide=provide, lists=lists)
