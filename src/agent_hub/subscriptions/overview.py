"""The figures of a person's subscriptions a small view shows, kept before anybody asks for them (KONZEPT E-101,
ADR-4570): `hub.subscription_overview`, migration `20261230190000_subscription_overview`, the field `overview` of `GET
/v1/me/subscriptions/summary` (SUB-OVERVIEW).

One row per active human member of an organization. All figures count the subscriptions of "DFX Workspace" with the
switch "Fable" off (`general` of the summary), over every provider:

- `releases`: the next releases if nothing more is used (`agent_hub.subscriptions.summary.releases`);
- `tenths`: how many subscriptions stand in each tenth of the scale of net free (`summary.tenths`);
- `paused`: the urgencies of tasks the hub pauses now (ADR-1148) - those whose threshold a deciding share is below, and
  those of the tasks in the workgroups the person reads that it still holds. The deciding shares are the kept figures
  (`hub.urgency_figure`) of the person's organizations: the one of every program alike (KONZEPT E-100), and that with
  the switch "Fable" on only while such a task is held by it, for a task of an admin's private organization the figure
  of the organization that judges it (ADR-1907, `_judge`). The figure of such a private organization itself decides only
  where a subscription is released for it (`_elsewhere`). `lowest_free_percent` is the lowest of them. Without a
  fresh figure the rule holds nothing (`agent_hub.urgency.rule`, fail open), so none is below a threshold then.
  `low_runs_again_at` is when all of them are at the threshold of `low` again if nothing more is used, null while none
  is below it and when one of them does not get there within the preview;
- `tokens`: the tokens of the day until now and the average per day of the seven days before, for all providers
  (`provider` null) and for each one with a listed subscription or use, of the lines `workspace` of "Token use per
  hour" (`agent_hub.subscriptions.hours`). A day is one of `ZONE`, the zone the hub already counts its days in for
  bookings and nightly runs. `tokens_prepared` is false while the hub still sums hours of these days.

**Who writes it.** The job `subscriptions.overview` (`Pass`) alone, `PEOPLE` people per pass by their ID and each one
again after `EVERY`: it computes in a transaction that locks nothing and stores the row in a short one of its own. A
person whose computation fails is logged, holds up nobody else and comes again after `EVERY` like everybody.

**Who reads it.** `served` reads one row and computes nothing. It answers a row only while it is younger than `STALE`
and the person's organizations are still those it was made for, so nobody reads figures of an organization after leaving
it; else None, and the answer has no such field."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from datetime import time as clock_time
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, MULTI_AGENT, URGENCY_QUOTA_PAUSE
from agent_hub.log.platform import PlatformState
from agent_hub.orgs.logs import member_orgs, platform_state
from agent_hub.subscriptions import hours, summary, usagedays
from agent_hub.subscriptions.shared import ORG_PROGRAM_FAMILIES, admin_orgs_by, released_in, walk_kinds
from agent_hub.urgency import rule, store

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub")
ZONE = "Europe/Zurich"
"""The zone of `day` (`agent_hub.billing.fx.ZONE`, `agent_hub.measuring.night.ZONE`)."""
DAYS_BEFORE = 7
"""The whole days the average counts."""
PEOPLE = 20
"""The people of one pass at most."""
INTERVAL_SECONDS = 10.0
EVERY = timedelta(seconds=60)
"""How old a row is when it is computed again (as the figures of `urgency.sweep`)."""
STALE = rule.STALE
"""How old a row may be that is answered."""
PAUSE_SECONDS = 0.05
"""The pause after each person: the job runs in the hub's process beside its requests."""
PROGRAM_KINDS = {family: (kind,) for kind, family in ORG_PROGRAM_FAMILIES.items()}
"""The kinds of the subscriptions a further program's figure counts, by its variant; every other variant is one of the
first program (`walk_kinds`)."""

