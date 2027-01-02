"""The model list of an organization for each of its members, kept before anybody asks for it (KONZEPT E-101, E-105,
ADR-5092): `hub.org_model_list`, migration `20270101113202_org_model_list`, the answer of `GET /v1/orgs/{org}/models`.

One row per organization and active human member of it: the answer as the page shows it (`choice.org_models`: the
caller's default, every model with its accesses and its result for a picker, the withheld models), the time of its
computation, the earliest time it names (`due_at`) and the access keys its computation read (`access_keys`:
`limits.watched`). The request reads that row and computes nothing (`served`).

**Who writes it.** Two jobs, each pair computed as the request computed it before (one transaction of its own that
locks nothing) and stored in a short one of its own; at most `PAIRS` pairs of an organization and a person per pass. A
pair whose computation fails is logged, holds up nobody else and comes again after `EVERY`.

**A change is computed when it is committed** (the job `models.lists_named`, `Named`). Every write that changes what
the list shows names the rows it concerns after its commit (`agent_hub.models.listnames.named`), in memory, and that
wakes the job; its pass begins at once, and a burst of wakes is one pass every `NAMED_SPACING_SECONDS`:

- the person's own settings and records: the request keeps them in `hub.access_pending` (occasions `owner` and
  `credential`, `PERSONAL`) and sends the signal `access.pending` (`on_personal`). The pass finds the rows in the
  database, `MARGIN` before the row's time, so that a change committed while the row was computed counts. A write of
  the own record that keeps nothing there, and one of the person's record for the central relay, names the person
  (`listnames.SIGNAL`, `on_changed`; `agent_hub.model_credentials.routes`);
- an entry of an organization's log (a member, a device, a workgroup, a grant): the signal `access.candidate_rows`
  names the organization (`on_moved`), which also stands for every row of its members, in whatever organization, and
  for the organizations that show a record of it or of them (`NAMED`);
- a reading of a quota, what a subscription needs, a limit the hub makes or ends from what a session's gateway
  observed, an answered request that ends a block: the outbox handler names the access key
  (`agent_hub.models.outbox`), and the rows that read that key are computed (`access_keys`);
- a device that goes online or offline, connects anew with other features or another runner, is certified,
  decertified, paused or retired or gets a key wrap, and a DFX key that is issued or revoked: the signals of the
  device (`on_device`) and the key's writers name the device or the organization, and the rows of the organizations
  the device is or was a member of are computed, with the rows their members have in a private organization - for a
  platform device every row;
- a time the row names has passed (`due_at`: the earliest release of a used-up quota or end of a deferral among its
  `until`, and the day a model is retired): the pass asks its loop for its next pass at the earliest such time of all
  rows (`agent_hub.jobs.next_pass`, one wait of the loop, no polling), so the state that follows is computed at that
  moment. The wait is what is left of that time when the pass ends (`Named._timer`), and the sweep wakes the named
  job at the commit of a row that names an earlier time than the one that job waits for (`ARMED_AT`), before the
  pause and the pairs that follow, so the moment depends neither on the period of a job nor on the length of a pass.

What a pass takes is a batch of its own (`Batch`, `Named.batches`): it keeps its names and the time they were taken
at until a pass finds no more of it, so a row it computed is never due again because other names arrived. A pass
asks for the youngest batch first, with half of the pairs it may still take, and for the oldest with the rest: what
was named last is computed by the next pass, whatever an older batch still needs. A pass in which rows are named
ends after the pair it computes, and the next one begins at once and takes them, so a new name waits for one pair
and not for a pass. There are at most `MOST_BATCHES` batches, and what waits behind the oldest is bounded as the
names nobody took are (`listnames.MOST_KEPT`).

In a hub process that runs no jobs the names go to the processes that do, over the PostgreSQL bus (`listnames`).
ADR-5092 holds the table of every input of a row with the write that changes it, its event and the rows it names.

**Every row, and the safety net** (the job `models.lists`, `Pass`). It computes, in this order: a pair without a row
(a hub that was restored; a new member is named by the entry of the log as well); every row after the start of the hub
and after a write that may concern every row (`everyone`: a record or its use, a new epoch of an owner's key, the
platform log, a central certificate, a platform device - the catalog of a release, its switches and the least runner
version are read at the start); and every row older than `EVERY`. The last one is the safety net of the events above
and no path of its own: a row it finds changed although no event named it is logged as a defect of the event path
(`models.lists_event_missed`). ADR-5092, decision 13, names
the one input without an event of its own and the one way an event is lost.

**A stored list reaches the open pages at once** (KONZEPT E-105). After the commit of a row that is new, says something
else than the row before it, or takes the place of one that was not answered, the job sends the frame `org_models`
(`FRAME`) to the person (`announce`): it names the organization and the time of the computation, never a model. A page
that shows the list reads it again then, and after every reconnect of its stream. A row computed again with the same
content sends nothing, so the 60 s of `EVERY` are no frame a minute. Whether the row before was answered is judged at
the hub clock of the write, not of the beginning of the pass, and `MARGIN` ahead of it (`keep`): a row that stopped
being answered while the pass ran was an empty list to a request, so its page waits for the frame.

**When the job falls behind.** A pass of the sweep that did not get through what was due, in which a pair failed, or
that found a row that was not answered says so in one log line (`models.lists_behind`): such a row is an empty picker
until the pass that computes it. A pass that took as many pairs as it may is followed by the next one at once.

**A list is there while the jobs live** (`hub.org_model_list_alive`, migration `20270102023127_org_model_list_alive`).
How many rows the sweep computes in a given time depends on the number of pairs, its pauses and the time of a pair,
so the age of a row says nothing about an outage once a hub has more pairs than the sweep gets through in `STALE`. The
sweep therefore keeps one mark: at the beginning of every pass, and within a long pass once per `EVERY`, it stores the
hub clock as `alive_at` (`ALIVE`). `since` is the time from which that mark was never older than `STALE`: a pass that
finds it older sets `since` to its own time, because nobody computed anything in between. The first mark of a hub
sets it `STALE` before its own time, which keeps answered exactly what the age of a row answered until then.

**Who reads it.** `served` reads one row by its key. It answers a row while it is younger than `STALE`, and an older
one while the mark is younger than `STALE` and the row is not from before `since` (`ANSWERED`): the jobs lived all the
time since it was computed, so every change had its event and the sweep looked for what no event named. After an outage
longer than `STALE` the rows from before it are answered to nobody until they are computed again. Without a row that
is answered the answer holds the caller's stored default, no model and `computed_at` null, and nothing is computed for
it. The right `org:member` is checked before, so nobody reads a row after leaving the organization.

`PUT /v1/tasks/{task}/model` and the creation of a task never read this table: they decide from the data itself
(`agent_hub.models.allowed`, `agent_hub.agents.pinning`, `agent_hub.models.access`)."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, MULTI_AGENT
from agent_hub.jobs import next_pass, wake
from agent_hub.log.platform import PlatformState
from agent_hub.models import choice, limits, listnames
from agent_hub.models.listnames import ASKED, Names
from agent_hub.orgs.logs import platform_state
from agent_hub.stream.publish import Audience, publish
from agent_hub.subscriptions import overview, store
from agent_hub.subscriptions.usagedays import NO_DISK_WAIT

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub")
NAME = listnames.SWEEP
NAMED_NAME = listnames.NAMED
FRAME = "org_models"
"""The frame of `GET /v1/stream` that says that the list of an organization was stored anew for the person."""
PAIRS = 40
"""The pairs of an organization and a person of one pass at most."""
EVERY = overview.EVERY
"""How old a row is when the sweep computes it again without any other reason, the safety net of the events: the
figures of a person's subscriptions are kept by the same clock (`agent_hub.subscriptions.overview`)."""
INTERVAL_SECONDS = EVERY.total_seconds()
"""The period of both jobs: the sweep's clock, and the longest wait of the named job's loop for a due time."""
SPACING_SECONDS = 2.0
"""The least time between the beginnings of two passes of the sweep: a burst of changes of every row is one pass."""
NAMED_SPACING_SECONDS = 0.2
"""The least time between the beginnings of two passes of the named job within a burst of wakes; the first wake after
a quiet time begins its pass at once."""
STALE = overview.STALE
"""How old a row may be that is answered."""
MARGIN = timedelta(seconds=5)
"""How long before a row's time a kept change of the person still counts as newer: its request took its time before
its commit, which the computation of the row may not have seen."""
FOLLOW_SECONDS = MARGIN.total_seconds() + 0.5
"""How long after a pass of the named job that computed rows one more pass follows, for a change `MARGIN` covers."""
PAUSE_SECONDS = overview.PAUSE_SECONDS
"""The pause after each pair: the jobs run in the hub's process beside its requests."""
PERSONAL = ("owner", "credential")
"""The occasions of `hub.access_pending` that are a change of what the person's own lists show; `NAMED` and the index
`access_pending_personal` name the same two."""
OLD = 2
"""The reason of a pair of the sweep that is only old (`DUE`): 0 a missing row, 1 every row, 2 the safety net."""

