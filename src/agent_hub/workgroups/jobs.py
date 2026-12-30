"""The job of the workgroup and device lists (ADR-027 section 4): `workgroups.list_totals` counts, every
`INTERVAL_SECONDS`, the totals whose numbers a change moved (`agent_hub.workgroups.totals`)."""

from __future__ import annotations

from typing import Any

from agent_hub.jobs import Job
from agent_hub.workgroups import totals

INTERVAL_SECONDS = 2.0
"""The longest a total stays away after a change, beside the time of the count itself."""


def count_totals(context: Any) -> int:
    """One pass; the number of marks it settled."""
    return totals.count(context.pool)


JOBS = (Job("workgroups.list_totals", INTERVAL_SECONDS, count_totals),)