DUE = (
    "SELECT m.principal_id FROM (SELECT DISTINCT principal_id FROM hub.org_member"
    " WHERE kind = 'user' AND removed_seq IS NULL AND principal_id > %(after)s) m"
    " LEFT JOIN hub.subscription_overview o ON o.user_id = m.principal_id"
    " WHERE (o.computed_at IS NULL OR o.computed_at <= %(before)s) AND m.principal_id <> ALL(%(failed)s::uuid[])"
    " ORDER BY m.principal_id LIMIT %(count)s"
)
"""The next people by their ID without a row or a failure of the last `EVERY`."""
FIGURES = (
    "SELECT org_id, variant, free_percent FROM hub.urgency_figure WHERE org_id = ANY(%(orgs)s)"
    " AND computed_at > %(fresh)s AND free_percent IS NOT NULL ORDER BY free_percent, org_id, variant"
)
"""The kept figures the rule judges by, the lowest first."""
HOLDS = (
    "SELECT DISTINCT h.org_id, h.variant, t.urgency, a.key FROM hub.urgency_hold h"
    " JOIN hub.session s ON s.id = h.session_id JOIN hub.task t ON t.id = h.task_id"
    " LEFT JOIN hub.session_access a ON a.session_id = h.session_id AND a.source = 'shared'"
    " WHERE h.org_id = ANY(%(orgs)s) AND h.released_at IS NULL"
    " AND s.state <> ALL(%(ended)s) AND s.wg_id = ANY(%(wgs)s)"
)
"""The quotas, the urgencies and the ordered subscriptions of the tasks held now in the workgroups the person reads."""
KEEP = (
    "INSERT INTO hub.subscription_overview AS o (user_id, org_ids, releases, tenths, paused, lowest_free_percent,"
    " low_runs_again_at, zone, day, tokens, tokens_prepared, computed_at) VALUES (%(user)s, %(orgs)s, %(releases)s,"
    " %(tenths)s, %(paused)s, %(lowest)s, %(again)s, %(zone)s, %(day)s, %(tokens)s, %(prepared)s, %(now)s)"
    " ON CONFLICT (user_id) DO UPDATE SET org_ids = EXCLUDED.org_ids, releases = EXCLUDED.releases,"
    " tenths = EXCLUDED.tenths, paused = EXCLUDED.paused, lowest_free_percent = EXCLUDED.lowest_free_percent,"
    " low_runs_again_at = EXCLUDED.low_runs_again_at, zone = EXCLUDED.zone, day = EXCLUDED.day,"
    " tokens = EXCLUDED.tokens, tokens_prepared = EXCLUDED.tokens_prepared, computed_at = EXCLUDED.computed_at"
    " WHERE o.computed_at <= EXCLUDED.computed_at"
)
SERVED = (
    "SELECT releases, tenths, paused, lowest_free_percent, low_runs_again_at, zone, day, tokens, tokens_prepared,"
    " computed_at FROM hub.subscription_overview WHERE user_id = %(user)s AND computed_at > %(fresh)s"
    " AND org_ids = ARRAY(SELECT org_id FROM hub.org_member WHERE principal_id = %(user)s AND removed_seq IS NULL"
    " ORDER BY org_id)"
)


@dataclass(frozen=True)
class Urgency:
    """Which urgencies are paused, the share that decides it and when `low` runs again (module docstring)."""

    paused: tuple[str, ...] = ()
    lowest: float | None = None
    again: datetime | None = None


@dataclass(frozen=True)
class Tokens:
    """The tokens of `day` and the average before it, one entry per provider after the one of all."""

    day: date
    entries: list[dict[str, Any]]
    prepared: bool


@dataclass(frozen=True)
class Overview:
    """The row of a person (`hub.subscription_overview`)."""

    user: UUID
    orgs: list[UUID]
    releases: list[dict[str, Any]] | None
    tenths: list[int]
    urgency: Urgency
    tokens: Tokens


class Shared:
    """What the people of one pass share: the platform's verified state, the switches, and when the share of an
    organization's quota reaches the threshold of `low` again, computed once per quota."""

    def __init__(self, now: datetime, platform: PlatformState | None, features: Any) -> None:
        self.now, self.platform = now, platform
        self.programs = features.enabled(MULTI_AGENT)
        self.pausing = features.enabled(URGENCY_QUOTA_PAUSE)
        self.admin = features.enabled(ADMIN_PRIVATE_ACCESSES)
        self._again: dict[tuple[UUID, str], datetime | None] = {}

    def again(self, connection: Connection, org: UUID, variant: str) -> datetime | None:
        """When the figure of `org` in `variant` reaches the threshold of `low` if nothing more is used."""
        key = (org, variant)
        if key not in self._again:
            found = rule.org_rows(connection, org, self.now, self.platform, admin=self.admin)
            rows = rule.variant_rows(found, variant)
            self._again[key] = summary.reached(rows, summary.ms_of(self.now), rule.THRESHOLDS["low"])
        return self._again[key]


