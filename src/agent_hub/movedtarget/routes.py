"""Route of the moved-target rule (ADR-1316 P9b, decision D-5; 03-api.md section 6.1):

| Route | Right and purpose |
|---|---|
| `GET /v1/device/moved-target-rule` | `device`: the hub's text rule (`rule.RULE`) for the guests of the device |

The answer is the constant of this release: no statement, nothing of the device. A runner fetches it once per version,
which the device state names (`moved_target_rule_version`, `agent_hub.movedtarget.device_state`).
"""

from __future__ import annotations

from typing import Any

from agent_hub.device.keys import ActiveDevice
from agent_hub.http.context import Context
from agent_hub.http.routing import HubRouter

from . import rule

router = HubRouter()


@router.get("/v1/device/moved-target-rule", auth="device", right="device", read_resource="device.moved_target_rule")
async def get_rule(context: Context, principal: ActiveDevice) -> dict[str, Any]:
    """`{version, patterns}` (module docstring)."""
    return rule.RULE
