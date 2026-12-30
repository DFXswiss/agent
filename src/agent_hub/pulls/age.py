"""The age filter of the one page "Pull Requests" (ADR-1516 section 11, the owner's order of 2026-12-22; the feature
`pulls_age_filter`, contracts/changes/PULLS-AGE-FILTER.md).

The owner chose the choices: "> 24h", "> 3d" and "> 7d". The query `age` of the page's reads names one of `AGES`, and a
read then keeps only the pull requests that are open for longer than that. A pull request opened exactly 24 hours (3
days, 7 days) before is not older and stays out. The hub stores the class of each open pull request (`bound`, KONZEPT
E-101) and changes it with the first pass of `coordinator.next_steps` after a bound was crossed; a read compares the
stored class, never a time.

The age of a pull request is the one definition of the page: the time since GitHub opened it, the stored
`hub.core_pull.created_at` of the central synchronizer (ADR-1137, KONZEPT E-93). A sealed link of a workgroup
(`hub.pr_link`, ADR-608) names no pull request in the clear; its age is the one of the pull request the hub ties it to,
else, for a link the hub cannot tie, the time of the link itself, the closest the hub holds (ADR-1516 section 11). The
job `contexts.link_states` (`agent_hub.contexts.linkstates`) stores the class of a link when it crosses a bound; no
request compares it with a clock (contracts/changes/PULLS-LINK-STATES.md).

The module holds no state and imports nothing of the hub, so the contexts area and the pulls area both read it.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import LiteralString

AGES = {"24h": 24, "3d": 72, "7d": 168}
"""The choices of the filter and their bounds in hours, in the order of the page."""
SNAPSHOT_COLUMNS: dict[str, LiteralString] = {"24h": "older_24h", "3d": "older_3d", "7d": "older_7d"}
"""The column of a snapshot of the open history (`agent_hub.pulls.history`) that counts the pull requests older than a
bound (migration `20261222132551_core_pull_open_history_age`)."""
BOUNDS = (*AGES.values(), 720)
"""The bounds in hours of the stored age class (`bound`): those of `AGES`, and the 30 days of the list's own filter
`month` (`agent_hub.pulls.every`)."""


def bound(opened: datetime, now: datetime) -> int:
    """The age class of a pull request GitHub opened at `opened`, at the hub's time `now`: the largest of `BOUNDS` it is
    open for longer than (strictly), 0 within the first 24 hours. The hub stores it (`agent_hub.pulls.shown`), so no
    request compares a time (KONZEPT E-101)."""
    return max((hours for hours in BOUNDS if opened < now - timedelta(hours=hours)), default=0)


def name(hours: int) -> str | None:
    """The age class `hours` as an answer names it: the largest choice of `AGES` it reaches, None below 24 hours."""
    return next((choice for choice, least in reversed(AGES.items()) if hours >= least), None)


def check(value: str | None) -> str | None:
    """`age` of a query as one of `AGES`, None without one; `ValueError` for any other value (the route answers
    `400 request_invalid` at `/age`)."""
    if value is None:
        return None
    if value not in AGES:
        raise ValueError(value)
    return value


def hours(value: str | None) -> int | None:
    """The bound of a choice in hours, None without one."""
    return None if value is None else AGES[value]