_PAIRS = (
    " FROM hub.org_member m LEFT JOIN hub.org_model_list l ON l.org_id = m.org_id AND l.user_id = m.principal_id"
    " WHERE m.kind = 'user' AND m.removed_seq IS NULL"
    " AND NOT (m.org_id::text || '/' || m.principal_id::text = ANY(%(failed)s::text[])) AND "
)
"""The active human members of every organization with the row each has, without those that failed within the last
`EVERY`."""
DUE = (
    "SELECT m.org_id, m.principal_id, l.computed_at, CASE WHEN l.computed_at IS NULL THEN 0"
    " WHEN l.computed_at < %(everyone)s::timestamptz THEN 1 ELSE 2 END AS reason"
    + _PAIRS
    + "(l.computed_at IS NULL OR l.computed_at < %(everyone)s::timestamptz OR l.computed_at <= %(before)s)"
    " ORDER BY reason, l.computed_at, m.org_id, m.principal_id LIMIT %(count)s"
)
"""The next pairs of the sweep (module docstring) with the time of the row each has and its reason: a missing row
first, then every row while all are asked for, then the old ones, the oldest first."""
_NAMED_WITH = (
    "WITH direct AS (SELECT n.id FROM unnest(%(orgs)s::uuid[]) n(id) UNION"
    " SELECT d.org_id FROM hub.org_member d WHERE d.principal_id = ANY(%(devices)s::uuid[])),"
    " named AS (SELECT id FROM direct"
    " UNION SELECT a.org_id FROM direct o JOIN hub.access_candidate a ON a.owner_id = o.id"
    " UNION SELECT a.org_id FROM direct o JOIN hub.org_member w ON w.org_id = o.id"
    " JOIN hub.access_candidate a ON a.owner_id = w.principal_id) "
)
"""`direct`: the organizations that were named, by themselves or by a device that is or was a member of them. `named`:
those and every organization whose prepared candidate list holds a record one of them owns, or a record whose owner
is or was a member of one of them - the lists `candidate_rows.OF_ORG_LOG` builds again for an entry of such an
organization's log, because the verdict on a record is judged by the logs of its owner's organizations
(`agent_hub.subscriptions.verdict.Writers.readers`)."""
_NAMED_ORGS = "(SELECT id FROM named)"
NAMED = (
    _NAMED_WITH
    + "SELECT m.org_id, m.principal_id, l.computed_at"
    + _PAIRS
    + "(((l.computed_at IS NULL OR l.computed_at < %(asked)s::timestamptz)"
    " AND (m.principal_id = ANY(%(users)s::uuid[]) OR l.access_keys ?| %(keys)s::text[]"
    " OR m.org_id IN " + _NAMED_ORGS + " OR m.principal_id IN (SELECT a.principal_id FROM hub.org_member a"
    " WHERE a.kind = 'user' AND a.org_id = ANY(%(orgs)s::uuid[]))"
    " OR (m.principal_id IN (SELECT a.principal_id FROM hub.org_member a"
    " WHERE a.kind = 'user' AND a.org_id IN " + _NAMED_ORGS + ")"
    " AND EXISTS (SELECT 1 FROM hub.org o WHERE o.id = m.org_id AND o.private))))"
    " OR l.due_at <= %(now)s OR EXISTS (SELECT 1 FROM hub.access_pending p WHERE p.user_id = m.principal_id"
    " AND p.occasion IN ('owner', 'credential') AND p.requested_at >= l.computed_at - %(margin)s::interval))"
    " ORDER BY l.computed_at NULLS FIRST, m.org_id, m.principal_id LIMIT %(count)s"
)
"""The pairs a write named, a kept change of the person concerns or whose time has passed (module docstring), with the
time of the row each has. A named device stands for the organizations it is or was a member of. A named organization
stands for the organizations that show a record of it or of its members as well (`_NAMED_WITH`): an entry of its log
may change the verdict on such a record wherever it is released. An organization named by itself (`orgs`, not by a
device, whose state is no part of a verdict) stands for every row of its human members, present and former, in
whatever organization: the further records a person uses for the own sessions are shown in each of that person's
organizations (`choice._mine`) and judged by the logs of all of them. Every named organization
also stands for the rows its human members, present and former, have in a private organization: the private
organization of an admin is served with the records, the devices and the log of the organizations that person is an
admin of (`shared.admin_orgs`), so a change there changes that row as well. The kept changes of a person are found by
`access_pending_personal`."""
PLATFORM_DEVICE = "SELECT EXISTS (SELECT 1 FROM hub.device WHERE id = ANY(%s::uuid[]) AND kind = 'platform')"
"""Whether one of some named devices is a platform device (`Named._due`)."""
NEXT_DUE = "SELECT min(due_at) FROM hub.org_model_list WHERE due_at > %s"
"""The earliest time a stored row names that is still to come."""
ANSWERED = (
    "({row}.computed_at > %(fresh)s OR EXISTS (SELECT 1 FROM hub.org_model_list_alive a"
    " WHERE a.alive_at > %(fresh)s AND {row}.computed_at >= a.since))"
)
"""Whether the row `{row}` is answered at the time `fresh` is `STALE` before (module docstring, "A list is there while
the jobs live"): it is younger than that, or the mark of the jobs is and the row is not from before its `since`."""
ALIVE = (
    "INSERT INTO hub.org_model_list_alive AS a (only_row, since, alive_at) VALUES (true, %(fresh)s, %(now)s)"
    " ON CONFLICT (only_row) DO UPDATE SET"
    " since = CASE WHEN a.alive_at > %(fresh)s THEN a.since ELSE %(now)s END,"
    " alive_at = greatest(a.alive_at, EXCLUDED.alive_at) RETURNING since"
)
"""Store that the sweep lives at `now` and answer since when it did without a gap longer than `STALE`: a mark older
than that (`fresh`) begins anew at `now`. The first mark of a hub begins at `fresh`: until then a row was answered by
its age alone, so exactly the rows that were answered before it stay answered."""
KEEP = (
    "WITH before AS (SELECT listed, computed_at FROM hub.org_model_list"
    " WHERE org_id = %(org)s AND user_id = %(user)s)"
    " INSERT INTO hub.org_model_list AS l (org_id, user_id, listed, due_at, computed_at, access_keys)"
    " VALUES (%(org)s, %(user)s, %(listed)s, %(due)s, %(now)s, %(keys)s) ON CONFLICT (org_id, user_id) DO UPDATE"
    " SET listed = EXCLUDED.listed, due_at = EXCLUDED.due_at, computed_at = EXCLUDED.computed_at,"
    " access_keys = EXCLUDED.access_keys WHERE l.computed_at <= EXCLUDED.computed_at"
    " RETURNING EXISTS (SELECT 1 FROM before b WHERE b.listed = l.listed),"
    " EXISTS (SELECT 1 FROM before b WHERE " + ANSWERED.format(row="b") + ")"
)
"""Store the row unless a later computation stands there. It answers one row when it stored: whether the row before
said the same, and whether the row before was answered at the time `fresh` is `STALE` before (`ANSWERED`); both false
without a row before. The row before is read by its key in the same statement."""
SERVED = (
    "SELECT l.listed, l.computed_at FROM hub.org_model_list l"
    " WHERE l.org_id = %(org)s AND l.user_id = %(user)s AND " + ANSWERED.format(row="l")
)
ARMED_AT: list[datetime | None] = [None]
"""The hub clock at which the named job of this process begins its next pass at the latest, as its last pass left it
(`Named._timer`); None while a pass of it runs or none has ended. A pass of the sweep that stored a row which names an
earlier time wakes the named job, whose pass then waits for that time (`Pass`): a wake while a pass runs is kept by
the job's loop, so no such time is lost between the two."""


