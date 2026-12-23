"""What an operator sees of the mirror (ADR-2032 S3a; plan section 8 package S3, "Measurement after the release").

`measure(connection, now)` reads the figures of the mirror (`Figures`), and `lines(found)` gives them as the lines of
the hub's textfile (`agent_hub.storage.textfile`, 08-monitoring.md section 3), which the job `storage.textfile` writes
only while the switch `github_mirror` is on (`measured`; no statement of the mirror runs while it is off):

| Metric | Type | Labels |
|---|---|---|
| `agent_hub_github_mirror_position` | gauge | - (the `seq` of the last projected delivery) |
| `agent_hub_github_mirror_behind` | gauge | - (stored deliveries not projected yet) |
| `agent_hub_github_mirror_lag_seconds` | gauge | - (age of the oldest delivery not projected yet; 0 without one) |
| `agent_hub_github_mirror_deliveries_total` | counter | `outcome`, `name` (`DELIVERY_OUTCOMES`; event or action) |
| `agent_hub_github_mirror_ties_total` | counter | `table` (ties the order rule settled by the larger digest) |
| `agent_hub_github_mirror_reasons_open` | gauge | `kind`, `cause` (open reasons of the objects; note 1) |
| `agent_hub_github_mirror_differences` | gauge | `subject`, `cause` (current differences of the comparison) |
| `agent_hub_github_mirror_differences_total` | counter | `subject`, `cause` (each change of a row to a difference) |

Note 1: a reason of kind `delivery` (no object readable) is recorded closed (`agent_hub.ghmirror.store.record_reason`):
it is counted with its delivery's outcome in `agent_hub_github_mirror_deliveries_total` and is no open reason.

The differences per day by cause are the rows of `hub.gh_count` with the outcome `pull` or `review`, and the
projector's lag is `agent_hub_github_mirror_lag_seconds`: the two measurements the plan names for S3. The operator page
`GET /v1/platform/github-mirror` of package S1 shows the same `Figures` once both are on `develop` (`as_dict`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from agent_hub.features import GITHUB_MIRROR

POSITION = (
    "SELECT p.seq, (SELECT max(r.seq) FROM hub.github_delivery_raw r),"
    " (SELECT r.received_at FROM hub.github_delivery_raw r WHERE r.seq > p.seq ORDER BY r.seq LIMIT 1)"
    " FROM hub.gh_position p WHERE p.name = 'projector'"
)
COUNTS = "SELECT outcome, name, sum(count) FROM hub.gh_count GROUP BY outcome, name ORDER BY outcome, name"
REASONS = (
    "SELECT kind, cause, count(*) FROM hub.gh_sync_reason WHERE closed_at IS NULL GROUP BY kind, cause"
    " ORDER BY kind, cause"
)
DIFFERENCES = (
    "SELECT subject, cause, count(*) FROM hub.gh_compare WHERE cause <> 'equal' GROUP BY subject, cause"
    " ORDER BY subject, cause"
)
STATEMENTS = (POSITION, COUNTS, REASONS, DIFFERENCES)
DELIVERY_OUTCOMES = ("projected", "skipped", "failed", "unreadable")
SUBJECTS = ("pull", "review")


@dataclass(frozen=True)
class Figures:
    """The mirror's figures (module docstring)."""

    position: int
    behind: int
    lag_seconds: float
    deliveries: tuple[tuple[str, str, int], ...]
    ties: tuple[tuple[str, int], ...]
    reasons: tuple[tuple[str, str, int], ...]
    differences: tuple[tuple[str, str, int], ...]
    found: tuple[tuple[str, str, int], ...]

    def as_dict(self) -> dict[str, Any]:
        """The figures as the operator page shows them."""
        return {
            "position": self.position,
            "behind": self.behind,
            "lag_seconds": self.lag_seconds,
            "deliveries": [{"outcome": o, "name": n, "count": c} for o, n, c in self.deliveries],
            "ties": [{"table": t, "count": c} for t, c in self.ties],
            "reasons": [{"kind": k, "cause": c, "count": n} for k, c, n in self.reasons],
            "differences": [{"subject": s, "cause": c, "count": n} for s, c, n in self.differences],
            "differences_found": [{"subject": s, "cause": c, "count": n} for s, c, n in self.found],
        }


