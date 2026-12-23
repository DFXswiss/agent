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
| `agent_hub_github_mirror_rebuild` | gauge | `state` (`REBUILD_STATES`; 1 for the state of a rebuild, 0 else; note 2) |
| `agent_hub_github_mirror_answers_total` | counter | `name` (S4: answers to V1, V4 and V5; note 3) |

Note 1: a reason of kind `delivery` (no object readable) is recorded closed (`agent_hub.ghmirror.store.record_reason`):
it is counted with its delivery's outcome in `agent_hub_github_mirror_deliveries_total` and is no open reason.

Note 2: during a rebuild (`agent_hub.ghmirror.rebuild`) the position goes back to 0 when the clearing ends, so
`agent_hub_github_mirror_behind` jumps to every stored delivery and falls again as the replay walks, and
`agent_hub_github_mirror_lag_seconds` (the route's `lag_seconds`) jumps to the age of the oldest stored delivery and
falls with the replay, back to that of the newest not projected delivery - 0 without one - when the replay ended; the
comparison pauses, so `agent_hub_github_mirror_differences` keeps its values from before the rebuild until the replay
ended. No alert rule reads these gauges; one that does is held while `agent_hub_github_mirror_rebuild` names a state
other than `none`.

Note 3 (ADR-2032 S4): while the switch `github_mirror_checks_model` is on, every stored delivery of `check_run`,
`workflow_run` and `workflow_job` is counted by what it answers to the questions V1, V4 and V5 of webhook-facts.md
(`agent_hub.ghmirror.checks.answers`, outcome `answer` of `hub.gh_count`), so an operator reads the answers from the
figures without a query of the stored bodies. The comparison of S4 adds the subjects `check` and `ci`.

The differences per day by cause are the rows of `hub.gh_count` with the outcome `pull`, `review`, `check` or `ci`,
and the projector's lag is `agent_hub_github_mirror_lag_seconds`: the two measurements the plan names for S3. The
operator page `GET /v1/platform/github-mirror` of package S1 shows the same `Figures` as its field `mirror` while the
switch `github_mirror` is on (`as_dict`, `agent_hub.deliveryledger.routes`); there the outcomes by name are cut at
`MAX_DELIVERIES` (`deliveries_truncated`), since a skipped delivery is counted by the name of any event GitHub sends.

`measure` runs two statements whatever the mirror holds: the projector's position by the keys of `hub.gh_position` and
`hub.github_delivery_raw`, and the running totals of `hub.gh_total` (`agent_hub.ghmirror.totals`: at most
`totals.ROWS_MAX` rows, moved by the statements that change the counted rows). No figure counts rows of `hub.gh_count`,
`hub.gh_compare` or `hub.gh_sync_reason`; the names of an outcome beyond `totals.NAMES_MAX` are shown as `other`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from agent_hub.features import GITHUB_MIRROR
from agent_hub.ghmirror import totals

POSITION = (
    "SELECT p.seq, (SELECT max(r.seq) FROM hub.github_delivery_raw r),"
    " (SELECT r.received_at FROM hub.github_delivery_raw r WHERE r.seq > p.seq ORDER BY r.seq LIMIT 1),"
    " p.rebuild_requested_at IS NOT NULL, p.clearing, p.replay_until IS NOT NULL"
    " FROM hub.gh_position p WHERE p.name = 'projector'"
)
REBUILD_STATES = ("none", "requested", "clearing", "replaying")
"""The states of a rebuild of the mirror by its projector (`agent_hub.ghmirror.rebuild`), the fixed label set of
`agent_hub_github_mirror_rebuild`: none runs, an operator requested one, the projector empties the tables, the projector
replays the stored deliveries up to the position it had."""
TOTALS = totals.READ
"""The running totals of the counts, the open reasons and the comparison's rows (`agent_hub.ghmirror.totals`): at most
`totals.ROWS_MAX` rows, whatever the counted tables hold."""
STATEMENTS = (POSITION, TOTALS)
DELIVERY_OUTCOMES = ("failed", "unreadable", "projected", "skipped")
"""The outcomes of a delivery in the order the figures name them: the failures first and the skipped events last, so
the cut of the operator page (`MAX_DELIVERIES`) takes the tail of the skipped names - a skipped delivery is counted by
the name of any event GitHub sends - and never a failure."""
SUBJECTS = ("pull", "review", "check", "ci")
MAX_DELIVERIES = 100
"""The outcomes by name the operator page shows at most (`Figures.as_dict`), in the order of `DELIVERY_OUTCOMES` and
then by name; the textfile names every one."""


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
    rebuild: str = "none"
    """The state of a rebuild, one of `REBUILD_STATES`."""
    answers: tuple[tuple[str, int], ...] = ()
    """The answers to V1, V4 and V5 by name (note 3)."""

    def as_dict(self) -> dict[str, Any]:
        """The figures as the operator page shows them, the outcomes by name cut at `MAX_DELIVERIES` - the tail of the
        skipped names first, never a failure while fewer than `MAX_DELIVERIES` failures and projections are named."""
        return {
            "position": self.position,
            "behind": self.behind,
            "lag_seconds": self.lag_seconds,
            "deliveries": [{"outcome": o, "name": n, "count": c} for o, n, c in self.deliveries[:MAX_DELIVERIES]],
            "deliveries_truncated": len(self.deliveries) > MAX_DELIVERIES,
            "ties": [{"table": t, "count": c} for t, c in self.ties],
            "reasons": [{"kind": k, "cause": c, "count": n} for k, c, n in self.reasons],
            "differences": [{"subject": s, "cause": c, "count": n} for s, c, n in self.differences],
            "differences_found": [{"subject": s, "cause": c, "count": n} for s, c, n in self.found],
            "answers": [{"name": a, "count": n} for a, n in self.answers],
            "rebuild": self.rebuild,
        }


def rebuild_state(requested: bool, clearing: bool, replaying: bool) -> str:
    """The state of a rebuild (`REBUILD_STATES`): the clearing first - it starts with a replay's end set -, then a
    request not taken yet (also one that starts a running rebuild again), then the replay."""
    if clearing:
        return "clearing"
    if requested:
        return "requested"
    return "replaying" if replaying else "none"


def measure(connection: Any, now: datetime) -> Figures:
    """The figures of the mirror at `now`."""
    position, newest, oldest, requested, clearing, replaying = connection.execute(POSITION).fetchone()
    rows = [(str(f), str(a), str(b), int(n)) for f, a, b, n in connection.execute(TOTALS).fetchall()]
    counted = [(a, b, n) for f, a, b, n in rows if f == "count"]
    reasons = [(a, b, n) for f, a, b, n in rows if f == "reason"]
    differences = [(a, b, n) for f, a, b, n in rows if f == "difference" and b != "equal"]
    return Figures(
        int(position),
        max(int(newest or 0) - int(position), 0),
        0.0 if oldest is None else round(max((now - oldest).total_seconds(), 0.0), 3),
        tuple(
            sorted(
                (item for item in counted if item[0] in DELIVERY_OUTCOMES),
                key=lambda item: (DELIVERY_OUTCOMES.index(item[0]), item[1]),
            )
        ),
        tuple((name, count) for outcome, name, count in counted if outcome == "tie"),
        tuple(reasons),
        tuple(differences),
        tuple(item for item in counted if item[0] in SUBJECTS),
        rebuild_state(bool(requested), bool(clearing), bool(replaying)),
        tuple((name, count) for outcome, name, count in counted if outcome == "answer"),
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
        "# HELP agent_hub_github_mirror_rebuild The state of a rebuild of the mirror by its projector (1: the state).",
        "# TYPE agent_hub_github_mirror_rebuild gauge",
        *(
            f'agent_hub_github_mirror_rebuild{{state="{state}"}} {int(state == found.rebuild)}'
            for state in REBUILD_STATES
        ),
        "# HELP agent_hub_github_mirror_answers_total Check and workflow deliveries by their answer (V1, V4, V5).",
        "# TYPE agent_hub_github_mirror_answers_total counter",
        *(f'agent_hub_github_mirror_answers_total{{name="{name}"}} {count}' for name, count in found.answers),
    ]
