"""The field `outside_claims` of `GET /v1/device/state` (03-api.md section 6.1, ADR-775 section 3, LOKI-02; ADR-027
section 4: `<area>/device_state.py:SECTION`).

`outside_claims: {api: 1}` while the hub may place sessions of one task on several devices (`AGENT_HUB_CAPACITY_MOVE`,
ADR-631) and holds a login at the log store (`AGENT_HUB_LOKI_*`): the device then claims every start or resume of a
session outside the permitted model access at `POST /v1/device/loki/claim` before it makes it (`agent_hub.loki.claims`).
Absent otherwise: with one device per task the device's own mark of a log query closes the window, and without a
login no log is read.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.device.state import OMIT, Section, StateRequest

API = 1


def provide(request: StateRequest) -> Mapping[str, Any]:
    """The field for the hub of `request` (module docstring)."""
    needed = request.config.capacity_move and request.config.loki is not None
    return {"outside_claims": {"api": API} if needed else OMIT}


SECTION = Section(fields=("outside_claims",), provide=provide)
