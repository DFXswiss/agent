"""The rule that holds a main session by its task's urgency while the free subscription quota of its organization is low
(ADR-1148 sections 2 and 3).

`judge(connection, subject, on=...)` reads and decides; it writes nothing
(`agent_hub.urgency.store.record` writes what it decided). The decision of a session's access
(`agent_hub.models.access`) lays the verdict over the order the walk gave: a held order keeps the access of the walk
with the wait `{until, dfx_choice: false}` and the reason `REASON`.

- **Who is held** (section 2): the main session (depth 0) of a task whose walk gives it an access of the organization's
  subscriptions (`source` `shared` or `file`) without a wait, on a runner that carries the access orders out
  (`obeys`), and never the hosted orchestrator (`Subject.pooled`). A session on the owner's own subscription or API
  key (also in the relay form), on DFX access, a subagent, and a task of urgency `urgent` are never held; nor, while
  the switch `open_pull_guard` is on, the session of a task that works on an open pull request waiting for no person
  (ADR-1517, "Never paused"; released with the cause `open_pull`). A session on the organization's subscription is
  held in the relay form too: the form changes who opens the record, not whose quota the session draws on.
- **By which figure** (section 1): one rule for the subscriptions of every agent program, kept per quota a session can
  draw on (`VARIANTS`) - `general` and, for a session on a model of that family, `fable` over the subscriptions of the
  first program, and the family of a further program over the organization's subscriptions of that family. A session is
  judged by the variant it draws on (`Subject.variant`), so it is neither held while its own program has plenty of free
  quota because another one is used up, nor runs on while its own is used up because another one is free.
- **When** (section 3): held while the kept figure of the session's variant (`kept_figure`: the row of
  `hub.urgency_figure` the job `urgency.sweep` keeps with `org_figures`, `summary.org_figure` over `summary.org_rows`,
  at most `STALE` old) is strictly below the threshold of its task's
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

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID

import psycopg

from agent_hub.features import URGENCY_QUOTA_PAUSE
from agent_hub.log.platform import PlatformState
from agent_hub.scheduler import settings as bound
from agent_hub.subscriptions import summary
from agent_hub.subscriptions.shared import ORG_PROGRAM_FAMILIES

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
FIGURE, URGENCY, NO_FIGURE, SWITCH_OFF, ACCESS, QUOTA_WAIT, ENDED, OPEN_PULL = CAUSES = (
    "figure",
    "urgency",
    "no_figure",
    "switch_off",
    "access",
    "quota_wait",
    "ended",
    "open_pull",
)
"""Why a hold ended (section 6 point 2; `hub.urgency_hold.release_cause`, the audit `session.urgency_released`)."""
POOLED = frozenset({"shared", "file"})
"""The sources of an order on the organization's subscriptions (`agent_hub.models.access.SHARED`, `FILE`)."""
GENERAL, FABLE = "general", "fable"
"""The variants of the first program's figure (ADR-091 section 3a)."""
VARIANTS = (GENERAL, FABLE, *sorted(ORG_PROGRAM_FAMILIES.values()))
"""Every variant of an organization's figure: the quotas its sessions can draw on, a further program's by the name of
its family (module docstring; the checks of `hub.urgency_figure.variant` and `hub.urgency_hold.variant`)."""

STALE = timedelta(minutes=5)
"""How old a kept figure may be for the rule and the reads (five missed passes of the job `urgency.sweep`, which keeps
it every 60 s): an older one is no figure - nothing is held by it, and an open hold ends with the cause `no_figure`."""

Figure = Callable[[Connection, UUID, datetime, str], "OrgFigure | None"]
"""How the rule reads the figure of an organization: `(connection, org, now, variant)`."""
OrgFigures = dict[str, "OrgFigure | None"]
"""The figures of an organization by variant, every one of `VARIANTS`."""
Held = Callable[[Connection, UUID], "OpenHold | None"]
"""How the rule reads the open hold of a session: `(connection, session)`."""

KEPT = "SELECT variant, free_percent, measured_at FROM hub.urgency_figure WHERE org_id = %s AND computed_at > %s"
"""The kept figures of an organization computed within `STALE` (the primary key of `hub.urgency_figure`)."""


