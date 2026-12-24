"""The section `guest_links` of `GET /v1/device/state` (ML-06 of docs/platform/runner-host-inventory.md, first part).

`true` to a platform device while the switch `guest_hub_link` is on: the device may ask the hub for the links of its
work VMs' guests (`POST /v1/device/guest-links`), read their state (`GET /v1/device/guest-links`) and end them
(`POST /v1/device/guest-links/end`). Absent otherwise - the switch off, an organization's own device (ADR-2020
O-2020-4) - and absent from an older hub: the runner then calls none of the routes and asks every work VM itself as
before (rule E-76: the hub names the switch, the device applies it).

The section runs no statement: the switch is a constant of the hub's configuration, and the device's kind is the one
the signature gate read with the device's key (`StateRequest.device_kind`, `agent_hub.device.keys.resolve_device`), so
the device state, violation V1 of the hub call inventory, gets no further database round trip (ADR-1191 section 6).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.device.state import OMIT, Section, StateRequest
from agent_hub.features import GUEST_HUB_LINK

FIELD = "guest_links"


def provide(request: StateRequest) -> Mapping[str, Any]:
    named = request.config.features.enabled(GUEST_HUB_LINK) and request.device_kind == "platform"
    return {FIELD: True if named else OMIT}


SECTION = Section(fields=(FIELD,), provide=provide)
