"""The field `outside_claims` of `GET /v1/device/state` (03-api.md section 6.1, ADR-775 section 3, LOKI-02; ADR-027
section 4: `<area>/device_state.py:SECTION`).

`outside_claims: {api: 1}` while the hub holds a login at the log store (`AGENT_HUB_LOKI_*`): the hub places sessions
of one task on several devices (ADR-631, always since ADR-1284), so the device claims every start or resume of a
session outside the permitted model access at `POST /v1/device/loki/claim` before it makes it (`agent_hub.loki.claims`).
Absent without a login: no log is read. Absent as well for a device whose runner has not announced `capacity.move`
(ADR-1284 decision 6, protocol compatibility): no task of it is moved or has a child elsewhere, as before.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.device.features import CAPACITY_MOVE, announced
from agent_hub.device.state import OMIT, Section, StateRequest

API = 1


def provide(request: StateRequest) -> Mapping[str, Any]:
    """The field for the hub and device of `request` (module docstring)."""
    needed = request.config.loki is not None and announced(request.connection, request.device_id, CAPACITY_MOVE)
    return {"outside_claims": {"api": API} if needed else OMIT}


SECTION = Section(fields=("outside_claims",), provide=provide)
