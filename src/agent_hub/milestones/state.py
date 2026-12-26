"""The state of a milestone, computed in one place (ADR-1049 section 3).

`decide(m, figures, now)` is the one rule that computes the state of a milestone and its reasons, from its figures
alone. `evaluate(m, prs, items, now)` counts the figures from the rows and adds what is missing: the milestone itself,
every write and the session operations call it with rows read in the same transaction. The milestone list and the job
`milestones.evaluate` give `decide` the figures the database counted (`agent_hub.milestones.service.counted`), and the
job evaluates a milestone whose state changed from its rows before it records the transition. No client computes a
state. `due_at` computes the due time of a target when it is written. `pr_state` names what became of a linked pull
request from what the platform keeps for its link row (the reads of `pr list`).

The rule, with `RISK = 72 hours`, in this order; the first that holds decides:

1. `cancelled_at` set: `cancelled`;
2. `reached_at` set: `reached` (latched);
3. at least one live pull request or item, every live pull request `merged` and every live item done: `reached`;
4. `now >= due_at`: `overdue`;
5. `now >= due_at - RISK` while something is live (a pull request or an item), or a live pull request is `closed` or
   `missing`: `at_risk`;
6. otherwise `open` - also a milestone with nothing live yet (reason `empty`): a new milestone is open, not at risk.

The reasons (`contracts/enums/milestone-reasons.json`) are every one that holds, in the order of `REASONS`; `reached`
and `cancelled` carry none. The shared vectors `contracts/vectors/milestones/state.json` hold a case on each side of
every boundary.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Any

from agent_hub.errors import HubError

RISK = timedelta(hours=72)
"""How long before its due time a milestone turns at risk: a weekend (ADR-1049 section 3)."""
OPEN, AT_RISK, OVERDUE, REACHED, CANCELLED = "open", "at_risk", "overdue", "reached", "cancelled"
STATES = (OPEN, AT_RISK, OVERDUE, REACHED, CANCELLED)
MERGED, CLOSED, MISSING, PR_OPEN = "merged", "closed", "missing", "open"
PR_STATES = (MERGED, CLOSED, MISSING, PR_OPEN)
REASONS = ("due_soon", "pr_closed", "pr_missing", "empty", "prs_open", "items_open")
"""The reason codes in their order (`contracts/enums/milestone-reasons.json`)."""
NOT_MERGED_ORDER = (CLOSED, MISSING, PR_OPEN)
"""The order of the pull requests that are not merged in every list (ADR-1049 section 7), then the merged ones."""
PR_RANK = {state: index for index, state in enumerate((*NOT_MERGED_ORDER, MERGED))}
"""The place of a state in that order."""


@dataclass(frozen=True)
class Milestone:
    """The times of a milestone the state reads."""

    due_at: datetime
    reached_at: datetime | None = None
    cancelled_at: datetime | None = None


@dataclass(frozen=True)
class Pr:
    """A live pull request of the milestone: the ID of its milestone row, its state (`PR_STATES`) and when it was
    added."""

    id: str
    state: str
    added_at: datetime


@dataclass(frozen=True)
class Item:
    """A live checklist item: its ID, position and whether it is done."""

    id: str
    position: int
    done: bool


@dataclass(frozen=True)
class State:
    """The state, its reasons and the figures of a milestone."""

    state: str
    reasons: tuple[str, ...]
    figures: dict[str, Any]
    missing: dict[str, list[str]]
    """The live pull requests that are not merged and the live items that are not done, by ID, in list order."""


def pr_state(*, exists: bool, outcome: str | None, watch: str | None) -> str:
    """What became of a linked pull request (ADR-1049 section 3): `missing` when its link row is gone, `merged` by the
    outcome or the watch, `closed` (without a merge) by either, `open` otherwise."""
    if not exists:
        return MISSING
    if MERGED in (outcome, watch):
        return MERGED
    if CLOSED in (outcome, watch):
        return CLOSED
    return PR_OPEN


def ordered_prs(prs: Sequence[Pr]) -> list[Pr]:
    """Pull requests not merged first (closed, missing, open), then merged, each by `added_at`, then ID."""
    return sorted(prs, key=lambda pr: (PR_RANK[pr.state], pr.added_at, pr.id))


def evaluate(m: Milestone, prs: Sequence[Pr], items: Sequence[Item], now: datetime, *, tasks: int = 0) -> State:
    """The state of a milestone at `now` from its live pull requests and items (module docstring); `tasks` is the
    number of its live tasks (a figure only: tasks do not decide)."""
    counts = {state: sum(1 for pr in prs if pr.state == state) for state in PR_STATES}
    given = figures(counts, len(items), sum(1 for item in items if item.done), tasks)
    missing = {
        "prs": [pr.id for pr in ordered_prs(prs) if pr.state != MERGED],
        "items": [item.id for item in sorted(items, key=lambda item: (item.position, item.id)) if not item.done],
    }
    state, reasons = decide(m, given, now)
    return State(state, reasons, given, missing)


def figures(prs: Mapping[str, int], items: int, done: int, tasks: int) -> dict[str, Any]:
    """The figures of a milestone: `prs` the number of its live pull requests per state (a state without one may be
    absent), `items` and `done` its live items and those done, `tasks` its live tasks."""
    counts = {state: prs.get(state, 0) for state in PR_STATES}
    return {
        "prs": {"total": sum(counts.values()), **counts},
        "items": {"total": items, "done": done},
        "tasks": {"total": tasks},
    }


def decide(m: Milestone, given: Mapping[str, Any], now: datetime) -> tuple[str, tuple[str, ...]]:
    """The state and its reasons from the figures alone (`figures`): the whole rule of section 3."""
    if m.cancelled_at is not None:
        return CANCELLED, ()
    if m.reached_at is not None:
        return REACHED, ()
    prs, items = given["prs"], given["items"]
    live = prs["total"] + items["total"]
    if live > 0 and prs[MERGED] == prs["total"] and items["done"] == items["total"]:
        return REACHED, ()
    holds = {
        "due_soon": now >= m.due_at - RISK,
        "pr_closed": prs[CLOSED] > 0,
        "pr_missing": prs[MISSING] > 0,
        "empty": live == 0,
        "prs_open": prs[PR_OPEN] > 0,
        "items_open": items["done"] < items["total"],
    }
    reasons = tuple(reason for reason in REASONS if holds[reason])
    if now >= m.due_at:
        return OVERDUE, reasons
    if (holds["due_soon"] and live > 0) or holds["pr_closed"] or holds["pr_missing"]:
        return AT_RISK, reasons
    return OPEN, reasons


def due_at(day: date, at: time | None, zone: tzinfo) -> datetime:
    """The due time of a target (ADR-1049 section 3): with a time the local time on `day` in `zone` - an ambiguous
    local time takes its first occurrence, one that does not exist is `400 request_invalid` at `/target/time` -;
    without one the first instant of the day after `day` in `zone` (the end of the target day). The result is in UTC
    (an aware time of the zone itself would compare unequal to the same instant across zones when it lies in a fold)."""
    if at is None:
        # midnight with fold 0: where the clock jumps over midnight, the instant of the jump, the first of the day
        return datetime.combine(day + timedelta(days=1), time(0), tzinfo=zone).astimezone(UTC)
    found = datetime.combine(day, at, tzinfo=zone).astimezone(UTC)  # fold 0: the first occurrence
    if found.astimezone(zone).replace(tzinfo=None) != datetime.combine(day, at):
        raise HubError("request_invalid", detail={"pointers": ["/target/time"]})
    return found