def on_moved(_name: str, ids: Mapping[str, Any]) -> None:
    """`access.candidate_rows` (`agent_hub.models.signals`): the rows the committed write concerns are computed again
    now. `org` names an organization, which stands for every organization that shows a record of it or of its members
    as well (`NAMED`). `owner` names a person or an organization whose key has a new epoch or whose
    records were sealed anew: its own rows at once, and every row, because its records may be released to any
    organization. A record, its use and the platform log may concern every organization."""
    if "org" in ids:
        listnames.named(orgs=(UUID(str(ids["org"])),))
    elif "owner" in ids:
        owner = UUID(str(ids["owner"]))
        listnames.named(orgs=(owner,), users=(owner,), everyone=True)
    else:
        listnames.named(everyone=True)


def on_changed(_name: str, ids: Mapping[str, Any]) -> None:
    """`listnames.SIGNAL` (`agent_hub.models.signals`), recorded by a write on its `Effects` and sent after its commit:
    `user` names a person, `org` an organization; without either every row is computed again."""
    if "user" in ids:
        listnames.named(users=(UUID(str(ids["user"])),))
    elif "org" in ids:
        listnames.named(orgs=(UUID(str(ids["org"])),))
    else:
        listnames.named(everyone=True)


def on_personal(_name: str, _ids: Mapping[str, Any]) -> None:
    """`access.pending` (`agent_hub.models.signals`): a request or a device push kept rows of `hub.access_pending`;
    the pass that begins now finds those that change a person's lists (`NAMED`)."""
    listnames.personal()


