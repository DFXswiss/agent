"""The notification kind of auto-fix (ADR-1088 section 8), registered with the mechanism
(`agent_hub.notifications.kinds`, `<area>/notification_kinds.py:KINDS`).

- kind `pr.conflict_unfixable`, to the task's assignee, else its owner;
- `ref` `<reason>:<order id>:<pull id>`, `detail` `{order_id, pull_id, reason}`;
- preference key `conflict_fixes`.

`<reason>` is one of `agent_hub.autofix.store.REASONS`, `<order id>` the row of `hub.pr_fix`, `<pull id>` the pull
request of the central state: codes and IDs of the hub, never content. A person is told once per pull request, head and
reason (`agent_hub.autofix.store.notify`).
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
    "merge_unsupported",
    "no_task",
    "wake_failed",
    "undelivered",
)


def _detail(ref: str | None) -> Detail | None:
    """`{order_id, pull_id, reason}` of a reference `<reason>:<order id>:<pull id>`, None for another form."""
    parts = (ref or "").split(":")
    if len(parts) != 3 or parts[0] not in REASONS or not is_uuid7(parts[1]) or not is_uuid7(parts[2]):
        return None
    return {"order_id": parts[1], "pull_id": parts[2], "reason": parts[0]}


KINDS = {
    CONFLICT_UNFIXABLE: NotificationKind(preference="conflict_fixes", detail=_detail, feature=AUTO_FIX_CONFLICTS),
}