def _judge(connection: Connection, org: UUID, admin: Sequence[str], key: str, platform: PlatformState | None) -> UUID:
    """The organization whose figure judges a session of the private organization `org` on the subscription `key` of the
    first program, as the decision finds it (`agent_hub.models.access.figure_org`, ADR-1907): `org` itself where the
    record is released for it, else the first of `admin` it is released for."""
    releases = released_in(connection, [str(org), *admin], platform, kinds=walk_kinds())
    named = next((release.orgs() for release in releases if str(release.id) == key), [])
    return org if not named or str(org) in named else UUID(named[0])


def _fable(connection: Connection, held: Sequence[Sequence[Any]], shared: Shared) -> set[UUID]:
    """The organizations whose figure with the switch "Fable" on holds one of the tasks of `held` (`HOLDS`)."""
    asked = [(org, key) for org, variant, _urgency, key in held if variant == rule.FABLE]
    served = admin_orgs_by(connection, sorted({str(org) for org, _key in asked}), on=shared.admin)
    found = set()
    for org, key in asked:
        admin = served.get(str(org))
        judge = org if admin is None or key is None else _judge(connection, org, admin, key, shared.platform)
        found.add(judge)
    return found


def _elsewhere(connection: Connection, figures: Sequence[Sequence[Any]], shared: Shared) -> set[tuple[UUID, str]]:
    """The organizations and variants of `figures` (`FIGURES`) whose figure judges no session: those of an admin's
    private organization without a subscription of that program released for it itself. Its sessions then run on the
    subscriptions of the organizations it is served for and are judged by their figures
    (`agent_hub.models.access.figure_org`, ADR-1907)."""
    asked = {(org, str(variant)) for org, variant, _free in figures if variant != rule.FABLE}
    private = admin_orgs_by(connection, sorted({str(org) for org, _variant in asked}), on=shared.admin)
    found = set()
    for org, variant in asked:
        kinds = PROGRAM_KINDS.get(variant, walk_kinds())
        if str(org) in private and not released_in(connection, [str(org)], shared.platform, kinds=kinds):
            found.add((org, variant))
    return found


def urgency(connection: Connection, user: UUID, orgs: Sequence[UUID], shared: Shared) -> Urgency:
    """The urgencies paused for the person (module docstring); none while the switch of the rule is off. The workgroups
    are read only for the organizations with an open hold, as `store.summary_holds` reads them."""
    from agent_hub.attention.read import readable_workgroups  # noqa: PLC0415 - the attention area reads the summary

    if not shared.pausing or not orgs:
        return Urgency()
    holding = [row[0] for row in connection.execute(store.ORGS_OPEN, (list(orgs),)).fetchall()]
    readable = [wg for org in holding for wg in readable_workgroups(connection, org, user)]
    named = {"orgs": holding, "wgs": readable, "ended": list(store.ENDED_STATES)}
    held = connection.execute(HOLDS, named).fetchall() if readable else []
    fable = _fable(connection, held, shared)
    urgencies = {row[2] for row in held}
    figures = connection.execute(FIGURES, {"orgs": list(orgs), "fresh": shared.now - rule.STALE}).fetchall()
    elsewhere = _elsewhere(connection, figures, shared)
    deciding = [
        (org, str(variant), float(free))
        for org, variant, free in figures
        if (org in fable if variant == rule.FABLE else (org, str(variant)) not in elsewhere)
    ]
    if not deciding:
        return Urgency(tuple(name for name in rule.THRESHOLDS if name in urgencies))
    lowest = deciding[0][2]
    below = {name for name, mark in rule.THRESHOLDS.items() if lowest < mark}
    # `low` runs everywhere again only when the last of these quotas is back at its threshold
    paused = [(org, quota) for org, quota, free in deciding if free < rule.THRESHOLDS["low"]]
    times = [shared.again(connection, org, quota) for org, quota in paused]
    known = [at for at in times if at is not None]
    again = max(known) if known and len(known) == len(times) else None
    return Urgency(tuple(name for name in rule.THRESHOLDS if name in below | urgencies), lowest, again)