def on_device(_name: str, ids: Mapping[str, Any]) -> None:
    """A signal of a device (`device.presence`, `device.renewed`, `device.certified`, `device.decertified`,
    `device.pause`, `device.retired`, `wraps.stored`): whether DFX access is there for an organization, and which
    subscriptions its devices open, depends on its presence, its state, what its runner announced with its connection
    (the features and the version) and the keys wrapped for it (`opening.places` reads whose records it can open, and
    a platform device gets its wraps in a later request than the entry of the log that admits it), so the rows of the
    device's organizations are computed again now. A platform device stands for
    every row (`Named._due`)."""
    device = ids.get("device_id", ids.get("device"))
    if device is not None:
        listnames.named(devices=(UUID(str(device)),))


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
    for a task without a pin and of each of its accesses, and the beginning (UTC) of the day its provider retires a
    model (`retires`, `agent_hub.agents.retirement`: from that day on no access offers it). None when it names none."""
    named: list[Any] = []
    days: set[str] = set()
    for model in answer["models"]:
        named.append(model["until"])
        named.append(model.get("unpinned", {}).get("until"))
        named.extend(entry["until"] for entry in model["access"])
        if model.get("retires") is not None:
            days.add(str(model["retires"]))
    moments = [parse_time(text) for text in named if text is not None]
    moments += [datetime.fromisoformat(day).replace(tzinfo=UTC) for day in days]
    return min((moment for moment in moments if moment > now), default=None)


@dataclass(frozen=True)
class Stored:
    """What storing a row found (`keep`)."""

    told: bool
    """Whether a page shows something else from now on: there was no row, it said something else, or it was not
    answered when this one was stored."""
    missed: bool
    """Whether the row before was answered and said something else: a change that reached the list by this write."""
    due: datetime | None
    """The earliest time the stored row names (`due_at`)."""


def keep(
    connection: Connection,
    org: UUID,
    user: UUID,
    answer: Mapping[str, Any],
    now: datetime,
    *,
    keys: set[str] | frozenset[str] = frozenset(),
    at: datetime | None = None,
) -> Stored | None:
    """Store the row with the access keys its computation read (`keys`); one of a later computation stays, and then
    the answer is None. `now` is the time of the computation and `at` the hub clock of this write (`now` without one).
    The row before counts as answered only if it still is `MARGIN` after `at`: a request takes its time before it
    reads, so one that read the row before this commit may have found it too old already, and its page waits for the
    frame (`KEEP`). A crash of the database may forget the row: the job computes it again, so its commit does not wait
    for the disk."""
    connection.execute(NO_DISK_WAIT)
    due = due_at(answer, now)
    named = {
        "org": org,
        "user": user,
        "listed": Jsonb(dict(answer)),
        "due": due,
        "now": now,
        "fresh": (at or now) + MARGIN - STALE,
        "keys": Jsonb(sorted(keys)),
    }
    row = connection.execute(KEEP, named).fetchone()
    if row is None:
        return None
    same, answered = bool(row[0]), bool(row[1])
    return Stored(told=not (same and answered), missed=answered and not same, due=due)


def announce(org: UUID, user: UUID, now: datetime) -> None:
    """Tell the person's open pages that the list of the organization was stored anew (after the commit): the frame
    names the organization and the time of the computation, and a page reads the list again."""
    publish(Audience("user", user), FRAME, {"org_id": str(org), "computed_at": format_time(now)})


def put(context: Any, org: UUID, user: UUID, shared: Shared) -> Stored | None:
    """Compute the row of one pair and store it, each in a transaction of its own, and tell the person's open pages
    after the commit when they show something else from now on. Whether the row before was answered is judged at the
    hub clock of the write, taken after the computation: the pass began at `shared.now`, and a row may have stopped
    being answered since. None when a later computation stands there."""
    with context.pool.connection() as connection:
        with limits.watched() as keys, connection.transaction():
            answer = compute(connection, org, user, shared)
        with connection.transaction():
            kept = keep(connection, org, user, answer, shared.now, keys=keys, at=context.clock())
    if kept is not None and kept.told:
        announce(org, user, shared.now)
    return kept


def write(context: Any, org: UUID, user: UUID, shared: Shared) -> bool:
    """`put`; whether it told the person's open pages."""
    kept = put(context, org, user, shared)
    return kept is not None and kept.told


