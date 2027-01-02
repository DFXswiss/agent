"""The model list of an organization for each of its members, kept before anybody asks for it (KONZEPT E-101, E-105,
ADR-5092): `hub.org_model_list`, migration `20270101113202_org_model_list`, the answer of `GET /v1/orgs/{org}/models`.

One row per organization and active human member of it: the answer as the page shows it (`choice.org_models`: the
caller's default, every model with its accesses and its result for a picker, the withheld models), the time of its
computation, the earliest time it names (`due_at`) and the access keys its computation read (`access_keys`:
`limits.watched`). The request reads that row and computes nothing (`served`).

**Who writes it.** Two jobs, each pair computed as the request computed it before (one transaction of its own that
locks nothing) and stored in a short one of its own; at most `PAIRS` pairs of an organization and a person per pass. A
pair whose computation fails is logged, holds up nobody else and comes again after `EVERY`; the row it has is
answered by its age alone until then ("A row is answered only while it is valid" below).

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
  moment. The wait is what is left of that time when the pass ends (`Named._timer`).

**One rule for the pauses** (KONZEPT E-105). The named job never pauses past work that is known: a row that was
named, a kept change of a person, or the earliest time a stored row names. Both jobs say that time in the memory of
the process when they store a row that names an earlier one than any known (`NEAREST`), and the sweep wakes the named
job at the commit of such a row, before its own pause and the pairs that follow. A pass of the named job works in
rounds: a round takes what was named, asks for what is due and computes it, and after each pair it pauses for
`PAUSE_SECONDS` or until the known time, whichever is earlier. When rows were named, a change was kept or that time
has come, the round ends after that pair and the next one begins at once with that work in front. So such work waits
for one pair, whatever the pass was doing, and the moment depends neither on the period of a job nor on the length
of a pass, also when a second time follows the first within one pass of the sweep.

**What was named is never computed twice, and nothing starves.** What a round takes is a batch of its own (`Batch`,
`Named.batches`): it keeps its names and the time they were taken at until a round finds no more of it, and it never
grows, so a row it computed is never due again because other names arrived. There is no bound on the number of
batches that would merge two of them; what waits behind the oldest is bounded as the names nobody took are
(`listnames.MOST_KEPT`). The order of a round (`Named._due`): the rows whose time has come and the kept changes
first, then the batches from the newest to the older ones, and of every `OLDEST_EVERY` pairs the job computes one is
of the oldest batch. What was named last is therefore computed next, and the oldest batch goes on under a steady
stream of names until it is through and the next one is the oldest.

In a hub process that runs no jobs the names go to the processes that do, over the PostgreSQL bus (`listnames`).
ADR-5092 holds the table of every input of a row with the write that changes it, its event and the rows it names.

**Every row, and the safety net** (the job `models.lists`, `Pass`). It computes three kinds of due work, each with
its share of every pass (`DUE`): a pair without a row
that stands (none, as in a hub that was restored - a new member is named by the entry of the log as well -, one of an
earlier membership, or one with a failed computation since); every row after the start of the hub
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
sweep therefore keeps one mark: in every pass, once it has read its pairs and what they share, and within a long pass
once per `EVERY`, it stores the hub clock as `alive_at` (`ALIVE`). A pass that fails before it could judge its pairs
renews nothing, so while passes keep failing every row runs out by its own age. `since` is the time from which that
mark was never older than `STALE`: a pass that finds it older sets `since` to its own time, because nobody computed
anything in between. The first mark of a hub sets it `STALE` before its own time, which keeps answered exactly what
the age of a row answered until then.

**Who reads it.** `served` reads one row by its key. It answers a row while it is younger than `STALE`, and an older
one while the mark is younger than `STALE` and the row is not from before `since` (`ANSWERED`): the jobs lived all the
time since it was computed, so every change had its event and the sweep looked for what no event named. After an outage
longer than `STALE` the rows from before it are answered to nobody until they are computed again. Without a row that
is answered the answer holds the caller's stored default, no model and `computed_at` null, and nothing is computed for
it. The right `org:member` is checked before, so nobody reads a row after leaving the organization.

**A row is answered only while it is valid for its pair and the membership** (migration
`20270102073147_org_model_list_valid`, ADR-5092 decision 16; `ANSWERED` is the one rule of the request, the frame and
the order of the sweep). The mark says that the jobs live, not that each pair was computed, so a row says two things
of its own. `joined_seq` is the membership it was computed for, read before the computation (`put`): a row is
answered only to the membership the pair has now, so after a person joined an organization again the row of the
earlier membership is answered no more. `failed_at` says that a computation of the pair failed since the row was
stored (`_stored`, `FAILED`): such a row is answered by its age alone, so it runs out `STALE` after its own
computation however long the failure lasts, and a stored row of a computation that began after the failure clears
it. Success and failure are ordered by the time their attempt began, not by their commits: a computation that began
before a failure and is stored after it leaves the failure on the row, and a failure of a pair without a row is kept
as a row that carries it alone, with no list and no time of a computation (`FAILED`, `KEEP`). The sweep takes the
pairs without a list, the failed ones and the rows that stand and are due in turns, so that no kind keeps another
waiting (`DUE`), and it stores a failure no row says yet before it renews its mark (`Owed`). The mark vouches for
the rows that stand, so one rule says when a pass renews it (`Pass.__call__`): after the reads every pair depends
on, and only when its pairs hold such rows wherever one is due.

`PUT /v1/tasks/{task}/model` and the creation of a task never read this table: they decide from the data itself
(`agent_hub.models.allowed`, `agent_hub.agents.pinning`, `agent_hub.models.access`)."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable, Mapping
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
    " AND (m.org_id, m.principal_id) NOT IN (SELECT o.org_id, o.user_id"
    " FROM unnest(%(left_orgs)s::uuid[], %(left_users)s::uuid[]) AS o(org_id, user_id)) AND "
)
"""The active human members of every organization with the row each has, without those that failed within the last
`EVERY` (`left_out`). The pairs that are left out are read once into a set and every member is looked up in it, so
the time of the statement does not grow with their number times the members, whether the statement is planned with
the values of a call or, as a prepared statement of a connection of the pool, for any values."""
MOST_LEFT_OUT = round(INTERVAL_SECONDS / PAUSE_SECONDS)
"""The most pairs a job leaves out of its passes at a time: as many as the pauses of one `EVERY` allow it to compute.
Beyond it the pair that failed longest ago is left out no more and is simply due again (`_left`)."""


def left_out(pairs: Iterable[tuple[UUID, UUID]]) -> dict[str, list[UUID]]:
    """The values by which `DUE` and `NAMED` leave `pairs` out: their organizations and their people, in one order."""
    found = list(pairs)
    return {"left_orgs": [org for org, _user in found], "left_users": [user for _org, user in found]}


_NOT_VALID = "(l.computed_at IS NULL OR l.failed_at IS NOT NULL OR l.joined_seq IS DISTINCT FROM m.joined_seq)"
"""A pair without a row that stands (module docstring, "Who reads it"): it has none, a computation of it failed since,
or its row was computed for another membership."""
_REASON = f"CASE WHEN {_NOT_VALID} THEN 0 WHEN l.computed_at < %(everyone)s::timestamptz THEN 1 ELSE 2 END"
STANDS = 2
"""The kind of a due pair whose row stands (`DUE`): 0 a pair without a list, 1 one whose computation failed."""
_KIND = (
    "CASE WHEN l.failed_at IS NOT NULL THEN 1"
    f" WHEN l.computed_at IS NULL OR l.joined_seq IS DISTINCT FROM m.joined_seq THEN 0 ELSE {STANDS} END"
)
DUE = (
    "SELECT d.org_id, d.principal_id, d.computed_at, d.reason, d.kind, d.standing"
    f" FROM (SELECT m.org_id, m.principal_id, l.computed_at, {_REASON} AS reason, {_KIND} AS kind,"
    f" count(*) FILTER (WHERE {_KIND} = {STANDS}) OVER () AS standing,"
    f" row_number() OVER (PARTITION BY {_KIND}"
    f" ORDER BY {_REASON}, l.failed_at, l.computed_at, m.org_id, m.principal_id) AS place{_PAIRS}"
    f"({_NOT_VALID} OR l.computed_at < %(everyone)s::timestamptz OR l.computed_at <= %(before)s)) d"
    " ORDER BY d.place, d.kind, d.org_id, d.principal_id LIMIT %(count)s"
)
"""The next pairs of the sweep (module docstring) with the time of the row each has, its reason, its kind and the
number of due pairs whose row stands (`standing`).

