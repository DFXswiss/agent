"""The model list of an organization for each of its members, kept before anybody asks for it (KONZEPT E-101,
ADR-5092): `hub.org_model_list`, migration `20270101113202_org_model_list`, the answer of `GET /v1/orgs/{org}/models`.

One row per organization and active human member of it: the answer as the page shows it (`choice.org_models`: the
caller's default, every model with its accesses and its result for a picker, the withheld models) and the time of its
computation. The request reads that row and computes nothing (`served`).

**Who writes it.** The job `models.lists` (`Pass`) alone: at most `PAIRS` pairs of an organization and a person per
pass, each one computed as the request computed it before (one transaction of its own that locks nothing) and stored in
a short one of its own. A pair whose computation fails is logged, holds up nobody else and comes again after `EVERY`.

**When a row is computed again.** The first reason that holds:

- it has none yet: a new member, a new organization, a restored hub;
- a change the list shows was committed since (`changed` in `DUE`): the person's own settings and records, which the
  request that writes them keeps in `hub.access_pending` (occasions `owner` and `credential`, `PERSONAL`), found in the
  database by every hub process, `MARGIN` before the row's time so that a change committed while the row was computed
  counts; and what the signal `access.candidate_rows` names - a record or its use, an entry of an organization's log or
  of the platform log, a new epoch of an owner - kept in the memory of the process that wrote it (`Asked`): the rows of
  that organization or person, or every row. Both signals wake the job, so its next pass begins at once, no sooner than
  `SPACING_SECONDS` after the one before;
- a time the row names has passed (`due_at`): the earliest release of a used-up quota or end of a deferral among its
  `until`. The state that follows it is computed by the next pass, at most `INTERVAL_SECONDS` later;
- the hub started: the catalog of a release and its switches are read at the start, so the first passes compute every
  row again (`Pass.everyone`);
- it is older than `EVERY`: readings, limits, the online window of the devices and everything else change without any
  of the events above.

A changed row comes before a missing one and that before an old one, the oldest first.

**A stored list reaches the open pages at once** (KONZEPT E-105). After the commit of a row that is new, says something
else than the row before it, or takes the place of one too old to be answered, the job sends the frame `org_models`
(`FRAME`) to the person (`announce`): it names the organization and the time of the computation, never a model. A page
that shows the list reads it again then, and after every reconnect of its stream. A row computed again with the same
content sends nothing, so the 60 s of `EVERY` are no frame a minute.

**When the job falls behind.** A pass that did not get through what was due, in which a pair failed, or that found a
row too old to be answered says so in one log line (`models.lists_behind`): such a row is an empty picker until the
pass that computes it.

**Who reads it.** `served` reads one row by its key. It answers a row only while it is younger than `STALE`; without
one the answer holds the caller's stored default, no model and `computed_at` null, and nothing is computed for it. The
right `org:member` is checked before, so nobody reads a row after leaving the organization.

`PUT /v1/tasks/{task}/model` and the creation of a task never read this table: they decide from the data itself
(`agent_hub.models.allowed`, `agent_hub.agents.pinning`, `agent_hub.models.access`)."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, MULTI_AGENT
from agent_hub.jobs import wake
from agent_hub.log.platform import PlatformState
from agent_hub.models import choice
from agent_hub.orgs.logs import platform_state
from agent_hub.stream.publish import Audience, publish
from agent_hub.subscriptions import overview
from agent_hub.subscriptions.usagedays import NO_DISK_WAIT

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub")
NAME = "models.lists"
FRAME = "org_models"
"""The frame of `GET /v1/stream` that says that the list of an organization was stored anew for the person."""
PAIRS = 40
"""The pairs of an organization and a person of one pass at most."""
INTERVAL_SECONDS = 10.0
SPACING_SECONDS = 2.0
"""The least time between the beginnings of two passes: a burst of changes is one pass."""
EVERY = overview.EVERY
"""How old a row is when it is computed again without any other reason: the figures of a person's subscriptions are
kept by the same clock (`agent_hub.subscriptions.overview`)."""
STALE = overview.STALE
"""How old a row may be that is answered."""
MARGIN = timedelta(seconds=5)
"""How long before a row's time a kept change of the person still counts as newer: its request took its time before
its commit, which the computation of the row may not have seen."""
PAUSE_SECONDS = overview.PAUSE_SECONDS
"""The pause after each pair: the job runs in the hub's process beside its requests."""
PERSONAL = ("owner", "credential")
"""The occasions of `hub.access_pending` that are a change of what the person's own lists show; `DUE` and the index
`access_pending_personal` name the same two."""