def shared_at(context: Any, now: datetime) -> Shared:
    """What the pairs computed at `now` share, read once. The computation is given the configuration as the request
    was before: it reads nothing the decision's settings are bound to (`agent_hub.scheduler.settings`)."""
    with context.pool.connection() as connection, connection.transaction():
        return Shared(now, platform_state(connection, context.config.platform_root_key), context.config)


def behind(now: datetime, rows: list[datetime | None], stored: int, full: bool, since: datetime) -> None:
    """The log line of a pass that is behind (module docstring): `rows` are the times of the rows its pairs had, None
    for a pair without one. A row at least `STALE` old and from before `since`, the time from which the jobs lived
    without a gap, was answered to nobody (`unanswered`, with the age of the oldest): a warning, as is a failed pair.
    A pass that only took as many pairs as it may is said as information: more may be due, and the next pass goes
    on."""
    failed = len(rows) - stored
    old = [computed for computed in rows if computed is not None and computed <= now - STALE]
    late = [now - computed for computed in old if computed < since]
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


Failed = dict[tuple[UUID, UUID], datetime]


NOT_STORED = Stored(told=False, missed=False, due=None)
"""What a pair of a pass answers whose row a later computation kept (`_stored`)."""


def _stored(context: Any, org: UUID, user: UUID, shared: Shared, failed: Failed) -> Stored | None:
    """`put` of one pair of a pass: what it found (`NOT_STORED` where a later computation stands), None for a pair
    that failed (logged, and left out of the passes of the next `EVERY`)."""
    try:
        return put(context, org, user, shared) or NOT_STORED
    except Exception as error:
        failed[org, user] = shared.now
        LOG.warning("models.lists_failed org=%s user=%s error=%s", org, user, type(error).__name__)
        return None