What is due is of three kinds, and each has its share of a pass whatever the number of the others: a pair without a
list or with one of an earlier membership, a pair whose computation failed, and a pair whose row stands and is due -
every row while all are asked for, then the old ones, the oldest first. They are taken in turns, one of each kind
(`place`), so each kind gets a third of the pass and what one does not use goes to the others; within a turn the pair
without a list comes first. Among the failed pairs the one whose failure is the oldest comes first, so they take
their turns as well. No kind waits for another to run dry: a row that stands and is due is computed within as many
passes as its place among such rows needs at a third of a pass each, however many pairs keep failing."""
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
    + "SELECT m.org_id, m.principal_id, l.computed_at, l.due_at"
    + _PAIRS
    + "(((l.computed_at IS NULL OR l.computed_at < %(asked)s::timestamptz)"
    " AND (m.principal_id = ANY(%(users)s::uuid[]) OR l.access_keys ?| %(keys)s::text[]"
    " OR m.org_id IN " + _NAMED_ORGS + " OR m.principal_id IN (SELECT a.principal_id FROM hub.org_member a"
    " WHERE a.kind = 'user' AND a.org_id = ANY(%(orgs)s::uuid[]))"
    " OR (m.principal_id IN (SELECT a.principal_id FROM hub.org_member a"
    " WHERE a.kind = 'user' AND a.org_id IN " + _NAMED_ORGS + ")"
    " AND EXISTS (SELECT 1 FROM hub.org o WHERE o.id = m.org_id AND o.private))))"
    " OR (%(urgent)s::boolean AND (l.due_at <= %(now)s"
    " OR EXISTS (SELECT 1 FROM hub.access_pending p WHERE p.user_id = m.principal_id"
    " AND p.occasion IN ('owner', 'credential') AND p.requested_at >= l.computed_at - %(margin)s::interval))))"
    " ORDER BY l.computed_at NULLS FIRST, m.org_id, m.principal_id LIMIT %(count)s"
)
"""The pairs a write named and, with `urgent`, those a kept change of the person concerns or whose time has passed
(module docstring), with the time of the row each has: a pass asks for the urgent ones alone, without a name, and for
each batch of names without them. A named device stands for the organizations it is or was a member of. A named
organization stands for the organizations that show a record of it or of its members as well (`_NAMED_WITH`): an
entry of its log may change the verdict on such a record wherever it is released. An organization named by itself
(`orgs`, not by a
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
    "(EXISTS (SELECT 1 FROM hub.org_member c WHERE c.org_id = {row}.org_id AND c.principal_id = {row}.user_id"
    " AND c.removed_seq IS NULL AND c.joined_seq = {row}.joined_seq)"
    " AND ({row}.computed_at > %(fresh)s OR ({row}.failed_at IS NULL AND EXISTS (SELECT 1"
    " FROM hub.org_model_list_alive a WHERE a.alive_at > %(fresh)s AND {row}.computed_at >= a.since))))"
)
"""Whether the row `{row}` is answered at the time `fresh` is `STALE` before, the one rule of every reader (module
docstring, "Who reads it"). It was computed for the membership the pair has now (`joined_seq`), and it is younger than
`STALE` or stands by the mark of the jobs: no computation of the pair failed since (`failed_at`), the mark is younger
than `STALE` and the row is not from before its `since`. The membership and the mark are each read by their primary
key."""
MEMBERSHIP = (
    "SELECT joined_seq FROM hub.org_member"
    " WHERE org_id = %s AND principal_id = %s AND kind = 'user' AND removed_seq IS NULL"
)
"""The membership a pair has now, by its primary key: the row computed after this read is stored for it (`put`)."""
FAILED = (
    "INSERT INTO hub.org_model_list AS l (org_id, user_id, failed_at) VALUES (%(org)s, %(user)s, %(now)s)"
    " ON CONFLICT (org_id, user_id) DO UPDATE SET failed_at = EXCLUDED.failed_at"
    " WHERE (l.computed_at IS NULL OR l.computed_at <= EXCLUDED.failed_at)"
    " AND (l.failed_at IS NULL OR l.failed_at < EXCLUDED.failed_at)"
)
"""Store that the computation of a pair that began at `now` failed: on the row the pair has, unless that row is of a
computation that began later, and for a pair without a row as a row that carries the failure alone (no list, no
time of a computation, answered to nobody). A row with a failure is answered by its age alone (`ANSWERED`), until a
computation of the pair that began after the failure is stored (`KEEP`). Success and failure are ordered by the time
their attempt began, never by the order of their commits; at the same time the failure stands."""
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
    "WITH before AS (SELECT org_id, user_id, listed, computed_at, joined_seq, failed_at FROM hub.org_model_list"
    " WHERE org_id = %(org)s AND user_id = %(user)s)"
    " INSERT INTO hub.org_model_list AS l (org_id, user_id, listed, due_at, computed_at, access_keys, joined_seq)"
    " VALUES (%(org)s, %(user)s, %(listed)s, %(due)s, %(now)s, %(keys)s, %(joined)s)"
    " ON CONFLICT (org_id, user_id) DO UPDATE"
    " SET listed = EXCLUDED.listed, due_at = EXCLUDED.due_at, computed_at = EXCLUDED.computed_at,"
    " access_keys = EXCLUDED.access_keys, joined_seq = EXCLUDED.joined_seq,"
    " failed_at = CASE WHEN l.failed_at >= EXCLUDED.computed_at THEN l.failed_at END"
    " WHERE l.joined_seq < EXCLUDED.joined_seq"
    " OR ((l.computed_at IS NULL OR l.computed_at <= EXCLUDED.computed_at)"
    " AND (l.joined_seq IS NULL OR l.joined_seq = EXCLUDED.joined_seq))"
    " RETURNING EXISTS (SELECT 1 FROM before b WHERE b.listed = l.listed),"
    " EXISTS (SELECT 1 FROM before b WHERE " + ANSWERED.format(row="b") + ")"
)
"""Store the row for the membership `joined` unless a later computation for that membership, or one for a later
membership, stands there; a row of an earlier membership always gives way, and so does a row that carries a failure
alone. Storing clears `failed_at` only when this computation began after the failure: a failure of a later attempt
stays on the row, whichever of the two was committed first (`FAILED`). It answers one row when it stored: whether the
row before said the same, and whether the row before was answered at the time `fresh` is `STALE` before (`ANSWERED`);
both false without a row before. The row before is read by its key in the same statement."""
SERVED = (
    "SELECT l.listed, l.computed_at FROM hub.org_model_list l"
    " WHERE l.org_id = %(org)s AND l.user_id = %(user)s AND " + ANSWERED.format(row="l")
)


