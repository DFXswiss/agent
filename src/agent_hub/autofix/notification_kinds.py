"""The notification kind of auto-fix (ADR-1088 section 8), registered with the mechanism
(`agent_hub.notifications.kinds`, `<area>/notification_kinds.py:KINDS`).

| kind | to | `ref` | `detail` | preference |
|---|---|---|---|---|
| `pr.conflict_unfixable` | assignee, else owner | `<reason>:<order id>:` | `{order_id, reason}` | `conflict_fixes` |

`<reason>` is one of `agent_hub.autofix.store.REASONS`, `<order id>` the row of `hub.pr_link_fix`: codes and an ID of
the hub, never content. A person is told once per link, head and reason (`agent_hub.autofix.store._notify`).
"""

from __future__ import annotations

from agent_hub.crypto.ids import is_uuid7
from agent_hub.features import AUTO_FIX_CONFLICTS
from agent_hub.notifications.kinds import Detail, NotificationKind

CONFLICT_UNFIXABLE = "pr.conflict_unfixable"
REASONS = (
    "fork_unwritable",
    "branch_protected",
    "repo_not_allowed",
    "identity",
    "not_connected",
    "no_task",
    "wake_failed",
)


def _detail(ref: str | None) -> Detail | None:
    """`{order_id, reason}` of a reference `<reason>:<order id>:`, None for another form."""
    parts = (ref or "").split(":")
    if len(parts) != 3 or parts[0] not in REASONS or not is_uuid7(parts[1]) or parts[2] != "":
        return None
    return {"order_id": parts[1], "reason": parts[0]}


KINDS = {
    CONFLICT_UNFIXABLE: NotificationKind(preference="conflict_fixes", detail=_detail, feature=AUTO_FIX_CONFLICTS),
}