def _is_record(key: str) -> bool:
    """Whether an access key is the ID of a record (`limits.ACCESS_KEY`: every other key has a prefix)."""
    try:
        UUID(key)
    except ValueError:
        return False
    return True


def _own_owner(key: str) -> UUID | None:
    """The owner of the key of an own subscription (`limits.own_key`), None for any other key."""
    if not key.startswith(limits.OWN):
        return None
    try:
        return UUID(limits.owned(key)[1])
    except ValueError:
        return None


def _lasting(failed: Failed, now: datetime) -> Failed:
    return {pair: at for pair, at in failed.items() if at > now - EVERY}


def _alive(context: Any, at: datetime) -> datetime:
    """Store that the sweep lives at `at` (`ALIVE`, module docstring); since when it did without a gap longer than
    `STALE`. Like a row, the mark is written again all the time, so its commit does not wait for the disk."""
    with context.pool.connection() as connection, connection.transaction():
        connection.execute(NO_DISK_WAIT)
        [(since,)] = connection.execute(ALIVE, {"now": at, "fresh": at - STALE}).fetchall()
    found: datetime = since
    return found


class Pass:
    """The job `models.lists` (module docstring): a missing row, every row, and the safety net. Whether every row is
    asked for, since when, and the failures of the last `EVERY` live in the hub's process."""

    def __init__(self) -> None:
        self.failed: Failed = {}
        self.everyone = True
        """Every row is computed again: set at the start of the hub, and by a write that may concern every row."""
        self.asked: datetime | None = None
        """The hub clock of the pass that last took that every row is asked for."""

    def _due(self, context: Any, now: datetime) -> list[tuple[UUID, UUID, datetime | None, int]]:
        """The pairs of this pass with the time of the row each has and the reason (`DUE`)."""
        if ASKED.take_everyone() or self.asked is None:
            self.everyone = True
            self.asked = now
        named = {
            "before": now - EVERY,
            "everyone": self.asked if self.everyone else None,
            "failed": [f"{org}/{user}" for org, user in self.failed],
            "count": PAIRS,
        }
        with context.pool.connection() as connection, connection.transaction():
            rows = connection.execute(DUE, named).fetchall()
        return [(org, user, computed, int(reason)) for org, user, computed, reason in rows]

    def __call__(self, context: Any, *, sleep: Callable[[float], None] = time.sleep) -> int:
        """One pass on the hub clock; the number of rows stored."""
        now, stored = context.clock(), 0
        self.failed = _lasting(self.failed, now)
        since, marked = _alive(context, now), now
        pairs = self._due(context, now)
        if not pairs:
            self.everyone = False
            return 0
        shared = shared_at(context, now)
        woken: datetime | None = None
        for org, user, computed, reason in pairs:
            kept = _stored(context, org, user, shared, self.failed)
            if kept is not None:
                stored += 1
                waited = [moment for moment in (ARMED_AT[0], woken) if moment is not None]
                if kept.due is not None and all(kept.due < moment for moment in waited):
                    # the row names a time before the one the named job waits for: that job is woken at the commit
                    # of the row, before the pause and the pairs that follow, and its pass waits for that time instead
                    wake(NAMED_NAME)
                    woken = kept.due
                if kept.missed and reason == OLD and computed is not None:
                    # the safety net found what no event named: a defect of the event path (KONZEPT E-105 point 6)
                    age = int((now - computed).total_seconds())
                    LOG.warning("models.lists_event_missed org=%s user=%s age_seconds=%d", org, user, age)
            sleep(PAUSE_SECONDS)
            at = context.clock()
            if at - marked >= EVERY:  # a pass that takes long still says that the job lives
                _alive(context, at)
                marked = at
        full = len(pairs) >= PAIRS
        if full:
            next_pass(NAME, 0.0)  # more may be due: the next pass goes on at once
        else:  # the pass got through everything that was asked for
            self.everyone = False
        behind(now, [computed for _org, _user, computed, _reason in pairs], stored, full, since)
        return stored