def tokens(connection: Connection, user: UUID, now: datetime, platform: PlatformState | None) -> Tokens:
    """The tokens of the day and the average before it (module docstring), from the stored sums per hour."""
    zone = ZoneInfo(ZONE)
    day = now.astimezone(zone).date()
    since, begins = (
        datetime.combine(first, clock_time(), zone).astimezone(UTC)
        for first in (day - timedelta(days=DAYS_BEFORE), day)
    )
    found = hours.answer(connection, user, hours.Query(since, now, 0, now), platform)
    # the hours of the days before; every offset of the zone is a whole number of hours, so a day begins with an hour,
    # and a day of 23 or 25 hours counts as the clock of the zone makes it
    before = (begins - since) // hours.HOUR
    lines: dict[str, list[int]] = {}
    for line in found["lines"]:
        if line["category"] == summary.WORKSPACE:  # two kinds of record may share a provider
            held = lines.get(line["provider"], [0] * len(line["tokens"]))
            lines[line["provider"]] = [one + other for one, other in zip(held, line["tokens"], strict=True)]
    every = [sum(values) for values in zip(*lines.values(), strict=True)]

    def entry(provider: str | None, used: Sequence[int]) -> dict[str, Any]:
        average = round(sum(used[:before]) / DAYS_BEFORE)
        return {"provider": provider, "today": sum(used[before:]), "average": average}

    return Tokens(day, [entry(None, every), *(entry(*line) for line in sorted(lines.items()))], found["prepared"])


def compute(connection: Connection, user: UUID, shared: Shared) -> Overview:
    """The row of a person, read and computed in the caller's transaction, whose statements see one moment."""
    connection.execute(usagedays.SNAPSHOT)
    now, platform = shared.now, shared.platform
    orgs = [org.id for org in member_orgs(connection, user)]
    read = summary.read(connection, user, summary.Query(None), platform, now, programs=shared.programs)
    rows = [row for row in summary.for_fable(read.rows, False) if row.category == summary.WORKSPACE]
    at = summary.ms_of(now)
    return Overview(
        user,
        orgs,
        summary.releases(rows, at),
        summary.tenths(rows, at),
        urgency(connection, user, orgs, shared),
        tokens(connection, user, now, platform),
    )


def keep(connection: Connection, found: Overview, now: datetime) -> None:
    """Store the row; one of a later computation stays. A crash of the database may forget it: the job computes it
    again, so its commit does not wait for the disk."""
    connection.execute(usagedays.NO_DISK_WAIT)
    connection.execute(
        KEEP,
        {
            "user": found.user,
            "orgs": found.orgs,
            "releases": None if found.releases is None else Jsonb(found.releases),
            "tenths": found.tenths,
            "paused": list(found.urgency.paused),
            "lowest": found.urgency.lowest,
            "again": found.urgency.again,
            "zone": ZONE,
            "day": found.tokens.day,
            "tokens": Jsonb(found.tokens.entries),
            "prepared": found.tokens.prepared,
            "now": now,
        },
    )


class Pass:
    """The job `subscriptions.overview` (module docstring): one pass goes on after the last person of the pass before,
    from the first one again once none was left. The place and the failures of the last `EVERY` live in the hub's
    process."""

    def __init__(self) -> None:
        self.after = UUID(int=0)
        self.failed: dict[UUID, datetime] = {}

    def __call__(self, context: Any, *, sleep: Callable[[float], None] = time.sleep) -> int:
        """One pass on the hub clock; the number of rows stored."""
        now, stored = context.clock(), 0
        self.failed = {user: at for user, at in self.failed.items() if at > now - EVERY}
        with context.pool.connection() as connection, connection.transaction():
            due = {"after": self.after, "before": now - EVERY, "failed": list(self.failed), "count": PEOPLE}
            people = [row[0] for row in connection.execute(DUE, due).fetchall()]
            shared = Shared(now, platform_state(connection, context.config.platform_root_key), context.config.features)
        for user in people:
            try:
                with context.pool.connection() as connection:
                    with connection.transaction():
                        found = compute(connection, user, shared)
                    with connection.transaction():
                        keep(connection, found, now)
                stored += 1
            except Exception as error:
                self.failed[user] = now
                LOG.warning("subscriptions.overview_failed user=%s error=%s", user, type(error).__name__)
            sleep(PAUSE_SECONDS)
        self.after = people[-1] if len(people) == PEOPLE else UUID(int=0)
        return stored


def served(connection: Connection, user: UUID, now: datetime) -> dict[str, Any] | None:
    """The field `overview` of the summary: the stored row as it is, None without one that may be answered (module
    docstring)."""
    row = connection.execute(SERVED, {"user": user, "fresh": now - STALE}).fetchone()
    if row is None:
        return None
    releases, tenths, paused, lowest, again, zone, day, entries, prepared, computed = row
    return {
        "at": format_time(computed),
        "releases": releases,
        "tenths": tenths,
        "urgency": {
            "paused": paused,
            "lowest_free_percent": lowest,
            "low_runs_again_at": None if again is None else format_time(again),
        },
        "tokens": {"zone": zone, "day": day.isoformat(), "prepared": prepared, "providers": entries},
    }