DEVICES = (
    "SELECT DISTINCT s.device_id FROM hub.session s"
    " WHERE s.state NOT IN ('stopped', 'failed') AND s.org_id = %(org)s AND s.depth = 0 AND s.device_id IS NOT NULL"
)
"""The devices of the organization's live main sessions: each may be held at its next decision (section 2), also a
session whose first order is not recorded yet, and an open hold belongs to such a session. The literal state list is
the predicate of the partial index `session_live` (migration `20261215134311_session_live`), so the statement reads
only the live sessions of the hub, never the ended history of the organization (rule E-87)."""


def org_rows(
    connection: Connection, org: UUID, now: datetime, platform: PlatformState | None, *, admin: bool = False
) -> list[summary.Row]:
    """The subscriptions the figures of an organization count (ADR-1148 section 1). Only those its sessions can run on
    count (amendment of 2026-12-21): with a live main session on a device, the further subscriptions whose owner's
    records one of these devices opens (`DEVICES`, `summary.org_rows` with `devices`) - a subscription none of them
    opens is no quota of theirs (the incident of 2026-12-21: three subscriptions no task could use raised the figure to
    100 %); without one, every subscription as before, since no session is decided then. `admin`: the switch
    `admin_private_accesses` (`summary.org_rows`, ADR-1907)."""
    devices = [UUID(str(row[0])) for row in connection.execute(DEVICES, {"org": org}).fetchall()]
    # the admin organizations are asked only while the switch is on; off, the call is the former one
    if admin:
        return summary.org_rows(connection, org, now, platform, devices or None, admin=True)
    return summary.org_rows(connection, org, now, platform, devices or None)


def variant_rows(rows: Sequence[summary.Row], variant: str) -> list[summary.Row]:
    """The rows of `org_rows` the figure of `variant` is the mean of, as `summary.org_figure` counts them: a row counts
    in the variant named like its provider, else in `GENERAL` and `FABLE`."""
    quota = GENERAL if variant == FABLE else variant
    own = [row for row in rows if quota == (row.provider if row.provider in VARIANTS else GENERAL)]
    return [row for row in summary.for_fable(own, variant == FABLE) if row.category == summary.WORKSPACE]


def org_figures(
    connection: Connection, org: UUID, now: datetime, platform: PlatformState | None, *, admin: bool = False
) -> OrgFigures:
    """The figures of an organization in every variant (`VARIANTS`) over its rows read once (`org_rows`), as
    `agent_hub.subscriptions.summary` computes them (ADR-1148 section 1: the one place of the figure); the job
    `urgency.sweep` keeps them (`agent_hub.urgency.store.live_figures`)."""
    rows = org_rows(connection, org, now, platform, admin=admin)
    return {
        GENERAL: summary.org_figure(rows, now, fable=False),
        FABLE: summary.org_figure(rows, now, fable=True),
        **{
            family: summary.org_figure(rows, now, fable=False, provider=family)
            for family in ORG_PROGRAM_FAMILIES.values()
        },
    }


class Figures:
    """The figures the job `urgency.sweep` computes: each organization's rows are read and every variant computed
    once (`org_figures`) per pass, however often the pass asks (`agent_hub.urgency.store.live_figures`)."""

    def __init__(self, *, admin: bool = False) -> None:
        self._found: dict[UUID, OrgFigures] = {}
        self.admin = admin
        """The switch `admin_private_accesses` (`org_figures`, ADR-1907)."""

    def of(self, connection: Connection, org: UUID, now: datetime, platform: PlatformState | None) -> OrgFigures:
        """The figures of `org` by variant, computed at the first ask of this pass."""
        if org not in self._found:
            if self.admin:
                self._found[org] = org_figures(connection, org, now, platform, admin=True)
            else:
                self._found[org] = org_figures(connection, org, now, platform)
        return self._found[org]


