"""What an operator sees of the synchronizer's read by event of the merge state (ADR-2032 S6, `ghmirror.merges`).

`measure(connection, now)` reads the figures, `lines(found)` gives them as lines of the hub's textfile
(`agent_hub.storage.textfile`), which the job `storage.textfile` writes only while the switch `github_mirror_reads` is
on (`measured`; no statement runs while it is off):

| Metric | Type | Labels |
|---|---|---|
| `agent_hub_github_mirror_merge_events_total` | counter | `kind`, `name` (`merges.NAMES`) |
| `agent_hub_github_mirror_merge_behind` | gauge | - (stored deliveries the walk has not read yet) |
| `agent_hub_github_mirror_merge_due_seconds` | gauge | - (age of the oldest due read; 0 without one) |

A clean day of the comparison is a day on which
`increase(agent_hub_github_mirror_merge_events_total{kind="compare",name="differs"}[1d])` is 0, and the row of
`hub.gh_sync_count` of that day with the kind `compare` names no `differs`. The synchronizer's requests are S0's counter
`agent_hub_github_requests_total{caller="job ghmirror.merges"}`.

`measure` runs two statements whatever the tables hold: the position, the newest stored delivery and the oldest due
read by their keys and the partial index `gh_merge_read_due` (`STATE`), and the running totals of `hub.gh_sync_total`
(`TOTALS`), at most one row per name of `merges.NAMES`, moved in the same statement as the day's counts. No figure
counts rows that grow with the data.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from agent_hub.features import GITHUB_MIRROR_READS

STATE = (
    "SELECT p.seq, (SELECT max(r.seq) FROM hub.github_delivery_raw r),"
    " (SELECT min(q.due_at) FROM hub.gh_merge_read q WHERE q.due_at IS NOT NULL)"
    " FROM hub.gh_sync_position p WHERE p.name = 'merge_push'"
)
TOTALS = "SELECT kind, name, count FROM hub.gh_sync_total WHERE count > 0 ORDER BY kind, name"
STATEMENTS = (STATE, TOTALS)


@dataclass(frozen=True)
class Figures:
    """The synchronizer's figures (module docstring)."""

    behind: int
    due_seconds: float
    events: tuple[tuple[str, str, int], ...]


def measure(connection: Any, now: datetime) -> Figures:
    """The figures at `now`."""
    position, newest, oldest = connection.execute(STATE).fetchone()
    events = tuple((str(k), str(n), int(c)) for k, n, c in connection.execute(TOTALS).fetchall())
    due = 0.0 if oldest is None else round(max((now - oldest).total_seconds(), 0.0), 3)
    return Figures(max(int(newest or 0) - int(position), 0), due, events)


def measured(connection: Any, now: datetime) -> Figures | None:
    """`measure` while the switch `github_mirror_reads` is on in the bound hub configuration, None while it is off or
    no configuration is bound (then no statement runs)."""
    from agent_hub.scheduler import settings  # noqa: PLC0415 - the bound configuration of the running hub

    known = settings.access()
    if known is None or not known.features.enabled(GITHUB_MIRROR_READS):
        return None
    return measure(connection, now)


def lines(found: Figures | None) -> list[str]:
    """The textfile's lines of the figures (module docstring); none without figures."""
    if found is None:
        return []
    return [
        "# HELP agent_hub_github_mirror_merge_events_total The synchronizer's merge state reads, by kind and name.",
        "# TYPE agent_hub_github_mirror_merge_events_total counter",
        *(
            f'agent_hub_github_mirror_merge_events_total{{kind="{kind}",name="{name}"}} {count}'
            for kind, name, count in found.events
        ),
        "# HELP agent_hub_github_mirror_merge_behind Stored GitHub deliveries the merge state walk has not read.",
        "# TYPE agent_hub_github_mirror_merge_behind gauge",
        f"agent_hub_github_mirror_merge_behind {found.behind}",
        "# HELP agent_hub_github_mirror_merge_due_seconds Age of the oldest due merge state read.",
        "# TYPE agent_hub_github_mirror_merge_due_seconds gauge",
        f"agent_hub_github_mirror_merge_due_seconds {found.due_seconds}",
    ]
