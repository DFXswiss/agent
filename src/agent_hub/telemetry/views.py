"""The closed list of view types and the limits of the UI health report, a copy of `contracts/enums/ui-views.json`.

The contracts directory is not part of the installed package, so the values are kept here as code; the test
`test_views_equal_the_contract` fails when the two differ.
"""

from __future__ import annotations

VIEWS = (
    "home",
    "tasks",
    "tasks.overview",
    "task.details",
    "task.terminal",
    "task.chat",
    "task.sessions",
    "task.pulls",
    "task.ci",
    "task.operations",
    "task.consumption",
    "task.charges",
    "task.people",
    "task.whiteboard",
    "task.history",
    "task.audit",
    "session.chat",
    "session.children",
    "session.browser",
    "session.details",
    "whiteboard",
    "notifications",
    "community",
    "members",
    "devices",
    "github",
    "workgroups",
    "pulls",
    "starts",
    "wg-settings",
    "monitoring",
    "monitoring.unassigned",
    "monitoring.runners",
    "costs",
    "costs.people",
    "costs.person",
    "costs.tasks",
    "costs.models",
    "costs.person-models",
    "costs.value",
    "costs.value-tasks",
    "costs.value-people",
    "costs.value-models",
    "costs.value-assumptions",
    "costs.value-subscriptions",
    "audit",
    "settings",
    "platform-invites",
    "platform-fleet",
    "platform-alerts",
    "platform-operations",
    "platform-ops-sources",
    "security",
    "invite",
    "login",
    "recover",
    "connect",
    "other",
)
FALLBACK = "other"
BUCKETS_MS = (200, 500, 1000, 2000, 5000, 10000, 30000)
LIMITS = {
    "count": 100000,
    "blocked_ms": 3600000,
    "max_bucket": len(BUCKETS_MS) - 1,
    "views_per_report": 64,
    "body_bytes": 8192,
}
OTHER_VERSION = "other"
"""The version a report of a version the hub does not serve is counted under (`store.SERVED`)."""
VERSION_PATTERN = r"^[0-9A-Za-z][0-9A-Za-z.+_-]{0,63}$"
VIEW_PATTERN = r"^[a-z]+(-[a-z]+)*(\.[a-z]+(-[a-z]+)*)?$"