class Kept:
    """The kept figures of the organizations for the decisions of one pass or request (ADR-1148 section 1 point 4): a
    decision computes no figure (ADR-1191 section 4), it reads the row of `hub.urgency_figure` that the job keeps -
    each organization's rows once per pass, however many of its sessions the pass decides for. A figure computed
    before `STALE`, a missing row and a null figure are no figure (fail open). A `Figure` (`judge`'s `figure`)."""

    def __init__(self) -> None:
        self._found: dict[UUID, dict[str, OrgFigure]] = {}

    def __call__(self, connection: Connection, org: UUID, now: datetime, variant: str) -> OrgFigure | None:
        if org not in self._found:
            rows = connection.execute(KEPT, (org, now - STALE)).fetchall()
            self._found[org] = {
                str(kept): summary.OrgFigure(float(free), measured, 0)
                for kept, free, measured in rows
                if free is not None
            }
        return self._found[org].get(variant)


def kept_figure(connection: Connection, org: UUID, now: datetime, variant: str) -> OrgFigure | None:
    """The kept figure of `org` in one variant for a single decision (`Kept` of its own)."""
    return Kept()(connection, org, now, variant)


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
    figure_org: UUID | None = None
    """The organization whose figure judges the session when it is not `org` (ADR-1907: a session of an admin's
    private organization on a subscription of an organization its owner is an active admin of,
    `agent_hub.models.access.figure_org`); None for every other session. `org` stays the organization of the session's
    hold (`hub.urgency_hold.org_id`)."""
    family: str | None = None
    """The family of the further agent program the session is pinned to, None for a session of the first program."""

    @property
    def judged_by(self) -> UUID:
        """The organization whose figure the rule reads (`figure_org`, else `org`)."""
        return self.org if self.figure_org is None else self.figure_org

    @property
    def variant(self) -> str:
        """The variant of the figure the session draws on (section 1 point 3; `VARIANTS`)."""
        return self.family or (FABLE if self.fable else GENERAL)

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
    figure: Figure = kept_figure,
    held: Held | None = None,
    orchestrator: Callable[[], bool] | None = None,
    open_pull: Callable[[], bool] | None = None,
) -> Verdict:
    """The verdict of the rule for `subject` (module docstring); it reads and writes nothing else. `on`: the feature
    is on; `figure`: how the kept figure is read (`kept_figure`, or the `Kept` of the decision's pass; a test may give
    its own); `held`: how the open hold of the session is read (`store.open_hold`, or the `store.Holds` of the
    decision's pass); `orchestrator`: whether the session is the hosted orchestrator after all (section 2 point 4),
    asked only for a session the rule would otherwise hold or keep holding - the figure is below the threshold, or an
    open hold stands - so a session far from a hold costs no lookup of its rights profile (ADR-1191 section 6);
    `open_pull`: whether the session's task works on an open pull request that waits for no person while the switch
    `open_pull_guard` is on (ADR-1517, "Never paused"), asked as late as `orchestrator`: such a session is never held,
    and its open hold ends with the cause `open_pull`."""
    from agent_hub.models.access import recheck  # noqa: PLC0415 - the decision of the access imports this module
    from agent_hub.urgency.store import open_hold  # noqa: PLC0415 - the store imports this module

    opened = (held or open_hold)(connection, subject.session)
    cause = _fixed(subject, on)
    threshold = THRESHOLDS.get(subject.urgency)
    if cause is not None or threshold is None:
        return _verdict(subject, opened, cause=None if opened is None else cause)
    found = figure(connection, subject.judged_by, subject.now, subject.variant)
    if found is None:
        return _verdict(subject, opened, cause=None if opened is None else NO_FIGURE)
    read = {"free_percent": found.free_percent, "measured_at": found.measured_at}
    if opened is not None:
        released = _release(opened, subject, found.free_percent, threshold)
        if released is not None:
            return _verdict(subject, opened, cause=released, **read)
    elif found.free_percent >= threshold:
        return _verdict(subject, opened, **read)
    # the hosted orchestrator is never held (section 2 point 4), an open hold ends as for any session out of scope; a
    # task with an open pull request keeps working (ADR-1517, the owner's order of 2026-12-19)
    exempt = ACCESS if orchestrator is not None and orchestrator() else None
    if exempt is None and open_pull is not None and open_pull():
        exempt = OPEN_PULL
    if exempt is not None:
        return _verdict(subject, opened, cause=None if opened is None else exempt, **read)
    return _verdict(subject, opened, hold=True, until=recheck(subject.now, HOLD_NEXT, subject.waiting), **read)
