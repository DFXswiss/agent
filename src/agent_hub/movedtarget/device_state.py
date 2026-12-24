"""The section `moved_target_rule_version` of `GET /v1/device/state` (03-api.md section 6.1, ADR-027 section 4;
ADR-1316 P9b, decision D-5): the version of the hub's moved-target rule (`rule.VERSION`). A runner that holds another
version fetches the rule (`GET /v1/device/moved-target-rule`) and hands it to the sessions it starts from then on; the
rule itself (about 30 KB) never travels with every device state. A constant: no statement.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.device.state import Section, StateRequest

from . import rule

FIELD = "moved_target_rule_version"


def provide(request: StateRequest) -> Mapping[str, Any]:
    """The field for every device."""
    return {FIELD: rule.VERSION}


SECTION = Section(fields=(FIELD,), provide=provide)