class Nearest:
    """The earliest time a stored row names that no pass of the named job has taken yet, in the memory of the process
    and for both jobs (module docstring, "One rule for the pauses"). Every row stored with a time says it (`note`); a
    pass of the named job forgets a time that has come when it begins to compute what is due (`taken`) and sets the
    time anew from the database when it ends (`settle`)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._at: datetime | None = None
        self._notes = 0

    def note(self, due: datetime) -> bool:
        """A row was stored that names `due`; whether that is earlier than what was known, so the named job is to be
        woken for it."""
        with self._lock:
            if self._at is not None and self._at <= due:
                return False
            self._at, self._notes = due, self._notes + 1
            return True

    def at(self) -> datetime | None:
        with self._lock:
            return self._at

    def notes(self) -> int:
        """How often an earlier time was noted: `settle` compares it with the number from before its read."""
        with self._lock:
            return self._notes

    def come(self, at: datetime) -> datetime | None:
        """The known time when it has come at `at`, else None."""
        with self._lock:
            return self._at if self._at is not None and self._at <= at else None

    def within(self, at: datetime, most: float) -> float:
        """The seconds a pass may pause at `at`: `most`, but never past the known time."""
        with self._lock:
            left = most if self._at is None else (self._at - at).total_seconds()
        return max(0.0, min(most, left))

    def taken(self, at: datetime) -> None:
        """A pass of the named job asks at `at` for what is due: a known time that has come is its work now."""
        with self._lock:
            if self._at is not None and self._at <= at:
                self._at = None

    def settle(self, notes: int, found: datetime | None) -> datetime | None:
        """The earliest time the stored rows name, as read after `notes` was taken: it is what is known from now on,
        unless an earlier time was noted during the read, which then stays. What is known."""
        with self._lock:
            if self._notes == notes or self._at is None or (found is not None and found < self._at):
                self._at = found
            return self._at

    def forget(self) -> None:
        with self._lock:
            self._at = None


NEAREST = Nearest()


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
    joined: int,
    keys: set[str] | frozenset[str] = frozenset(),
    at: datetime | None = None,
) -> Stored | None:
    """Store the row for the membership `joined` (`MEMBERSHIP`) with the access keys its computation read (`keys`);
    one of a later computation stays, and then the answer is None. `now` is the time of the computation and `at` the
    hub clock of this write (`now` without one).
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
        "joined": joined,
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
    being answered since. None when a later computation stands there.

    The membership of the pair is read before anything of the list, in the transaction of the computation: what that
    reads afterwards is never older than the membership the row is stored for, so a row names a membership only when
    it was computed for it. A pair that is no member any more is computed no more (None)."""
    with context.pool.connection() as connection:
        with limits.watched() as keys, connection.transaction():
            member = connection.execute(MEMBERSHIP, (org, user)).fetchone()
            if member is None:
                return None
            answer = compute(connection, org, user, shared)
        with connection.transaction():
            kept = keep(connection, org, user, answer, shared.now, joined=member[0], keys=keys, at=context.clock())
    if kept is not None and kept.told:
        try:
            announce(org, user, shared.now)
        except Exception as error:  # the row is stored: a frame that fails is no failed computation of it
            LOG.warning("models.lists_unannounced org=%s user=%s error=%s", org, user, type(error).__name__)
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
Due = tuple[UUID, UUID, datetime | None]
"""A pair of an organization and a person that is due, with the time of the row it has."""


NOT_STORED = Stored(told=False, missed=False, due=None)
"""What a pair of a pass answers whose row a later computation kept (`_stored`)."""


class Owed:
    """The pairs whose computation failed and whose row does not say so yet, in the memory of the process: `mark`
    stores it on each row (`FAILED`). The sweep stores what is owed before it says that the jobs live (`_alive`), and
    while that write fails it renews nothing. What a renewed mark vouches for is therefore exactly this: the sweep of
    this process read its pairs and what they share at that time, and every failed computation this process knows of
    is stored on its row. It says nothing of a failure another process still owes, nor of one this process forgot
    when it ended."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pairs: dict[tuple[UUID, UUID], datetime] = {}

    def add(self, org: UUID, user: UUID, at: datetime) -> None:
        with self._lock:
            self._pairs[org, user] = max(at, self._pairs.get((org, user), at))

    def mark(self, context: Any) -> None:
        """Store every failure that is owed, each in a transaction of its own; one that cannot be stored stays owed
        and is the error of this call."""
        with self._lock:
            pairs = dict(self._pairs)
        for (org, user), at in pairs.items():
            with context.pool.connection() as connection, connection.transaction():
                connection.execute(NO_DISK_WAIT)
                connection.execute(FAILED, {"org": org, "user": user, "now": at})
            with self._lock:
                if self._pairs.get((org, user)) == at:
                    del self._pairs[org, user]

    def forget(self) -> None:
        with self._lock:
            self._pairs.clear()


