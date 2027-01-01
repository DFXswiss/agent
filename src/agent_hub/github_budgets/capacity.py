"""The GitHub capacity per credential: consumption per hour against the real limit, and the margin (ADR-1914).

The owner's rule of 2026-12-21: no task may ever be slowed by a GitHub quota. To keep it, the platform measures what
each credential (an App installation, an account) consumes of each GitHub resource against the limit GitHub itself
names, and shows how far it is from that limit.

**The hours** (`hub.github_budget_hour`, `store.HOUR_UPSERT`): per identity, resource and hour of the hub's clock the
executors' reports added up - the limit and remaining of the one word that named the highest consumption
(`limit - remaining`) among the words whose window touched the hour, and per lane (`write`, `read`, `background`) the
requests counted, the requests held and the longest hold.

**One hour** (`Hour`):

- `used`: the highest consumption GitHub named in a window that touched the hour, `limit - remaining_min` of that one
  word, so a limit GitHub raised or lowered within the hour never meets the remaining of another window; it counts
  every consumer of the credential, also requests no executor counted.
- `share`: `used / limit`; `margin`: `remaining_min`, the requests that were still free in that word, and
  `margin_share` the same as a share of its limit.
- `counted` per lane: the requests the executors sent; `held` per lane: the requests they held for the quota - demand
  the budget did not meet - and `longest` the longest hold.

**The changes of the limit** (`hub.github_limit_change`, `store.LIMIT_CHANGE`): every time a live word (its window
has not ended) names another limit than the one kept last for an identity and resource (`x-ratelimit-limit` of the
resource), a row; the view lists the newest `MAX_LIMITS` of the window per budget (`limits`), so a change of an
installation's limit is visible.

**The hours take a word only while its window touches them** (`store.touches`): an idle reporter keeps reporting the
word of a window that ended long ago; it adds its counts and holds, never its remaining, so it names no consumption.

**The summary of a budget** (`Summary`), over the hours with a report:

- `peak_hour`, `peak_used`, `peak_share`: the hour with the highest `used` (the earliest of equal ones).
- `p95_used`, `p95_share`: the 95th percentile of `used` over the hours (nearest rank).
- `margin_at_peak`, `margin_at_peak_share`: the margin of the peak hour.
- `person_held_hours`: hours in which a lane a person waits for (`write`, `read`) was held - each one a defect
  (`defects`).
- `over_target`: `peak_share` is above `TARGET_SHARE` (60 %), the target of ADR-1914 section 3.

The figures cover one row per budget and hour: at most `MAX_HOURS` rows per budget, read through the index on `hour`
(ADR-1191: a request and each statement within its maximum).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from agent_hub.github_budgets import view

TARGET_SHARE = 0.6
"""The target of ADR-1914 section 3: the peak hour of a credential stays below this share of its limit."""
DEFAULT_HOURS = 168
MAX_HOURS = 168
P95 = 0.95

ROWS = (
    "SELECT identity, resource, hour, rate_limit, remaining_min, counted_write, counted_read, counted_background,"
    " held_write, held_read, held_background, longest_write, longest_read, longest_background"
    " FROM hub.github_budget_hour WHERE hour >= %s AND hour <= %s ORDER BY identity, resource, hour"
)


@dataclass(frozen=True)
class Hour:
    """One hour of one budget (module docstring)."""

    at: datetime
    limit: int
    remaining_min: int
    counted: dict[str, int] = field(default_factory=dict)
    held: dict[str, int] = field(default_factory=dict)
    longest: dict[str, int] = field(default_factory=dict)

    @property
    def used(self) -> int:
        return max(self.limit - self.remaining_min, 0)

    @property
    def share(self) -> float:
        return share(self.used, self.limit)

    @property
    def margin(self) -> int:
        return max(min(self.remaining_min, self.limit), 0)

    @property
    def person_held(self) -> bool:
        return any(self.held.get(lane, 0) > 0 for lane in view.PERSON_LANES)


@dataclass(frozen=True)
class Summary:
    """The summary of one budget (module docstring)."""

    hours: int
    peak_hour: datetime
    peak_used: int
    peak_share: float
    p95_used: int
    p95_share: float
    margin_at_peak: int
    margin_at_peak_share: float
    person_held_hours: int
    held: dict[str, int]
    over_target: bool


MAX_LIMITS = 50
"""The changes of the limit one budget lists at most (`limits`, the newest of the window; the contract's `maxItems`).
GitHub changes an installation's limit with the repositories and users of its organization, a handful of times a
week; a row is written only for a live word that names another limit (`store.LIMIT_CHANGE`)."""
MAX_LIMIT_ROWS = 2000
"""The rows of `hub.github_limit_change` one read takes at most (the newest of the window), so the statement stays
bounded whatever the table holds (ADR-1191)."""
LIMITS = (
    "SELECT identity, resource, at, rate_limit FROM hub.github_limit_change WHERE at >= %s AND at < %s"
    " ORDER BY at DESC LIMIT %s"
)
"""The newest changes of the limit GitHub named in the window (`hub.github_limit_change`, through its index on `at`),
at most `MAX_LIMIT_ROWS`."""


@dataclass(frozen=True)
class Budget:
    """The hours, the summary and the changes of the limit of one identity and resource."""

    identity: str
    resource: str
    limit: int
    hours: list[Hour]
    summary: Summary
    limits: list[tuple[datetime, int]] = field(default_factory=list)


def share(part: int, whole: int) -> float:
    """`part / whole` rounded to four places (0 for no whole)."""
    return 0.0 if whole <= 0 else round(part / whole, 4)


def percentile(values: Sequence[int], rank: float) -> int:
    """The nearest-rank percentile of `values` (0 for none)."""
    if not values:
        return 0
    ordered = sorted(values)
    return ordered[max(math.ceil(rank * len(ordered)) - 1, 0)]


def summarize(hours: Sequence[Hour]) -> Summary:
    """The summary of a budget's hours (module docstring); `hours` holds at least one."""
    peak = max(hours, key=lambda item: (item.used, -item.at.timestamp()))
    limit = max(item.limit for item in hours)
    p95 = percentile([item.used for item in hours], P95)
    return Summary(
        hours=len(hours),
        peak_hour=peak.at,
        peak_used=peak.used,
        peak_share=peak.share,
        p95_used=p95,
        p95_share=share(p95, limit),
        margin_at_peak=peak.margin,
        margin_at_peak_share=share(peak.margin, peak.limit),
        person_held_hours=sum(1 for item in hours if item.person_held),
        held={lane: sum(item.held.get(lane, 0) for item in hours) for lane in view.LANES},
        over_target=peak.share > TARGET_SHARE,
    )


def _lanes(values: Sequence[Any]) -> dict[str, int]:
    return dict(zip(view.LANES, (int(value) for value in values), strict=True))


def budgets(connection: Any, now: datetime, hours: int) -> list[Budget]:
    """The budgets with a report in the last `hours` hours, the current one included, ordered by identity and
    resource, each with its hours oldest first (module docstring)."""
    end = now.replace(minute=0, second=0, microsecond=0)
    start = end - timedelta(hours=hours - 1)
    grouped: dict[tuple[str, str], list[Hour]] = {}
    for row in connection.execute(ROWS, (start, end)).fetchall():
        grouped.setdefault((str(row[0]), str(row[1])), []).append(
            Hour(row[2], int(row[3]), int(row[4]), _lanes(row[5:8]), _lanes(row[8:11]), _lanes(row[11:14]))
        )
    changes: dict[tuple[str, str], list[tuple[datetime, int]]] = {}
    rows = connection.execute(LIMITS, (start, end + timedelta(hours=1), MAX_LIMIT_ROWS)).fetchall()
    for identity, resource, at, limit in rows:  # newest first: the newest `MAX_LIMITS` of each budget
        listed = changes.setdefault((str(identity), str(resource)), [])
        if len(listed) < MAX_LIMITS:
            listed.append((at, int(limit)))
    for listed in changes.values():
        listed.reverse()  # oldest first, as the answer lists them
    return [
        Budget(
            identity,
            resource,
            max(item.limit for item in listed),
            listed,
            summarize(listed),
            changes.get((identity, resource), []),
        )
        for (identity, resource), listed in sorted(grouped.items())
    ]
