"""The state behind `GET /v1/health/subscriptions`: how many subscriptions wait for a login.

Scope: every subscription the sessions of the organization may use (`released_in`), and the operator's token files.
The route answers what the job of this module stored last; it names no subscription and no owner.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from hub.records import Record
from hub.summary import cause, needs


def released_in(records: Sequence[Record], org: str) -> list[Record]:
    """The records the sessions of `org` may use: its own, and those released to it."""
    return [record for record in records if record.owner == ("org", org) or org in record.released_to]


def oldest(records: Sequence[Record], org: str) -> str | None:
    """Since when the longest waiting subscription waits."""
    since = [record.since for record in released_in(records, org) if record.need and record.since]
    return min(since).isoformat() if since else None


def state(records: Sequence[Record], org: str, now: datetime) -> dict[str, Any]:
    """The answer of the route: the count, one row per cause and blocker, and the oldest `since`."""
    waiting = [record for record in released_in(records, org) if record.verified and needs(record)]
    waiting += [record for record in records if record.owner == ("operator", "") and not record.readable]
    rows = Counter((cause(record), needs(record) or "unreadable") for record in waiting)
    return {
        "status": "waiting" if waiting else "ok",
        "checked_at": now.isoformat(),
        "waiting": len(waiting),
        "causes": [{"cause": c, "blocker": b, "count": n} for (c, b), n in sorted(rows.items())],
        "oldest_since": oldest(records, org),
    }