DUE = (
    "SELECT m.org_id, m.principal_id, l.computed_at FROM hub.org_member m LEFT JOIN hub.org_model_list l"
    " ON l.org_id = m.org_id AND l.user_id = m.principal_id, LATERAL (SELECT l.computed_at < %(everyone)s::timestamptz"
    " OR (l.computed_at < %(asked)s::timestamptz"
    " AND (m.org_id = ANY(%(orgs)s::uuid[]) OR m.principal_id = ANY(%(users)s::uuid[])))"
    " OR l.due_at <= %(now)s OR EXISTS (SELECT 1 FROM hub.access_pending p WHERE p.user_id = m.principal_id"
    " AND p.occasion IN ('owner', 'credential') AND p.requested_at >= l.computed_at - %(margin)s::interval)"
    " AS changed) c WHERE m.kind = 'user' AND m.removed_seq IS NULL"
    " AND (l.computed_at IS NULL OR l.computed_at <= %(before)s OR c.changed)"
    " AND NOT (m.org_id::text || '/' || m.principal_id::text = ANY(%(failed)s::text[]))"
    " ORDER BY CASE WHEN l.computed_at IS NULL THEN 1 WHEN c.changed THEN 0 ELSE 2 END, l.computed_at, m.org_id,"
    " m.principal_id LIMIT %(count)s"
)
"""The next pairs to compute (module docstring) with the time of the row each has, without those that failed within
the last `EVERY`. The kept changes of a person are found by `access_pending_personal`."""
KEEP = (
    "WITH before AS (SELECT listed, computed_at FROM hub.org_model_list"
    " WHERE org_id = %(org)s AND user_id = %(user)s)"
    " INSERT INTO hub.org_model_list AS l (org_id, user_id, listed, due_at, computed_at)"
    " VALUES (%(org)s, %(user)s, %(listed)s, %(due)s, %(now)s) ON CONFLICT (org_id, user_id) DO UPDATE"
    " SET listed = EXCLUDED.listed, due_at = EXCLUDED.due_at, computed_at = EXCLUDED.computed_at"
    " WHERE l.computed_at <= EXCLUDED.computed_at"
    " RETURNING NOT EXISTS (SELECT 1 FROM before b WHERE b.listed = l.listed AND b.computed_at > %(fresh)s)"
)
"""Store the row unless a later computation stands there. It answers one row when it stored: whether a page shows
something else from now on - there was no row, its content differs, or it was too old to be answered (`STALE`). The
row before is read by its key in the same statement."""
SERVED = (
    "SELECT listed, computed_at FROM hub.org_model_list"
    " WHERE org_id = %(org)s AND user_id = %(user)s AND computed_at > %(fresh)s"
)


