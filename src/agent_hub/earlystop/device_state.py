"""The section `early_stop_rule_version` of `GET /v1/device/state` (03-api.md section 6.1, ADR-027 section 4; pull
request #2194): the version of the hub's early-stop rule (`rule.VERSION`) while the switch `work_through` is on. A
runner that holds another version fetches the rule (`GET /v1/device/early-stop-rule`) and hands it to the main sessions
it starts from then on; the rule itself never travels with every device state. Off, the field is left out, as from a
hub before the change: the runner holds no rule and hands none. No statement.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.device.state import OMIT, Section, StateRequest
from agent_hub.features import WORK_THROUGH

from . import rule

FIELD = "early_stop_rule_version"


def provide(request: StateRequest) -> Mapping[str, Any]:
    """The field for every device while the switch is on; left out (`OMIT`) while it is off."""
    switches = request.config.features
    on = switches is not None and switches.enabled(WORK_THROUGH)
    return {FIELD: rule.VERSION if on else OMIT}


SECTION = Section(fields=(FIELD,), provide=provide)