OWED = Owed()


def _left(failed: Failed, org: UUID, user: UUID, at: datetime) -> None:
    """Leave a pair that failed at `at` out of the passes of the next `EVERY`, as the newest of at most
    `MOST_LEFT_OUT`: beyond that the pair that failed longest ago is dropped and is due again like any pair whose row
    says that a computation failed, so nothing is lost with it."""
    failed.pop((org, user), None)
    failed[org, user] = at
    while len(failed) > MOST_LEFT_OUT:
        del failed[next(iter(failed))]


def _stored(context: Any, org: UUID, user: UUID, shared: Shared, failed: Failed) -> Stored | None:
    """`put` of one pair of a pass: what it found (`NOT_STORED` where a later computation stands), None for a pair
    that failed (logged, and left out of the passes of the next `EVERY`). The row of such a pair says from then on
    that a computation failed (`FAILED`), also where the pair had none: it is answered by its age alone until a
    computation of the pair that began later is stored.
    Where that cannot be stored either, it stays owed and the sweep stores it before its next mark (`Owed`)."""
    try:
        return put(context, org, user, shared) or NOT_STORED
    except Exception as error:
        _left(failed, org, user, shared.now)
        LOG.warning("models.lists_failed org=%s user=%s error=%s", org, user, type(error).__name__)
        OWED.add(org, user, shared.now)
        try:
            OWED.mark(context)
        except Exception as again:
            LOG.warning("models.lists_failed_unmarked org=%s user=%s error=%s", org, user, type(again).__name__)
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


