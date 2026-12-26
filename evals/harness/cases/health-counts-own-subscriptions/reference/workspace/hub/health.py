"""The state behind `GET /v1/health/subscriptions`: how many subscriptions wait for a login.

Scope: only the subscriptions the organization owns itself, by the rule of the page its admins see
(`summary.org_requests`), so its admins can always clear the count.
The route answers what the job of this module stored last; it names no subscription and no owner.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from hub.records import Record
from hub.summary import cause, needs, org_requests


def oldest(waiting: Sequence[Record]) -> str | None:
    """Since when the longest waiting one of these subscriptions waits."""
    since = [record.since for record in waiting if record.since]
    return min(since).isoformat() if since else None


def state(records: Sequence[Record], org: str, now: datetime) -> dict[str, Any]:
    """The answer of the route: the count, one row per cause and blocker, and the oldest `since`."""
    waiting = org_requests(records, org)
    rows = Counter((cause(record), needs(record) or "") for record in waiting)
    return {
        "status": "waiting" if waiting else "ok",
        "checked_at": now.isoformat(),
        "waiting": len(waiting),
        "causes": [{"cause": c, "blocker": b, "count": n} for (c, b), n in sorted(rows.items())],
        "oldest_since": oldest(waiting),
    }
