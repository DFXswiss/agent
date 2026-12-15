"""The rule that holds a main session by its task's urgency while the free subscription quota of its organization is low
(ADR-1148 sections 2 and 3).

`judge(connection, subject, on=..., platform=...)` reads and decides; it writes nothing
(`agent_hub.urgency.store.record` writes what it decided). The decision of a session's access
(`agent_hub.models.access`) lays the verdict over the order the walk gave: a held order keeps the access of the walk
with the wait `{until, dfx_choice: false}` and the reason `REASON`.

- **Who is held** (section 2): the main session (depth 0) of a task whose walk gives it an access of the organization's
  subscriptions (`source` `shared` or `file`) without a wait, on a runner that carries the access orders out
  (`obeys`), and never the hosted orchestrator (`Subject.pooled`). A session on the owner's own subscription or API
  key, on DFX access, in the relay form, a subagent, and a task of urgency `urgent` are never held.
- **When** (section 3): held while the figure of the session's variant (`org_figure`: `summary.org_figure` over
  `summary.org_rows`; `fable` for a session on a model of that family) is strictly below the threshold of its task's
  urgency (`THRESHOLDS`). An open hold is released once the figure is at the threshold of the task's current urgency or
  above and the hold lasted at least `HOLD_MIN` (cause `figure`); at once, whatever the minimum hold, with the cause
  `urgency` in the decision made for a raise of the task's urgency (`Subject.raised_from`, trigger `TRIGGER`) when the
  figure reaches the new urgency's threshold, and whenever the task is `urgent`; `no_figure` when the organization has
  no figure (fail open: without a figure nothing is held), `switch_off` when the feature is off, `access` when the walk
  no longer gives the session an access of the organization's subscriptions (or it is no session of section 2 any
  more), and `quota_wait` when the walk gives it a wait of its own. Every other look - the placement, a decision made
  again for another trigger, the periodic review - ends a hold by the figure only with the minimum hold, also after a
  raise: the immediate release belongs to the change of the urgency itself.
- **Until** (section 4 point 2): `until` of a held order is the time of the hub's next look, `access.recheck(now,
  HOLD_NEXT, waiting)`, which keeps its time while it lies ahead; it is no release time.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID

import psycopg

from agent_hub.features import URGENCY_QUOTA_PAUSE
from agent_hub.log.platform import PlatformState
from agent_hub.scheduler import settings as bound
from agent_hub.subscriptions import summary

if TYPE_CHECKING:
    from agent_hub.subscriptions.summary import OrgFigure
    from agent_hub.urgency.store import OpenHold

Connection = psycopg.Connection[Any]
THRESHOLDS: dict[str, float] = {"low": 10.0, "normal": 6.0, "high": 3.0}
"""The threshold of each urgency in percent (the owner's rule); `urgent` has none and is never held."""
URGENCIES = ("low", "normal", "high", "urgent")
"""The urgencies of a task from the lowest to the highest (`agent_hub.tasks.fields.URGENCIES`)."""
HOLD_MIN = timedelta(minutes=15)
"""The shortest hold the figure ends (section 3 point 2): a figure that moves around the threshold pauses and continues
a session at most once in this time."""
HOLD_NEXT = timedelta(minutes=15)
"""The time of the hub's next look at a held session (`until` of its order, section 4 point 2)."""
REASON = "urgency_hold"
"""The reason of a held order (`cause.reason`, `hub.access_decision.reason`)."""
TRIGGER = "urgency"
"""The trigger of the decision made again after a change of a task's urgency (`agent_hub.urgency.task_fields`)."""
FIGURE, URGENCY, NO_FIGURE, SWITCH_OFF, ACCESS, QUOTA_WAIT, ENDED = CAUSES = (
    "figure",
    "urgency",
    "no_figure",
    "switch_off",
    "access",
    "quota_wait",
    "ended",
)
"""Why a hold ended (section 6 point 2; `hub.urgency_hold.release_cause`, the audit `session.urgency_released`)."""
POOLED = frozenset({"shared", "file"})
"""The sources of an order on the organization's subscriptions (`agent_hub.models.access.SHARED`, `FILE`)."""
GENERAL, FABLE = "general", "fable"
"""The variants of a figure (ADR-091 section 3a)."""

Figure = Callable[[Connection, UUID, datetime, "PlatformState | None", bool], "OrgFigure | None"]
"""How the rule reads the figure of an organization: `(connection, org, now, platform, fable)`."""
Platform = Callable[[Connection], "PlatformState | None"]
"""The verified platform state of a pass (`agent_hub.models.access.Verified`)."""


def org_figure(
    connection: Connection, org: UUID, now: datetime, platform: PlatformState | None, fable: bool
) -> OrgFigure | None:
    """The figure of an organization in one variant, as `agent_hub.subscriptions.summary` computes it (ADR-1148
    section 1: the one place of the figure); None without one."""
    rows = summary.org_rows(connection, org, now, platform)
    found: OrgFigure | None = summary.org_figure(rows, now, fable=fable)
    return found


def org_figures(
    connection: Connection, org: UUID, now: datetime, platform: PlatformState | None
) -> tuple[OrgFigure | None, OrgFigure | None]:
    """The figures of an organization in both variants, `(general, fable)`, over its rows read once."""
    rows = summary.org_rows(connection, org, now, platform)
    general: OrgFigure | None = summary.org_figure(rows, now, fable=False)
    fable: OrgFigure | None = summary.org_figure(rows, now, fable=True)
    return general, fable


class Figures:
    """The figures of the organizations for the decisions of one pass or request: each organization's rows are read
    and both variants computed once (`org_figures`), however many of its sessions the pass decides for (ADR-1191
    section 4). A `Figure` (`judge`'s `figure`); a new one per pass, so every decision still reads a figure computed
    in its own request (never the stored one of `hub.urgency_figure`)."""

    def __init__(self) -> None:
        self._found: dict[UUID, tuple[OrgFigure | None, OrgFigure | None]] = {}

    def both(
        self, connection: Connection, org: UUID, now: datetime, platform: PlatformState | None
    ) -> tuple[OrgFigure | None, OrgFigure | None]:
        """`(general, fable)` of `org`, computed at the first ask of this pass."""
        if org not in self._found:
            self._found[org] = org_figures(connection, org, now, platform)
        return self._found[org]

    def __call__(
        self, connection: Connection, org: UUID, now: datetime, platform: PlatformState | None, fable: bool
    ) -> OrgFigure | None:
        general, fabled = self.both(connection, org, now, platform)
        return fabled if fable else general


@dataclass(frozen=True)
class Subject:
    """A session as far as the rule depends on it: its task, the organization whose subscriptions it may use, its
    depth, whether it is the hosted orchestrator and whether its runner obeys the access orders; its task's urgency,
    whether it runs a model of the Fable family, the source of the order the walk gave it (`own`, `shared`, `file`;
    None for DFX access and without an access), whether that order waits of its own (`waits`), the hub time and until
    when its current order waits (`waiting`, for `recheck`), and the urgency the task had before the change of its
    urgency this decision is made for (`raised_from`, only when the change raised it)."""

    session: UUID
    task: UUID
    org: UUID
    depth: int
    hosted: bool
    obeys: bool
    urgency: str
    fable: bool
    source: str | None
    waits: bool
    now: datetime
    waiting: datetime | None = None
    raised_from: str | None = None
    """The urgency before the change of the task's urgency this decision is made for, when that change raised it to
    `urgency` (`agent_hub.urgency.task_fields`, trigger `TRIGGER`); None for every other look - only then may the
    figure end an open hold before `HOLD_MIN` (module docstring)."""

    @property
    def variant(self) -> str:
        """The variant of the figure the session draws on (section 1 point 3)."""
        return FABLE if self.fable else GENERAL

    @property
    def pooled(self) -> bool:
        """The session is one the rule may hold (section 2), whatever the figure, the urgency and a wait."""
        return self.depth == 0 and not self.hosted and self.obeys and self.source in POOLED


@dataclass(frozen=True)
class Verdict:
    """What the rule decided for a session: whether it is held (`hold`, with the time of the next look, `until`), the
    cause when an open hold ends (`cause`), the urgency and its threshold (None for `urgent`), the variant and the
    figure it read (`free_percent`, `measured_at`; None when it read none), and the open hold it found (`opened`)."""

    hold: bool
    until: datetime | None
    cause: str | None
    urgency: str
    threshold: float | None
    variant: str
    free_percent: float | None
    measured_at: datetime | None
    opened: OpenHold | None

    @property
    def differs(self) -> bool:
        """The verdict changes what the hub keeps: a hold begins, or the open one ends (`store.record`)."""
        return self.hold != (self.opened is not None)


def enabled() -> bool:
    """Whether the feature `urgency_quota_pause` is on in the bound hub configuration (section 9 point 2); off before
    the first binding."""
    known = bound.access()
    return known is not None and known.features.enabled(URGENCY_QUOTA_PAUSE)


def raised(before: str, after: str) -> bool:
    """`after` is a higher urgency than `before`."""
    return URGENCIES.index(after) > URGENCIES.index(before)


def _verdict(subject: Subject, opened: OpenHold | None, **found: Any) -> Verdict:
    values: dict[str, Any] = {
        "hold": False,
        "until": None,
        "cause": None,
        "urgency": subject.urgency,
        "threshold": THRESHOLDS.get(subject.urgency),
        "variant": subject.variant,
        "free_percent": None,
        "measured_at": None,
        "opened": opened,
    }
    values.update(found)
    return Verdict(**values)


def _release(opened: OpenHold, subject: Subject, free: float, threshold: float) -> str | None:
    """The cause the figure `free` ends the open hold with at the threshold of the task's current urgency, None while
    the hold stands (module docstring): at once in the decision made for a raise of the urgency, else after the
    minimum hold."""
    if free < threshold:
        return None
    if subject.raised_from is not None and raised(subject.raised_from, subject.urgency):
        return URGENCY
    if subject.now - opened.held_at >= HOLD_MIN:
        return FIGURE
    return None


def _fixed(subject: Subject, on: bool) -> str | None:
    """The cause that decides without a figure (module docstring): the switch, a session of no hold, a wait of its own,
    and `urgent`; None when the figure decides."""
    if not on:
        return SWITCH_OFF
    if not subject.pooled:
        return ACCESS
    if subject.waits:
        return QUOTA_WAIT
    return URGENCY if subject.urgency not in THRESHOLDS else None


def judge(
    connection: Connection,
    subject: Subject,
    *,
    on: bool,
    platform: Platform,
    figure: Figure = org_figure,
) -> Verdict:
    """The verdict of the rule for `subject` (module docstring); it reads and writes nothing else. `on`: the feature
    is on; `platform`: the verified platform state of the pass; `figure`: how the figure is read (`org_figure`; a test
    may give its own)."""
    from agent_hub.models.access import recheck  # noqa: PLC0415 - the decision of the access imports this module
    from agent_hub.urgency.store import open_hold  # noqa: PLC0415 - the store imports this module

    opened = open_hold(connection, subject.session)
    cause = _fixed(subject, on)
    threshold = THRESHOLDS.get(subject.urgency)
    if cause is not None or threshold is None:
        return _verdict(subject, opened, cause=None if opened is None else cause)
    found = figure(connection, subject.org, subject.now, platform(connection), subject.fable)
    if found is None:
        return _verdict(subject, opened, cause=None if opened is None else NO_FIGURE)
    read = {"free_percent": found.free_percent, "measured_at": found.measured_at}
    if opened is not None:
        released = _release(opened, subject, found.free_percent, threshold)
        if released is not None:
            return _verdict(subject, opened, cause=released, **read)
    elif found.free_percent >= threshold:
        return _verdict(subject, opened, **read)
    return _verdict(subject, opened, hold=True, until=recheck(subject.now, HOLD_NEXT, subject.waiting), **read)
