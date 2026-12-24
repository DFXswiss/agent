"""Route of the early-stop rule (pull request #2194; 03-api.md section 6.1):

| Route | Right and purpose |
|---|---|
| `GET /v1/device/early-stop-rule` | `device`: the hub's text rule (`rule.RULE`) for the guests of the device |

The answer is the constant of this release: no statement, nothing of the device. A runner fetches it once per version,
which the device state names (`early_stop_rule_version`, `agent_hub.earlystop.device_state`). The route belongs to the
switch `work_through`: while it is off the route does not exist (`404`), as before the change.
"""

from __future__ import annotations

from typing import Any

from agent_hub.device.keys import ActiveDevice
from agent_hub.features import WORK_THROUGH
from agent_hub.http.context import Context
from agent_hub.http.routing import HubRouter

from . import rule

router = HubRouter()


@router.get(
    "/v1/device/early-stop-rule",
    auth="device",
    right="device",
    read_resource="device.early_stop_rule",
    feature=WORK_THROUGH,
)
async def get_rule(context: Context, principal: ActiveDevice) -> dict[str, Any]:
    """`{version, closing_sentences, question_sentences, patterns}` (module docstring)."""
    return rule.RULE