class Asked:
    """What the signals of this process named since the last pass took it (module docstring): organizations, people,
    or every row."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._orgs: set[UUID] = set()
        self._users: set[UUID] = set()
        self._everyone = False

    def add(self, *, orgs: tuple[UUID, ...] = (), users: tuple[UUID, ...] = (), everyone: bool = False) -> None:
        with self._lock:
            self._orgs.update(orgs)
            self._users.update(users)
            self._everyone = self._everyone or everyone

    def take(self) -> tuple[set[UUID], set[UUID], bool]:
        """What was named, which is forgotten with it."""
        with self._lock:
            found = self._orgs, self._users, self._everyone
            self._orgs, self._users, self._everyone = set(), set(), False
        return found


ASKED = Asked()


def on_moved(_name: str, ids: Mapping[str, Any]) -> None:
    """`access.candidate_rows` (`agent_hub.models.signals`): the rows the committed write concerns are computed again
    by the next pass, which begins now. `org` names an organization; `owner` a person or, for the records an
    organization holds, an organization; a record, its use and the platform log may concern every organization."""
    if "org" in ids:
        ASKED.add(orgs=(UUID(str(ids["org"])),))
    elif "owner" in ids:
        owner = UUID(str(ids["owner"]))
        ASKED.add(orgs=(owner,), users=(owner,))
    else:
        ASKED.add(everyone=True)
    wake(NAME)


def on_personal(_name: str, _ids: Mapping[str, Any]) -> None:
    """`access.pending` (`agent_hub.models.signals`): a request or a device push kept rows of `hub.access_pending`;
    the next pass begins now and finds those that change a person's lists (`DUE`)."""
    wake(NAME)


@dataclass(frozen=True)
class Shared:
    """What the pairs of one pass share: the hub clock of the pass, the platform's verified state and the hub's
    configuration with the model catalog and the switches."""

    now: datetime
    platform: PlatformState | None
    config: Any


def compute(connection: Connection, org: UUID, user: UUID, shared: Shared) -> dict[str, Any]:
    """The answer of a pair (`choice.org_models`), read and computed in the caller's transaction."""
    config = shared.config
    return choice.org_models(
        connection,
        org,
        user,
        now=shared.now,
        window=config.device_online_seconds,
        platform=shared.platform,
        catalog=config.model_catalog,
        families=config.features.enabled(MULTI_AGENT),
        root_key=config.platform_root_key,
        admin_on=config.features.enabled(ADMIN_PRIVATE_ACCESSES),
    )


def due_at(answer: Mapping[str, Any], now: datetime) -> datetime | None:
    """The earliest time after `now` that `answer` names as the end of a state: the `until` of a model, of its result
    for a task without a pin and of each of its accesses. None when it names none."""
    named: list[Any] = []
    for model in answer["models"]:
        named.append(model["until"])
        named.append(model.get("unpinned", {}).get("until"))
        named.extend(entry["until"] for entry in model["access"])
    moments = [parse_time(text) for text in named if text is not None]
    return min((moment for moment in moments if moment > now), default=None)


def keep(connection: Connection, org: UUID, user: UUID, answer: Mapping[str, Any], now: datetime) -> bool:
    """Store the row; one of a later computation stays. Whether a page shows something else from now on (`KEEP`). A
    crash of the database may forget the row: the job computes it again, so its commit does not wait for the disk."""
    connection.execute(NO_DISK_WAIT)
    named = {
        "org": org,
        "user": user,
        "listed": Jsonb(dict(answer)),
        "due": due_at(answer, now),
        "now": now,
        "fresh": now - STALE,
    }
    row = connection.execute(KEEP, named).fetchone()
    return row is not None and bool(row[0])


def announce(org: UUID, user: UUID, now: datetime) -> None:
    """Tell the person's open pages that the list of the organization was stored anew (after the commit): the frame
    names the organization and the time of the computation, and a page reads the list again."""
    publish(Audience("user", user), FRAME, {"org_id": str(org), "computed_at": format_time(now)})


def write(context: Any, org: UUID, user: UUID, shared: Shared) -> bool:
    """Compute the row of one pair and store it, each in a transaction of its own, and tell the person's open pages
    after the commit when they show something else from now on; whether it told them."""
    with context.pool.connection() as connection:
        with connection.transaction():
            answer = compute(connection, org, user, shared)
        with connection.transaction():
            changed = keep(connection, org, user, answer, shared.now)
    if changed:
        announce(org, user, shared.now)
    return changed


def shared_at(context: Any, now: datetime) -> Shared:
    """What the pairs computed at `now` share, read once. The computation is given the configuration as the request
    was before: it reads nothing the decision's settings are bound to (`agent_hub.scheduler.settings`)."""
    with context.pool.connection() as connection, connection.transaction():
        return Shared(now, platform_state(connection, context.config.platform_root_key), context.config)