@dataclass
class Batch:
    """What one pass of the named job took (`Named`)."""

    names: Names
    asked: datetime
    """The hub clock of the pass that took the names: a row computed since is not due for them again."""
    begun: bool = False
    """Whether a pass found a row of it: from then on it takes no further name, which would need a new time."""


MOST_BATCHES = 4
"""The most batches of the named job at a time: each is one statement of a pass."""


class Named:
    """The job `models.lists_named` (module docstring): the rows a committed write named, a kept change of a person
    concerns or whose time has passed, at once. What was named, the time it was taken at and the failures of the last
    `EVERY` live in the hub's process."""

    def __init__(self) -> None:
        self.failed: Failed = {}
        self.batches: list[Batch] = []
        """What was named and is not through yet, the oldest batch first: each keeps its names and the time they
        were taken at until a pass finds no more of it."""

    @property
    def names(self) -> Names:
        """The names of the oldest batch in flight."""
        return self.batches[0].names if self.batches else Names()

    @property
    def asked(self) -> datetime | None:
        """The hub clock of the pass that took the oldest batch in flight."""
        return self.batches[0].asked if self.batches else None

    @property
    def waiting(self) -> Names:
        """What was named behind the oldest batch in flight."""
        found = Names()
        for batch in self.batches[1:]:
            found.add(batch.names)
        return found

    def _take(self, now: datetime) -> tuple[Names, Batch | None]:
        """Take what was named since the last pass, as a batch of its own with the time of this pass: a batch that a
        pass found rows of never grows, so none of its rows is due again because other names arrived. A batch no pass
        found a row of yet takes the names and the time instead, which resets nothing. Beyond `MOST_BATCHES` the
        youngest batch takes them with the time of this pass, and its rows are computed once more. What was taken,
        and the batch it went to."""
        taken = ASKED.take()
        if not taken:
            return taken, None
        taken.users |= {owner for owner in map(_own_owner, taken.keys) if owner is not None}
        last = self.batches[-1] if self.batches else None
        if last is not None and (not last.begun or len(self.batches) >= MOST_BATCHES):
            last.names.add(taken)
            last.asked, last.begun = now, False
            return taken, last
        self.batches.append(Batch(taken, now))
        return taken, self.batches[-1]

    def _bound(self) -> None:
        """What waits behind the oldest batch stays bounded as the names nobody took are: beyond
        `listnames.MOST_KEPT` every row stands for it, which the sweep computes."""
        if sum(batch.names.count() for batch in self.batches[1:]) > listnames.MOST_KEPT:
            del self.batches[1:]
            listnames.named(everyone=True)

    def _due(self, context: Any, now: datetime) -> tuple[list[tuple[UUID, UUID, datetime | None]], list[Batch]]:
        """The pairs of this pass with the time of the row each has (`NAMED`, one statement per batch), and the
        batches it takes every row that is left of. A named platform device stands for
        every row as well: the central executors among them serve the model traffic of every organization, so what
        one of them announces, and whether it is certified, decides what the devices of any organization open
        (`shared.TAKES_OWN`, `RELAY_ADMITS`, `model_credentials.store.has_usable`). The job asks its own database for
        the kind of the device; the signal that named it ran no statement.

        A named key that is the ID of a subscription record stands for every key of that record
        (`agent_hub.subscriptions.store.keys_of`): a device reports what a record needs under its ID, while the row
        of its owner reads a primary record under the own key (`access.OWN_NEEDS_LOGIN`) and keeps only that one.
        The job reads them by primary keys; the push that named the ID ran no statement for it.

        A named key of an own subscription (`limits.own_key`) stands for every row of its owner as well, without a
        statement: a row whose own login gives way to an organization's subscription of the same account
        (`opening.yields_in`, `hub.subscription_account`) reads no limit under the own key and so keeps none, while a
        measurement that names another account for that login is reported under it."""
        taken, batch = self._take(now)
        records = [UUID(key) for key in taken.keys if _is_record(key)]
        if batch is not None and (taken.devices or records):
            with context.pool.connection() as connection, connection.transaction():
                devices = list(taken.devices)
                row = connection.execute(PLATFORM_DEVICE, (devices,)).fetchone() if devices else None
                found = store.keys_of(connection, records) if records else set()
            batch.names.keys |= found
            batch.names.users |= {owner for owner in map(_own_owner, found) if owner is not None}
            if row is not None and row[0]:
                listnames.named(everyone=True)
        self._bound()
        pairs: list[tuple[UUID, UUID, datetime | None]] = []
        through: list[Batch] = []
        seen: set[tuple[UUID, UUID]] = set()
        # the youngest batch first, each with half of what the pass may still take and the oldest with the rest: what
        # was named last is computed by the next pass, and a batch that needs many passes still goes on in each
        order: list[Batch | None] = list(reversed(self.batches))
        if not order:
            order.append(None)  # nothing is named: the rows whose time has passed and the kept changes alone
        for place, asked in enumerate(order):
            left = PAIRS - len(pairs)
            if left <= 0:
                break
            count = left if place == len(order) - 1 else max(1, left // 2)
            names = Names() if asked is None else asked.names
            named = {
                "now": now,
                "asked": None if asked is None else asked.asked,
                "orgs": list(names.orgs),
                "users": list(names.users),
                "keys": sorted(names.keys),
                "devices": list(names.devices),
                "margin": MARGIN,
                "failed": [f"{org}/{user}" for org, user in self.failed],
                "count": count,
            }
            with context.pool.connection() as connection, connection.transaction():
                rows = connection.execute(NAMED, named).fetchall()
            if asked is not None:
                asked.begun = asked.begun or bool(rows)
                if len(rows) < count:  # the pass takes every row that is left of it
                    through.append(asked)
            for org, user, computed in rows:
                if (org, user) not in seen:
                    seen.add((org, user))
                    pairs.append((org, user, computed))
        return pairs, through

    def _timer(self, context: Any, now: datetime, *, again: bool) -> None:
        """Ask the loop for the next pass at the earliest time a stored row names: the state that follows is computed
        at that moment, by one wait of the loop and no polling. `again`: this pass computed rows, and a kept change of
        a person committed while its row was computed is found only `MARGIN` after the row's time, so one pass
        follows then; it asks for no further one when it finds nothing.

        The loop waits from the end of the pass, so each wait is what is left of its time at the hub clock of this
        call, not at `now`, the beginning of the pass: a time that passed meanwhile is a pass at once. What the loop
        waits for at the latest is kept for the sweep (`ARMED_AT`)."""
        with context.pool.connection() as connection, connection.transaction():
            row = connection.execute(NEXT_DUE, (now,)).fetchone()
        at = context.clock()
        waits = [FOLLOW_SECONDS - (at - now).total_seconds()] if again else []
        if row is not None and row[0] is not None:
            waits.append((row[0] - at).total_seconds())
        wait = max(0.0, min([INTERVAL_SECONDS, *waits]))
        ARMED_AT[0] = at + timedelta(seconds=wait)
        if wait < INTERVAL_SECONDS:  # a time no earlier than the period is the period the loop waits anyway
            next_pass(NAMED_NAME, wait)

    def __call__(self, context: Any, *, sleep: Callable[[float], None] = time.sleep) -> int:
        """One pass on the hub clock; the number of rows stored."""
        now, stored = context.clock(), 0
        ARMED_AT[0] = None  # until this pass has asked for its next one, a time the sweep stores wakes the job
        self.failed = _lasting(self.failed, now)
        pairs, through = self._due(context, now)
        cut = False
        if pairs:
            shared = shared_at(context, now)
            for place, (org, user, _computed) in enumerate(pairs):
                stored += _stored(context, org, user, shared, self.failed) is not None
                sleep(PAUSE_SECONDS)
                if place + 1 < len(pairs) and ASKED.waits():
                    # rows were named meanwhile: the pass ends here, and the next one takes them first (KONZEPT E-105)
                    cut = True
                    break
        if not cut:  # a pass that ended early did not compute every row it found: its batches stay
            self.batches = [batch for batch in self.batches if all(batch is not done for done in through)]
        if cut or self.batches or len(pairs) >= PAIRS:
            next_pass(NAMED_NAME, 0.0)  # more is due: the next pass goes on at once
            return stored
        self._timer(context, now, again=bool(pairs))
        return stored


def served(connection: Connection, org: UUID, user: UUID, now: datetime) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/models`: the stored row as it is with the time of its computation; without
    one that may be answered the caller's stored default, no model and no time (module docstring)."""
    # the row and the mark of the jobs are each read by their primary key
    row = connection.execute(SERVED, {"org": org, "user": user, "fresh": now - STALE}).fetchone()
    if row is None:
        return {"default": choice.default_of(connection, user), "models": [], "withheld": [], "computed_at": None}
    answer, computed = row
    return {**answer, "computed_at": format_time(computed)}
