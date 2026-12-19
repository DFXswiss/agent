"""The notification kinds of automation (ADR-906 section 9; work package WM-14), registered with the mechanism of
WM-16a (`agent_hub.notifications.kinds`, `<area>/notification_kinds.py:KINDS`).

- `task.agent_offer` (preference `offer`): to the person who may start the agent on the task; `ref`
  `<rule>:<offer>`, `detail` `{rule_id, offer_id}`.
- `automation.notice` (preference `rule`): to whom a rule's action `notify` names; `ref` `<rule>:<run>`, `detail`
  `{rule_id, run_id}`.

A rule is no person, so no row leaves its actor out (`actor` None). The client opens the rule's name from the sealed
`rule.profile`. Neither kind collapses: every offer and every notice is a fact of its own.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from agent_hub.crypto.ids import is_uuid7
from agent_hub.notifications.kinds import Detail, NotificationKind

TASK_AGENT_OFFER = "task.agent_offer"
AUTOMATION_NOTICE = "automation.notice"
_REF = re.compile(r"([0-9a-f-]{36}):([0-9a-f-]{36})")


def reference(rule: object, other: object) -> str:
    """The `ref` of a row: the rule and the offer or the run."""
    return f"{rule}:{other}"


def _pair(key: str) -> Callable[[str | None], Detail | None]:
    """The split of a `<rule>:<other>` reference, `other` under `key`; None for a reference of another form."""

    def detail(ref: str | None) -> Detail | None:
        found = _REF.fullmatch(ref or "")
        if found is None or not all(is_uuid7(part) for part in found.groups()):
            return None
        return {"rule_id": found.group(1), key: found.group(2)}

    return detail


KINDS = {
    TASK_AGENT_OFFER: NotificationKind(preference="offer", detail=_pair("offer_id")),
    AUTOMATION_NOTICE: NotificationKind(preference="rule", detail=_pair("run_id")),
}
