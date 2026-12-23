"""The section `guest_links` of `GET /v1/device/state` (ML-06 of docs/platform/runner-host-inventory.md, first part).

`true` to a platform device while the switch `guest_hub_link` is on: the device may ask the hub for the links of its
work VMs' guests (`POST /v1/device/guest-links`) and read their state (`GET /v1/device/guest-links`). Absent otherwise
- the switch off, an organization's own device (ADR-2020 O-2020-4) - and absent from an older hub: the runner then calls
neither route and asks every work VM itself as before (rule E-76: the hub names the switch, the device applies it).

While the switch is off no statement runs; while it is on, one probe of the device's primary key (its kind), so the
device state, violation V1 of the hub call inventory, does not grow slower by the section (ADR-1191).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.device.state import OMIT, Section, StateRequest
from agent_hub.features import GUEST_HUB_LINK
from agent_hub.launcher.orders import platform_device

FIELD = "guest_links"


def provide(request: StateRequest) -> Mapping[str, Any]:
    if not request.config.features.enabled(GUEST_HUB_LINK):
        return {FIELD: OMIT}
    return {FIELD: True if platform_device(request.connection, request.device_id) else OMIT}


SECTION = Section(fields=(FIELD,), provide=provide)
