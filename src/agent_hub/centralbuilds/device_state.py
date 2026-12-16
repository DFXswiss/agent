"""The field `central_builds` of `GET /v1/device/state` (ADR-538 section 4c point 3; 03-api.md section 6.1): for a
platform device that announced `ci.central_build`, the builds placed on it that it builds or uploads
(`agent_hub.centralbuilds.store.device_orders`); absent for every other device. The executor's steps are the field
`central.builds` (`agent_hub.central.device_state`)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.central import store as central
from agent_hub.centralbuilds import store
from agent_hub.device.state import OMIT, Section, StateRequest


def provide(request: StateRequest) -> Mapping[str, Any]:
    if not central._announced(request.connection, [request.device_id], store.DEVICE_FEATURE):
        return {"central_builds": OMIT}
    return {"central_builds": store.device_orders(request.connection, request.device_id)}


SECTION = Section(fields=("central_builds",), provide=provide)