def measure(connection: Any, now: datetime) -> Figures:
    """The figures of the mirror at `now`."""
    position, newest, oldest = connection.execute(POSITION).fetchone()
    counted = [(str(o), str(n), int(c)) for o, n, c in connection.execute(COUNTS).fetchall()]
    reasons = [(str(k), str(c), int(n)) for k, c, n in connection.execute(REASONS).fetchall()]
    differences = [(str(s), str(c), int(n)) for s, c, n in connection.execute(DIFFERENCES).fetchall()]
    return Figures(
        int(position),
        max(int(newest or 0) - int(position), 0),
        0.0 if oldest is None else round(max((now - oldest).total_seconds(), 0.0), 3),
        tuple(item for item in counted if item[0] in DELIVERY_OUTCOMES),
        tuple((name, count) for outcome, name, count in counted if outcome == "tie"),
        tuple(reasons),
        tuple(differences),
        tuple(item for item in counted if item[0] in SUBJECTS),
    )


def measured(connection: Any, now: datetime) -> Figures | None:
    """`measure` while the switch `github_mirror` is on in the bound hub configuration, None while it is off or no
    configuration is bound (then no statement runs)."""
    from agent_hub.scheduler import settings  # noqa: PLC0415 - the bound configuration of the running hub

    known = settings.access()
    if known is None or not known.features.enabled(GITHUB_MIRROR):
        return None
    return measure(connection, now)


def lines(found: Figures | None) -> list[str]:
    """The textfile's lines of the figures (module docstring); none without figures."""
    if found is None:
        return []
    return [
        "# HELP agent_hub_github_mirror_position The seq of the last stored GitHub delivery the mirror projected.",
        "# TYPE agent_hub_github_mirror_position gauge",
        f"agent_hub_github_mirror_position {found.position}",
        "# HELP agent_hub_github_mirror_behind Stored GitHub deliveries the mirror has not projected yet.",
        "# TYPE agent_hub_github_mirror_behind gauge",
        f"agent_hub_github_mirror_behind {found.behind}",
        "# HELP agent_hub_github_mirror_lag_seconds Age of the oldest stored delivery the mirror has not projected.",
        "# TYPE agent_hub_github_mirror_lag_seconds gauge",
        f"agent_hub_github_mirror_lag_seconds {found.lag_seconds}",
        "# HELP agent_hub_github_mirror_deliveries_total Stored GitHub deliveries the projector took, by outcome.",
        "# TYPE agent_hub_github_mirror_deliveries_total counter",
        *(
            f'agent_hub_github_mirror_deliveries_total{{outcome="{outcome}",name="{name}"}} {count}'
            for outcome, name, count in found.deliveries
        ),
        "# HELP agent_hub_github_mirror_ties_total Ties of the mirror's order rule, by table.",
        "# TYPE agent_hub_github_mirror_ties_total counter",
        *(f'agent_hub_github_mirror_ties_total{{table="{table}"}} {count}' for table, count in found.ties),
        "# HELP agent_hub_github_mirror_reasons_open Open reasons of the mirror, by kind and cause.",
        "# TYPE agent_hub_github_mirror_reasons_open gauge",
        *(
            f'agent_hub_github_mirror_reasons_open{{kind="{kind}",cause="{cause}"}} {count}'
            for kind, cause, count in found.reasons
        ),
        "# HELP agent_hub_github_mirror_differences Current differences of the mirror to the pull reader.",
        "# TYPE agent_hub_github_mirror_differences gauge",
        *(
            f'agent_hub_github_mirror_differences{{subject="{subject}",cause="{cause}"}} {count}'
            for subject, cause, count in found.differences
        ),
        "# HELP agent_hub_github_mirror_differences_total Differences of the mirror to the pull reader, each once.",
        "# TYPE agent_hub_github_mirror_differences_total counter",
        *(
            f'agent_hub_github_mirror_differences_total{{subject="{subject}",cause="{cause}"}} {count}'
            for subject, cause, count in found.found
        ),
    ]
