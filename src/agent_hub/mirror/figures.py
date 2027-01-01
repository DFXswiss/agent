"""The ages that show a standstill of the lane jobs (ADR-4716 section 6).

They come from the database, so the hub's textfile (`agent_hub.storage.textfile`) shows them whichever process runs the
jobs, also while none does:

| Metric | Type | Labels |
|---|---|---|
| `agent_hub_github_reconciled_age_seconds` | gauge | `repository` (since its newest complete reconciliation began) |
| `agent_hub_github_budget_report_age_seconds` | gauge | - (the oldest report no fold took; 0 without one) |
| `agent_hub_mirror_duty` | gauge | `holder` (`HOLDERS`; 1 for the process that runs the lane jobs) |

The age of the projector's position is `agent_hub_github_mirror_lag_seconds` (`agent_hub.ghmirror.figures`).
A repository counts while the hub coordinates it and the reader reads it: listed, coordinated, with the reader's state
`ok` and no read error; a throttled reader and a repository GitHub refuses have alarms of their own.
One that was never reconciled counts from its listing.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from agent_hub.mirror import duty

RECONCILED = (
    "SELECT r.full_name, COALESCE(r.reconciled_at, r.listed_at) FROM hub.core_repo r WHERE r.unlisted_at IS NULL"
    " AND r.coordinated AND r.full_name IS NOT NULL AND r.reader = 'ok' AND r.read_error IS NULL ORDER BY 1"
)
"""Only a coordinated repository: the age says for which repositories the mirror proves no build of merge facts, and a
repository the hub reads for the overview alone (`coordinated` false, ADR-1516 section 2) has no build, also while the
overview setting names it. `agent_hub.github_access.IN_EFFECT` is not asked for beside it: a coordinated repository is
always in effect, since that condition is `r.coordinated` or a name in the setting."""
OLDEST_REPORT = "SELECT received_at FROM hub.github_budget_report ORDER BY id LIMIT 1"
"""The oldest report by the primary key: reports are inserted in the order they arrive."""
HOLDERS = (duty.HUB, duty.MIRROR)


@dataclass(frozen=True)
class Ages:
    """The figures (module docstring)."""

    reconciled: tuple[tuple[str, float], ...]
    report: float
    holder: str


def _age(now: datetime, at: datetime) -> float:
    return round(max((now - at).total_seconds(), 0.0), 3)


def measure(connection: Any, now: datetime) -> Ages:
    """The ages at `now`, in three statements."""
    rows = connection.execute(RECONCILED).fetchall()
    oldest = connection.execute(OLDEST_REPORT).fetchone()
    return Ages(
        tuple((str(name), _age(now, at)) for name, at in rows),
        0.0 if oldest is None else _age(now, oldest[0]),
        duty.MIRROR if duty.mirror_present(connection) else duty.HUB,
    )


def lines(found: Ages) -> Sequence[str]:
    """The textfile's lines of the figures."""
    return [
        "# HELP agent_hub_github_reconciled_age_seconds Seconds since the newest complete reconciliation of a"
        " repository began.",
        "# TYPE agent_hub_github_reconciled_age_seconds gauge",
        *(f'agent_hub_github_reconciled_age_seconds{{repository="{name}"}} {age}' for name, age in found.reconciled),
        "# HELP agent_hub_github_budget_report_age_seconds Age of the oldest executor report no fold took.",
        "# TYPE agent_hub_github_budget_report_age_seconds gauge",
        f"agent_hub_github_budget_report_age_seconds {found.report}",
        "# HELP agent_hub_mirror_duty The process that runs the jobs of the webhook mirror now (1: this one).",
        "# TYPE agent_hub_mirror_duty gauge",
        *(f'agent_hub_mirror_duty{{holder="{name}"}} {int(name == found.holder)}' for name in HOLDERS),
    ]