def _come(due: datetime | None, now: datetime) -> bool:
    """Whether the time a row names has come at `now`."""
    return due is not None and due <= now


def _lasting(failed: Failed, now: datetime) -> Failed:
    return {pair: at for pair, at in failed.items() if at > now - EVERY}


def _alive(context: Any, at: datetime) -> datetime:
    """Store that the sweep lives at `at` (`ALIVE`, module docstring); since when it did without a gap longer than
    `STALE`. Like a row, the mark is written again all the time, so its commit does not wait for the disk. A failure
    of a pair that no row says yet is stored first (`Owed`); while that fails, so does this call, and the mark stays
    as it was."""
    OWED.mark(context)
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
        self.reached = True
        """Whether the pairs of the running pass hold a row that stands and is due wherever one is: only such a pass
        renews the mark, which vouches for those rows (`__call__`)."""

    def _due(self, context: Any, now: datetime) -> list[tuple[UUID, UUID, datetime | None, int]]:
        """The pairs of this pass with the time of the row each has and the reason (`DUE`)."""
        if ASKED.take_everyone() or self.asked is None:
            self.everyone = True
            self.asked = now
        named = {
            "before": now - EVERY,
            "everyone": self.asked if self.everyone else None,
            **left_out(self.failed),
            "count": PAIRS,
        }
        with context.pool.connection() as connection, connection.transaction():
            rows = connection.execute(DUE, named).fetchall()
        # rows that stand are due and this pass holds none of them: only a pass of fewer pairs than there are kinds
        self.reached = not any(row[5] for row in rows) or any(row[4] == STANDS for row in rows)
        return [(org, user, computed, int(reason)) for org, user, computed, reason, _kind, _standing in rows]

    def __call__(self, context: Any, *, sleep: Callable[[float], None] = time.sleep) -> int:
        """One pass on the hub clock; the number of rows stored."""
        now, stored = context.clock(), 0
        self.failed = _lasting(self.failed, now)
        # the mark vouches only for what this pass established, one rule: it is renewed after the reads every pair
        # depends on, and only by a pass whose pairs hold the rows that stand and are due with their share (`DUE`).
        # A pass that fails before it could judge its pairs, or that reaches no such row although one is due, renews
        # nothing, and every row runs out by its own age
        pairs = self._due(context, now)
        shared = shared_at(context, now) if pairs else None
        since, marked = (_alive(context, now) if self.reached else now), now
        if shared is None:
            self.everyone = False
            return 0
        for org, user, computed, reason in pairs:
            kept = _stored(context, org, user, shared, self.failed)
            if kept is not None:
                stored += 1
                if kept.due is not None and NEAREST.note(kept.due):
                    # the row names an earlier time than any known: the named job is woken at the commit of the row,
                    # before the pause and the pairs that follow, and no pause of that job goes past that time
                    wake(NAMED_NAME)
                if kept.missed and reason == OLD and computed is not None:
                    # the safety net found what no event named: a defect of the event path (KONZEPT E-105 point 6)
                    age = int((now - computed).total_seconds())
                    LOG.warning("models.lists_event_missed org=%s user=%s age_seconds=%d", org, user, age)
            sleep(PAUSE_SECONDS)
            at = context.clock()
            if self.reached and at - marked >= EVERY:  # a pass that takes long still says that the job lives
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
    """The hub clock at which the names were taken: a row computed since is not due for them again. Neither the
    names nor the time of a batch ever change."""