def behind(now: datetime, rows: list[datetime | None], stored: int, full: bool) -> None:
    """The log line of a pass that is behind (module docstring): `rows` are the times of the rows its pairs had, None
    for a pair without one. A row at least `STALE` old was answered to nobody (`unanswered`, with the age of the
    oldest): a warning, as is a failed pair. A pass that only took as many pairs as it may is said as information: more
    may be due, and the next pass goes on."""
    failed = len(rows) - stored
    late = [now - computed for computed in rows if computed is not None and computed <= now - STALE]
    if not (full or failed or late):
        return
    LOG.log(
        logging.WARNING if failed or late else logging.INFO,
        "models.lists_behind due=%d stored=%d failed=%d unanswered=%d oldest_seconds=%d full=%s",
        len(rows),
        stored,
        failed,
        len(late),
        int(max(late).total_seconds()) if late else 0,
        "yes" if full else "no",
    )


class Pass:
    """The job `models.lists` (module docstring). What the signals named, the time they were taken at and the
    failures of the last `EVERY` live in the hub's process."""

    def __init__(self) -> None:
        self.failed: dict[tuple[UUID, UUID], datetime] = {}
        self.orgs: set[UUID] = set()
        self.users: set[UUID] = set()
        self.everyone = True
        """Every row is computed again: set at the start of the hub, and by a signal that may concern every row."""
        self.asked: datetime | None = None
        """The hub clock of the pass that last took something named."""

    def _due(self, context: Any, now: datetime) -> list[tuple[UUID, UUID, datetime | None]]:
        """The pairs of this pass with the time of the row each has (`DUE`)."""
        orgs, users, everyone = ASKED.take()
        if orgs or users or everyone or self.asked is None:
            self.orgs |= orgs
            self.users |= users
            self.everyone = self.everyone or everyone
            self.asked = now
        named = {
            "now": now,
            "before": now - EVERY,
            "everyone": self.asked if self.everyone else None,
            "asked": self.asked,
            "orgs": list(self.orgs),
            "users": list(self.users),
            "margin": MARGIN,
            "failed": [f"{org}/{user}" for org, user in self.failed],
            "count": PAIRS,
        }
        with context.pool.connection() as connection, connection.transaction():
            return [(org, user, computed) for org, user, computed in connection.execute(DUE, named).fetchall()]

    def __call__(self, context: Any, *, sleep: Callable[[float], None] = time.sleep) -> int:
        """One pass on the hub clock; the number of rows stored."""
        now, stored = context.clock(), 0
        self.failed = {pair: at for pair, at in self.failed.items() if at > now - EVERY}
        pairs = self._due(context, now)
        if not pairs:
            self.orgs, self.users, self.everyone = set(), set(), False
            return 0
        shared = shared_at(context, now)
        for org, user, _computed in pairs:
            try:
                write(context, org, user, shared)
                stored += 1
            except Exception as error:
                self.failed[org, user] = now
                LOG.warning("models.lists_failed org=%s user=%s error=%s", org, user, type(error).__name__)
            sleep(PAUSE_SECONDS)
        full = len(pairs) >= PAIRS
        if not full:  # the pass got through everything that was named
            self.orgs, self.users, self.everyone = set(), set(), False
        behind(now, [computed for _org, _user, computed in pairs], stored, full)
        return stored


def served(connection: Connection, org: UUID, user: UUID, now: datetime) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/models`: the stored row as it is with the time of its computation; without
    one that may be answered the caller's stored default, no model and no time (module docstring)."""
    row = connection.execute(SERVED, {"org": org, "user": user, "fresh": now - STALE}).fetchone()
    if row is None:
        return {"default": choice.default_of(connection, user), "models": [], "withheld": [], "computed_at": None}
    answer, computed = row
    return {**answer, "computed_at": format_time(computed)}
