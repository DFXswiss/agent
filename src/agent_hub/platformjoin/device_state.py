"""The field `platform_join` of `GET /v1/device/state` (ADR-XE50): the organizations a platform device may still join
by itself (`agent_hub.platformjoin.store.joinable`), left out while there is none, so an organization device and a
platform device that serves every organization get the answer they got before."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.device.state import OMIT, Section, StateRequest
from agent_hub.platformjoin import store


def _provide(request: StateRequest) -> Mapping[str, Any]:
    found = store.joinable(request.connection, request.device_id, request.config.platform_root_key)
    return {"platform_join": found if found else OMIT}


SECTION = Section(fields=("platform_join",), provide=_provide)