MOST_ASKED = 4
"""The most batches one round of the named job asks for, each with one statement: the newest ones and the oldest."""
OLDEST_EVERY = 4
"""Of so many pairs the named job computes, one is of its oldest batch while that has rows left."""


class Named:
    """The job `models.lists_named` (module docstring): the rows a committed write named, a kept change of a person
    concerns or whose time has passed, at once. What was named, the time it was taken at and the failures of the last
    `EVERY` live in the hub's process."""

    def __init__(self) -> None:
        self.failed: Failed = {}
        self.batches: list[Batch] = []
        """What was named and is not through yet, the oldest batch first: each keeps its names and the time they
        were taken at until a round finds no more of it."""
        self.turn = 0
        """The pairs computed so far, over all passes: every `OLDEST_EVERY`-th is of the oldest batch."""
        self.done: set[tuple[UUID, UUID]] = set()
        """The pairs the running pass stored."""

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
        """Take what was named since the last round, always as a batch of its own with the time of this round: no
        batch ever grows or gets a new time, so no row is due again because other names arrived. What was taken, and
        its batch."""
        if ASKED.take_personal():
            self.done.clear()  # a change was kept since: it may be of a person whose row this pass stored already
        taken = ASKED.take()
        if not taken:
            return taken, None
        taken.users |= {owner for owner in map(_own_owner, taken.keys) if owner is not None}
        self.batches.append(Batch(taken, now))
        return taken, self.batches[-1]

    def _bound(self) -> None:
        """What waits behind the oldest batch stays bounded as the names nobody took are: beyond
        `listnames.MOST_KEPT` every row stands for it, which the sweep computes."""
        if sum(batch.names.count() for batch in self.batches[1:]) > listnames.MOST_KEPT:
            del self.batches[1:]
            listnames.named(everyone=True)

    def _rows(self, context: Any, now: datetime, batch: Batch | None, count: int) -> list[Due]:
        """At most `count` pairs of a batch with the time of the row each has, or without a batch the urgent ones: a
        kept change of a person and a row whose time has passed (`NAMED`, one statement)."""
        names = Names() if batch is None else batch.names
        named = {
            "now": now,
            "urgent": batch is None,
            "asked": None if batch is None else batch.asked,
            "orgs": list(names.orgs),
            "users": list(names.users),
            "keys": sorted(names.keys),
            "devices": list(names.devices),
            "margin": MARGIN,
            **left_out(self.failed),
            "count": count,
        }
        with context.pool.connection() as connection, connection.transaction():
            rows = connection.execute(NAMED, named).fetchall()
        if batch is None:
            # a pair this pass stored is urgent again only when the time its stored row names has come, whichever job
            # stored that row last: a kept change counts for `MARGIN` after the row's time, and the pass that follows
            # after `FOLLOW_SECONDS` is the one for it
            rows = [row for row in rows if row[:2] not in self.done or _come(row[3], now)]
        return [(org, user, computed) for org, user, computed, _due_at in rows]

    def _due(self, context: Any, now: datetime, most: int | None = None) -> list[Due]:
        """The pairs of one round in their order, at most `most` (`PAIRS` without one), with the time of the row each
        has. What was named meanwhile is taken first. Then the round asks, each with one statement and half of what
        it may still take: for the urgent pairs, for the newest batches and at last for the oldest one, at most
        `MOST_ASKED` batches. A batch of which nothing is left is through and forgotten. The urgent pairs come first
        and the newer batches before the older ones, but every `OLDEST_EVERY`-th pair the job computes is of the
        oldest batch, so that one goes on whatever is named, and each batch is the oldest in the end.

        A named platform device stands for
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
        most = PAIRS if most is None else most
        seen: set[tuple[UUID, UUID]] = set()

        def new(rows: list[Due]) -> list[Due]:
            found = [row for row in rows if row[:2] not in seen]
            seen.update(row[:2] for row in found)
            return found

        # the urgent pairs, without those this pass stored whose time has not come (`_rows`)
        front = new(self._rows(context, now, None, max(1, most // 2) + len(self.done)))
        for newer in self.batches[:0:-1][: MOST_ASKED - 1]:  # the newest first, without the oldest
            left = most - len(front)
            if left <= 0:
                break
            rows = self._rows(context, now, newer, max(1, left // 2))
            if not rows:
                self.batches.remove(newer)
            front += new(rows)
        oldest: list[Due] = []
        if self.batches:
            rows = self._rows(context, now, self.batches[0], most)
            if not rows:
                del self.batches[0]
            oldest = new(rows)
        pairs: list[Due] = []
        while len(pairs) < most and (front or oldest):
            its_turn = (self.turn + len(pairs)) % OLDEST_EVERY == OLDEST_EVERY - 1
            pairs.append(oldest.pop(0) if oldest and (its_turn or not front) else front.pop(0))
        return pairs

    def _timer(self, context: Any, now: datetime, *, last: datetime | None) -> None:
        """Ask the loop for the next pass at the earliest time a stored row names: the state that follows is computed
        at that moment, by one wait of the loop and no polling. `last`: the time of the last rows this pass computed,
        None when it computed none. A kept change of a person committed while its row was computed is found only
        `MARGIN` after the row's time, so one pass follows then; it asks for no further one when it finds nothing.

        The loop waits from the end of the pass, so each wait is what is left of its time at the hub clock of this
        call, not at `now`, the beginning of the last round: a time that passed meanwhile is a pass at once. The time
        read here is what both jobs know from now on (`NEAREST`), unless a row stored during the read names an
        earlier one."""
        notes = NEAREST.notes()
        with context.pool.connection() as connection, connection.transaction():
            row = connection.execute(NEXT_DUE, (now,)).fetchone()
        known = NEAREST.settle(notes, None if row is None else row[0])
        at = context.clock()
        waits = [] if last is None else [FOLLOW_SECONDS - (at - last).total_seconds()]
        if known is not None:
            waits.append((known - at).total_seconds())
        wait = max(0.0, min([INTERVAL_SECONDS, *waits]))
        if wait < INTERVAL_SECONDS:  # a time no earlier than the period is the period the loop waits anyway
            next_pass(NAMED_NAME, wait)

    def __call__(self, context: Any, *, sleep: Callable[[float], None] = time.sleep) -> int:
        """One pass on the hub clock, in rounds (module docstring, "One rule for the pauses"); the number of rows
        stored. A round takes what was named, asks for what is due in its order (`_due`) and computes it, and it ends
        after the pair during whose pause rows were named, a person's change was kept or a time a row names has
        come: the next round begins at once with that work in front. The pass ends when nothing is left or after
        `PAIRS` pairs, and then the next one goes on at once."""
        now, stored, computed = context.clock(), 0, 0
        last: datetime | None = None
        self.failed = _lasting(self.failed, now)
        self.done = set()
        while computed < PAIRS:
            now = context.clock()
            NEAREST.taken(now)
            plan = self._due(context, now, PAIRS - computed)
            if not plan:
                if self.batches:  # a batch was through, and one that waited behind it is asked for now
                    continue
                break
            shared, last = shared_at(context, now), now
            for org, user, _computed in plan:
                kept = _stored(context, org, user, shared, self.failed)
                computed += 1
                self.turn += 1
                if kept is not None:
                    stored += 1
                    self.done.add((org, user))
                    if kept.due is not None:
                        NEAREST.note(kept.due)
                sleep(NEAREST.within(context.clock(), PAUSE_SECONDS))
                if ASKED.waiting() or NEAREST.come(context.clock()) is not None:
                    break
        if computed >= PAIRS or self.batches:
            next_pass(NAMED_NAME, 0.0)  # more is due: the next pass goes on at once
        else:
            self._timer(context, now, last=last)
        return stored


def served(connection: Connection, org: UUID, user: UUID, now: datetime) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/models`: the stored row as it is with the time of its computation; without
    one that may be answered the caller's stored default, no model and no time (module docstring)."""
    # the row, the membership of the pair and the mark of the jobs are each read by their primary key
    row = connection.execute(SERVED, {"org": org, "user": user, "fresh": now - STALE}).fetchone()
    if row is None:
        return {"default": choice.default_of(connection, user), "models": [], "withheld": [], "computed_at": None}
    answer, computed = row
    return {**answer, "computed_at": format_time(computed)}
