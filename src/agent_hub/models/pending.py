"""The model access decisions a request or a device push leaves for just after its answer (ADR-818 section 6;
ADR-1191 section 4, "accept and return"; migration `20261218193348_access_pending`).

A change that can change which access the live sessions of an owner or a task may use decides those sessions again
(`agent_hub.models.occasions`). Each session's decision walks its accesses, so a request that decided every live
session of an owner in its own transaction grew with their number and crossed 100 ms. Such a request now writes its
change and one row of `hub.access_pending` in the same transaction (`owner`, `task`, `credential`; a device push
`session` and `access`), keeping the request's time and trigger, and records the signal `access.pending` on its
`Effects`. After its commit the subscriber queues a drain on threads of the notification worker made for these
decisions (`agent_hub.notifications.signals.LANES`), which decides the open rows right after the answer:

1. one short transaction finds the sessions of a row (`asked`): the owner's or the task's live sessions, the session
   a device reported on, the live sessions without an access that a read access may serve (each looked at without a
   lock first, `access.changes`, as before), or the sessions of a stored or removed record - a stored
   one, but none that was removed or logged out, also ends the blocks a renewed own subscription ends
   (`occasions.credential_sessions`, the task rows locked before the first audit row, as before);
2. each session is looked at without any lock first (`access.changes`, as the periodic review does), and only one whose
   order would change is decided again in one short transaction (`access.decide_again` of that session alone, with the
   row's trigger, `after_answer`: the hold by urgency begins and ends here, as in the periodic review), and its frames,
   hints and notification rows go out after its commit - the decisions, audit rows, notifications and the lock
   order (the audit chain, then the task row) are those the request made before; the row of a `subagent.request` whose
   child starts on another device than its parent's (`session` with the trigger `child`,
   `agent_hub.operations.children.create_child`) makes the child's first decision instead and announces the child
   (`agent_hub.sessions.child_retry.begin`), and is closed in that same transaction, because the state of the child's
   device leaves the child out while the row is open (`agent_hub.device.state.LIVE_SQL`);
3. one statement closes the row's version (`pos`): a request that made the row open again meanwhile keeps it open.

**Two lanes.** The first decision of a subagent (trigger `child`) waits for no decision made again: its rows are drained
on a thread of their own (`CHILDREN`), all others on another one (`DECISIONS`). Within each lane the rows are decided in
the order they were opened (`pos`), so the facts of one push are decided in their order; a `subagent.request` is a
request of its own and shares no push with another row. One earlier row does change what a first decision finds: a
stored own login ends the blocks of the former one only in its own row (`occasions.credential_sessions`). The child's
lane ends those blocks itself before it decides the child, also those of a login stored after the child was requested
(`_stored_logins`); the row stays open for the sessions it names. When such a login cannot be looked at, the child waits
for one more try, so a passing failure does not decide it by a block that is over; a lasting one holds it no longer. A
lane's job alone may leave that order: a row it left over because of a lock is decided after later ones of the same
pass, and a failed row after those of its wait. Each decision reads the facts as they stand then, so the last one
holds.

**No work twice.** Each lane has one drain at a time in a hub process (`_DRAINS`): the job leaves a lane alone while the
worker drains it, so no row is decided by both. Every row of one read was committed with its fact before that read, so
a session looked at for one row of it is not looked at again for a later row whose fact that look saw already
(`occasions.Seen`), and the subscriptions released for the waiting organizations are read once per read. Without this
the readings of many subscriptions, each with rows for the same sessions, cost rows times sessions.

A failure to find the sessions or to decide one of them is logged and stops no other session; the row then stays open
with one more failed attempt (`attempts`) and the time of its next try (`retry_at`, `RETRY_SECONDS` doubled per
attempt, at most `RETRY_MAX_SECONDS`), and it is decided again - every session of it - once that time has come. The
time of a decision is the request's while the row is younger than `GRACE_SECONDS`, else the hub's clock less that
grace: a row left over by a restart or retried is not decided at a time long past. The job `models.access_pending`
(`agent_hub.models.jobs`) drains the rows older than `GRACE_SECONDS` every `JOB_SECONDS`, so a row whose signal was
lost (a hub process that stopped after the commit) or whose retry is due is decided within that period; the job
`models.access_children` does the same for the subagents' rows every `CHILD_JOB_SECONDS`, however long the other
lane's work takes. Both jobs wait for a lock only for a moment: a row one of them left over because of one stays open
without a failed attempt and comes first in a pass of that job that follows soon (`agent_hub.jobs.turns`, ADR-4716
section 7).

`user_id` names the person whose live sessions a row concerns (migration `20261218193348_access_pending`): the owner
of the settings or the record, also for a device's write of it, the person who changed the task, the owner of the
session a device reported on, the owner of an access key that names one. `open_count` serves that person's open and
failed rows to `GET /v1/me` (`access_decisions`): while the count is not zero, the hub has not decided yet what a
change means for that person's live sessions. Its `children` are the subagents among them whose first decision is open,
with the time of the oldest request; a user with a platform role also reads those of the whole hub (`all_children`).
The parent's device names the wait as the reason `UNDECIDED` of the child (`agent_hub.operations.remote.listing`).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.jobs import turns
from agent_hub.models import access, limits, occasions
from agent_hub.notifications import signals as worker
from agent_hub.notifications.rules import Notification, publish_rows
from agent_hub.scheduler import settings as bound
from agent_hub.sessions.effects import Effects

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.scheduler")

OWNER, TASK, SESSION, ACCESS, CREDENTIAL = "owner", "task", "session", "access", "credential"
"""The occasions of a row (migration `20261218193348_access_pending`)."""
SIGNAL = "access.pending"
"""The signal a writer of rows records on its `Effects`: the worker drains the open rows after the commit."""
CHILD_SIGNAL = "access.pending_child"
"""The same for the row of a subagent's first decision, on its own lane."""
GRACE_SECONDS = 10.0
"""How long a row is the worker's alone: the job drains only older rows, and a row older than this is decided at the
hub's time less this grace instead of the request's."""
JOB_SECONDS = 30.0
"""The period of the job `models.access_pending`."""
CHILD_JOB_SECONDS = 10.0
"""The period of the job `models.access_children`."""
UNDECIDED = "access_pending"
"""Why a subagent placed on a device does not start yet: the hub has not decided its model access."""
CHILDREN, DECISIONS = worker.CHILDREN, worker.DECISIONS
_DRAINS: Mapping[str, threading.RLock] = {CHILDREN: threading.RLock(), DECISIONS: threading.RLock()}
"""Held by the one drain of a lane in this process (module docstring, "No work twice")."""
BATCH = 100
"""The open rows one read of a drain takes; a drain reads again until a read takes fewer."""
RETRY_SECONDS = 30.0
"""The wait before the first retry of a row whose decision failed; it doubles with each failed attempt."""
RETRY_MAX_SECONDS = 3600.0
"""The longest wait between two tries of a row whose decision keeps failing."""
LEFT: Mapping[str, turns.Turns[int]] = {
    CHILDREN: turns.Turns("models.access_children"),
    DECISIONS: turns.Turns("models.access_pending"),
}
"""The versions (`pos`) of the rows another transaction's lock left over in a pass of a lane's job."""
_PART: Mapping[str, dict[int, set[UUID]]] = {CHILDREN: {}, DECISIONS: {}}
"""The sessions a lane's job decided already of a row it left over, by the row's version; only that job's one pass uses
them, and a restart decides them once more."""
_FOUND: Mapping[str, dict[int, dict[int, list[UUID]]]] = {CHILDREN: {}, DECISIONS: {}}
"""The stored own logins whose blocks a lane's job ended already for a row it left over, by that row's version, each
login's row by its own version with the sessions it names: kept like `_PART`, so a pass may end after that wait."""

_REOPEN = (
    " ON CONFLICT (occasion, subject, trigger) DO UPDATE SET user_id = EXCLUDED.user_id, kind = EXCLUDED.kind,"
    " record_id = EXCLUDED.record_id, removed = EXCLUDED.removed, pos = DEFAULT,"
    " requested_at = EXCLUDED.requested_at, decided_at = NULL, attempts = 0, retry_at = NULL"
)
"""An existing row is made open again with the new request's values, a new `pos` and no failed attempt."""
_UPSERT = (
    "INSERT INTO hub.access_pending (occasion, subject, trigger, user_id, kind, record_id, removed, requested_at)"
    " SELECT %s, subject, %s, %s, %s, %s, %s, %s FROM unnest(%s::text[]) AS subject ORDER BY subject" + _REOPEN
)
"""One open row per subject (in the order of the subjects, so two writers of the same subjects never wait for each
other in turn)."""
_UPSERT_SESSIONS = (
    "INSERT INTO hub.access_pending (occasion, subject, trigger, user_id, kind, record_id, removed, requested_at)"
    " SELECT 'session', s.id::text, %s, s.owner_id, NULL, NULL, false, %s FROM hub.session s"
    " WHERE s.id = ANY(%s::uuid[]) ORDER BY 2" + _REOPEN
)
"""One open row per session a device reported on, with the session's owner (in the order of the subjects)."""
_RECORD_OWNERS = "SELECT id::text, owner_id FROM hub.credential WHERE id = ANY(%s::uuid[])"
"""The owners of the records some access keys of further subscriptions name."""
_OPEN = (
    "SELECT occasion, subject, trigger, user_id, kind, record_id, removed, pos, requested_at, attempts"
    " FROM hub.access_pending WHERE decided_at IS NULL AND requested_at <= COALESCE(%s::timestamptz, 'infinity')"
    " AND (retry_at IS NULL OR retry_at <= %s)"
    " AND (%s::boolean IS NULL OR (trigger = 'child') = %s::boolean) ORDER BY pos LIMIT %s"
)
"""The open rows whose next try is due, in the order they were opened, up to a time or all of them (null), of one lane
(true: the subagents') or of both (null), by `access_pending_open`."""
_STORED = (
    "SELECT occasion, subject, trigger, user_id, kind, record_id, removed, pos, requested_at, attempts"
    " FROM hub.access_pending WHERE user_id = %s AND decided_at IS NULL AND occasion = 'credential' AND NOT removed"
    " AND record_id IS NULL ORDER BY pos"
)
"""The open rows of a person's own stored logins, by `access_pending_user_open`."""
_DECIDED = "UPDATE hub.access_pending SET decided_at = %s WHERE pos = %s AND decided_at IS NULL"
"""Close the version a drain decided (a later request gave the row a new `pos` and keeps it open)."""
_FAILED = "UPDATE hub.access_pending SET attempts = attempts + 1, retry_at = %s WHERE pos = %s AND decided_at IS NULL"
"""Keep the version whose decision failed open for its next try."""
_COUNT = (
    "SELECT count(*), min(requested_at), count(*) FILTER (WHERE attempts > 0),"
    " count(*) FILTER (WHERE trigger = 'child'), min(requested_at) FILTER (WHERE trigger = 'child')"
    " FROM hub.access_pending WHERE user_id = %s AND decided_at IS NULL"
)
"""A person's open rows, the time of the oldest and how many of them failed, and the subagents among them with the time
of the oldest one (`access_pending_user_open`)."""
_ALL_CHILDREN = (
    "SELECT count(*), min(requested_at) FROM hub.access_pending WHERE trigger = 'child' AND decided_at IS NULL"
)
"""Every subagent whose first decision is open, for the platform's operators (`access_pending_open`)."""
_PLATFORM_COUNT = (
    "SELECT count(*), min(requested_at), count(*) FILTER (WHERE attempts > 0) FROM hub.access_pending"
    " WHERE user_id IS NULL AND decided_at IS NULL"
)
"""The open rows that name no person - only the platform's token files of before 2026-12-27 (ADR-538) did - for the
platform's operators (`access_pending_open`: only the open rows are read)."""


@dataclass(frozen=True)
class Pending:
    """One open row of `hub.access_pending`."""

    occasion: str
    subject: str
    trigger: str
    user_id: UUID | None
    kind: str | None
    record_id: UUID | None
    removed: bool
    pos: int
    requested_at: datetime
    attempts: int = 0


def announce(effects: Effects, trigger: str | None = None) -> None:
    """Record the signal of the lane that decides a row of `trigger` once per `Effects`: with every row, and without a
    row (no `trigger`) when a provider's block of an access began or ended while no live session is on it, because the
    number of waiting subscriptions depends on the block as well (`agent_hub.health.signals`, ADR-4753). A drain
    without an open row reads once and decides nothing."""
    name = CHILD_SIGNAL if trigger == access.CHILD else SIGNAL
    if (name, {}) not in effects.signals:
        effects.signal(name)


def _write(  # noqa: PLR0917 - the columns of one row
    connection: Connection,
    effects: Effects,
    occasion: str,
    subjects: Sequence[str],
    trigger: str,
    at: datetime,
    user: UUID | None = None,
    kind: str | None = None,
    record: UUID | None = None,
    removed: bool = False,
) -> None:
    """Write the open rows of `subjects` in the caller's transaction and record the signal once per `Effects`."""
    connection.execute(_UPSERT, (occasion, trigger, user, kind, record, removed, at, sorted(set(subjects))))
    announce(effects, trigger)


def owner(connection: Connection, effects: Effects, user: UUID, at: datetime) -> None:
    """The owner's access settings changed (`PUT /v1/me/settings`): the owner's live sessions, trigger `setting`."""
    _write(connection, effects, OWNER, [str(user)], access.SETTING, at, user)


def task(connection: Connection, effects: Effects, task_id: UUID, trigger: str, at: datetime, *, user: UUID) -> None:
    """The task's consent (`access.CONSENT`) or model (`access.MODEL`) changed, by `user`: the task's live sessions."""
    _write(connection, effects, TASK, [str(task_id)], trigger, at, user)


def sessions(connection: Connection, effects: Effects, found: Sequence[UUID], trigger: str, at: datetime) -> None:
    """A device reported a fact about the access of `found` (an observation, a reading, a refusal), or a registration
    placed the child `found` on another device than its parent's (trigger `access.CHILD`): one row per session, for the
    session's owner."""
    if not found:
        return
    connection.execute(_UPSERT_SESSIONS, (trigger, at, sorted({str(session) for session in found})))
    announce(effects, trigger)


def owners(connection: Connection, keys: Sequence[str]) -> dict[str, UUID | None]:
    """The person each access key names (`limits.ACCESS_KEY`): the owner of an own subscription (`own:<owner>`,
    `own:<family>:<owner>`) and of a further subscription's record; None for a key that names
    no person."""
    found: dict[str, UUID | None] = dict.fromkeys(keys)
    found.update({key: UUID(limits.owned(key)[1]) for key in keys if key.startswith(limits.OWN)})
    records = [key for key in keys if limits.RECORD_RE.fullmatch(key)]
    if records:
        found.update({str(record): owner for record, owner in connection.execute(_RECORD_OWNERS, (records,))})
    return found


def accesses(connection: Connection, effects: Effects, keys: Sequence[str], trigger: str, at: datetime) -> None:
    """New readings of the accesses `keys`, or an answered request that ended the block of one (trigger
    `observation`): the live sessions without an access that they may serve (`occasions.serving`), one row per key,
    for the person the key names (`owners`)."""
    by_owner: dict[UUID | None, list[str]] = {}
    for key, person in owners(connection, keys).items():
        by_owner.setdefault(person, []).append(key)
    for person, named in by_owner.items():
        _write(connection, effects, ACCESS, named, trigger, at, person)


def credential(
    connection: Connection,
    effects: Effects,
    user: UUID,
    kind: str,
    at: datetime,
    *,
    record: UUID | None = None,
    removed: bool = False,
) -> None:
    """A record of the owner's model access was stored, or `removed` - so is the login of a primary one its owner logged
    out - (`occasions.credential_sessions`): `record` names a
    further subscription, None the owner's own record of `kind`. Nothing for a kind that is no model access."""
    if kind not in occasions.KINDS:
        return
    subject = f"{user}/{kind}/{'' if record is None else record}/{'removed' if removed else 'stored'}"
    trigger = access.STORED if record is None else access.RELEASE
    _write(connection, effects, CREDENTIAL, [subject], trigger, at, user, kind, record, removed)


def _open(count: Any, oldest: datetime | None) -> dict[str, Any]:
    return {"pending": int(count), "oldest_requested_at": None if oldest is None else format_time(oldest)}


def _counted(row: Any) -> dict[str, Any]:
    found = cast(tuple[Any, ...], row)
    return {**_open(found[0], found[1]), "failed": int(found[2])}


def open_count(connection: Connection, user: UUID, *, platform: bool = False) -> dict[str, Any]:
    """`access_decisions` of `GET /v1/me`: how many decisions that concern the person's live sessions are still open,
    the time of the oldest one's change (null while none is open) and how many of them failed and wait for their
    next try, and `children`, the subagents among them that wait for their first decision; for a person with a
    platform role (`platform`) also `platform`, the same of the rows that name no person, and `all_children`, the
    waiting subagents of every person."""
    row = cast(tuple[Any, ...], connection.execute(_COUNT, (user,)).fetchone())
    found = {**_counted(row), "children": _open(row[3], row[4])}
    if platform:
        found["platform"] = _counted(connection.execute(_PLATFORM_COUNT).fetchone())
        found["all_children"] = _open(*cast(tuple[Any, Any], connection.execute(_ALL_CHILDREN).fetchone()))
    return found


def asked(
    connection: Connection,
    row: Pending,
    now: datetime,
    config: Any,
    verified: access.Pass,
    *,
    seen: occasions.Seen | None = None,
) -> list[UUID]:
    """The sessions of `row` (module docstring, step 1), in the caller's transaction; `seen`: what the read of rows
    `row` belongs to knows already."""
    if row.occasion == OWNER:
        return occasions.owner_sessions(connection, UUID(row.subject))
    if row.occasion == TASK:
        return occasions.task_sessions(connection, UUID(row.subject))
    if row.occasion == SESSION:
        return [UUID(row.subject)]
    if row.occasion == ACCESS:
        return occasions.serving(connection, [row.subject], now, config, verified, fact=row.requested_at, seen=seen)
    return occasions.credential_sessions(
        connection,
        cast(UUID, row.user_id),
        cast(str, row.kind),
        now,
        config=config,
        record=row.record_id,
        removed=row.removed,
        # only the blocks kept by the store end, also when this decision is made again later
        stored=row.requested_at,
    )


def open_rows(connection: Connection, upto: datetime | None, now: datetime, lane: str | None = None) -> list[Pending]:
    """The open rows whose next try is due at `now`, in the order they were opened, at most `BATCH`, whose request is
    not later than `upto` (None: every such row), of `lane` (None: of both)."""
    children = None if lane is None else lane == CHILDREN
    found = connection.execute(_OPEN, (upto, now, children, children, BATCH)).fetchall()
    return [Pending(*row) for row in found]


def retry_at(now: datetime, attempts: int) -> datetime:
    """The next try of a row whose decision failed for the `attempts`-th time (1 for the first failure)."""
    return now + timedelta(seconds=min(RETRY_SECONDS * 2 ** (attempts - 1), RETRY_MAX_SECONDS))


@contextmanager
def _transaction(connection: Connection, wait_ms: int | None) -> Iterator[None]:
    """One short transaction of a decision; with `wait_ms` each of its waits for a lock ends after so many
    milliseconds (`agent_hub.jobs.turns.bound`)."""
    with connection.transaction():
        if wait_ms is not None:
            turns.bound(connection, wait_ms)
        yield


def _brief(wait_ms: int | None) -> int | None:
    """The bound of a transaction that decides nothing, so it never takes the audit lock first (`turns.bound`)."""
    return None if wait_ms is None else min(wait_ms, turns.HOLDING_MS)


def _refused(wait_ms: int | None) -> tuple[type[Exception], ...]:
    """What a decision passes on instead of counting it as a failure: with `wait_ms` a lock held longer than that."""
    return () if wait_ms is None else turns.REFUSED


def _find(
    context: Any,
    connection: Connection,
    row: Pending,
    now: datetime,
    verified: access.Pass,
    *,
    seen: occasions.Seen,
    wait_ms: int | None,
    logins: dict[int, list[UUID]],
    pause: Callable[[], None],
) -> list[UUID] | None:
    """The sessions of `row` in a transaction of their own (`asked`); None when they could not be found (logged). Only
    a stored own login locks here (`occasions.credential_sessions`: the tasks, and with them the audit lock), so only
    it gets the longer waits; it is kept in `logins` (`_FOUND`), and `pause` may stop the pass after it."""
    locks = row.occasion == CREDENTIAL and row.record_id is None and not row.removed
    if row.pos in logins:
        return logins[row.pos]
    try:
        with _transaction(connection, wait_ms if locks else _brief(wait_ms)):
            found = asked(connection, row, now, context.config, verified, seen=seen)
    except _refused(wait_ms):
        raise
    except Exception as error:
        LOG.warning(
            "access.pending_failed occasion=%s trigger=%s error=%s", row.occasion, row.trigger, type(error).__name__
        )
        return None
    if locks:
        logins[row.pos] = found
        pause()
    return found


def _stored_logins(
    context: Any,
    connection: Connection,
    child: Pending,
    now: datetime,
    verified: access.Pass,
    *,
    seen: occasions.Seen,
    wait_ms: int | None,
    logins: dict[int, list[UUID]],
    pause: Callable[[], None],
) -> bool:
    """End the blocks that the logins the owner of `child` stored until now end (module docstring, "Two lanes"), none
    of them at a time before its store. Their rows stay open; the end of a block is written once, whoever comes
    first. False when one of them could not be looked at (logged)."""
    with connection.transaction():
        found = [Pending(*row) for row in connection.execute(_STORED, (child.user_id,)).fetchall()]
    done = True
    for stored in found:
        at = max(now, stored.requested_at)
        looked = _find(
            context, connection, stored, at, verified, seen=seen, wait_ms=wait_ms, logins=logins, pause=pause
        )
        if looked is None:
            done = False
    return done


def _decide_session(
    context: Any,
    connection: Connection,
    row: Pending,
    session: UUID,
    *,
    now: datetime,
    verified: access.Pass,
    wait_ms: int | None,
) -> tuple[Effects, list[Notification]]:
    """Decide one session of `row` when its order would change; what goes out after the commit, nothing for a session
    whose order stays."""
    effects, notices = Effects(), list[Notification]()
    if row.trigger == access.CHILD:
        from agent_hub.sessions import child_retry  # noqa: PLC0415 - the sessions area imports the models

        with _transaction(connection, wait_ms):
            child_retry.begin(connection, session, now, effects)
            # closed with the decision, before its hint `session.start` goes out: the state of the child's device
            # leaves the child out while the row is open (`agent_hub.device.state.LIVE_SQL`)
            connection.execute(_DECIDED, (context.clock(), row.pos))
        return effects, notices
    if row.occasion != ACCESS:  # the sessions of a reading were looked at when they were found
        with _transaction(connection, _brief(wait_ms)):
            changes = access.changes(connection, session, now, verified)
        if not changes:
            return effects, notices
    with _transaction(connection, wait_ms):
        access.decide_again(
            connection,
            [session],
            now,
            trigger=row.trigger,
            effects=effects,
            notices=notices,
            verified=verified,
            # no request waits for this decision: the hold by urgency begins and ends here (ADR-1148)
            after_answer=True,
        )
    return effects, notices


def decide(
    context: Any,
    connection: Connection,
    row: Pending,
    verified: access.Pass,
    seen: occasions.Seen | None = None,
    *,
    wait_ms: int | None = None,
    pause: Callable[[], None] = lambda: None,
) -> list[UUID]:
    """Decide the sessions of one open row and close its version, or keep it open for its next try when a part
    failed (module docstring); the sessions looked at or decided. `seen`: what the read of rows `row` belongs to knows
    already. With `wait_ms` (a job) a lock held longer is no failure: it is raised (`turns.REFUSED`), the row stays
    open as it is, and the sessions decided so far are not decided again when the row's turn comes (`_PART`). `pause`
    is asked after a stored login's locks and after a session before the next one, and may stop the row there in the
    same way (`turns.Round.pause`)."""
    lane = CHILDREN if row.trigger == access.CHILD else DECISIONS
    part = set[UUID]() if wait_ms is None else _PART[lane].setdefault(row.pos, set())
    now = max(row.requested_at, context.clock() - timedelta(seconds=GRACE_SECONDS))
    seen = occasions.Seen() if seen is None else seen
    done: list[UUID] = []
    logins = dict[int, list[UUID]]() if wait_ms is None else _FOUND[lane].setdefault(row.pos, {})
    if (
        row.trigger == access.CHILD
        and not _stored_logins(
            context, connection, row, now, verified, seen=seen, wait_ms=wait_ms, logins=logins, pause=pause
        )
        and row.attempts == 0
    ):
        with _transaction(connection, _brief(wait_ms)):
            connection.execute(_FAILED, (retry_at(context.clock(), 1), row.pos))
        return done
    asked_now = _find(context, connection, row, now, verified, seen=seen, wait_ms=wait_ms, logins=logins, pause=pause)
    found, failed = asked_now or [], asked_now is None
    if row.occasion == CREDENTIAL:
        seen.looked.clear()  # the row itself may have ended blocks: what was seen before it no longer holds
    verified.holds.expect(found)
    for session in found:
        if session in part or (row.trigger != access.CHILD and seen.covers(session, row.requested_at)):
            continue
        if done:
            pause()
        try:
            effects, notices = _decide_session(
                context, connection, row, session, now=now, verified=verified, wait_ms=wait_ms
            )
        except _refused(wait_ms):
            raise
        except Exception as error:
            LOG.warning(
                "access.pending_failed session=%s trigger=%s error=%s", session, row.trigger, type(error).__name__
            )
            failed = True
            continue
        seen.looked[session] = now
        done.append(session)
        part.add(session)
        effects.flush()
        publish_rows(notices, context.pool)
    with _transaction(connection, _brief(wait_ms)):
        if failed:
            connection.execute(_FAILED, (retry_at(context.clock(), row.attempts + 1), row.pos))
        else:
            connection.execute(_DECIDED, (context.clock(), row.pos))
    return done


def drain(context: Any, lane: str = DECISIONS) -> int:
    """Decide every open row of `lane` whose next try is due until a read takes fewer than `BATCH`; the rows read (a
    failed row waits for its next try, so it is read once per drain). Another drain of the lane in this process is
    waited for: a row opened after its last read still needs this one."""
    with _DRAINS[lane]:
        return _drained(context, lane)


def _drained(context: Any, lane: str) -> int:
    """`drain` under the lane's lock. Each read of rows gets its own pass (`access.platform_once`) and its own memory
    (`occasions.Seen`), so a long drain never decides by a state read long before."""
    bound.bind(context.config)
    total = 0
    with context.pool.connection() as connection:
        while True:
            verified, seen = access.platform_once(context.config.platform_root_key), occasions.Seen()
            with connection.transaction():
                rows = open_rows(connection, None, context.clock(), lane)
            for row in rows:
                decide(context, connection, row, verified, seen)
            total += len(rows)
            if len(rows) < BATCH:
                return total


def left_over(context: Any) -> int:
    """The job `models.access_pending`: the rows of the decisions made again older than `GRACE_SECONDS` (module
    docstring); the rows read."""
    return _job(context, DECISIONS)


def children_left_over(context: Any) -> int:
    """The job `models.access_children`: the subagents' rows older than `GRACE_SECONDS` (module docstring); the rows
    read."""
    return _job(context, CHILDREN)


def _job(context: Any, lane: str) -> int:
    """One pass of the job of `lane`; nothing while another drain of the lane runs in this process."""
    if not _DRAINS[lane].acquire(blocking=False):
        return 0
    try:
        return _old_rows(context, lane)
    finally:
        _DRAINS[lane].release()


def _old_rows(context: Any, lane: str) -> int:
    """`_job` under the lane's lock, each read of rows as in `_drained`. A pass that left a row over because of a lock
    ends after the rows it read: that row is still open and would be read again at once."""
    bound.bind(context.config)
    left, part, total = LEFT[lane], _PART[lane], 0
    with context.pool.connection() as connection, left.round() as pass_:
        while True:
            now = context.clock()
            verified, seen = access.platform_once(context.config.platform_root_key), occasions.Seen()
            with connection.transaction():
                rows = open_rows(connection, now - timedelta(seconds=GRACE_SECONDS), now, lane)
            by_pos = {row.pos: row for row in rows}
            for pos in pass_.turns(by_pos):
                with pass_.step(pos) as wait_ms:
                    decide(context, connection, by_pos[pos], verified, seen, wait_ms=wait_ms, pause=pass_.pause)
            total += len(rows)
            if pass_.cut or len(rows) < BATCH:
                break
    kept = left.left()
    for pos in [pos for pos in part if pos not in kept]:
        del part[pos]
        _FOUND[lane].pop(pos, None)
    return total


def children_after_answer(context: Any) -> None:
    """The work of the lane `CHILDREN` for `access.pending_child`: the first decision of every waiting subagent."""
    drain(context, CHILDREN)


def after_answer(context: Any) -> None:
    """The work of the lane `DECISIONS` for `access.pending`: every open decision made again."""
    drain(context)


def on_pending(_name: str, _ids: Mapping[str, Any]) -> None:
    """`access.pending` (`agent_hub.models.signals`): drain the open rows on the lane of the decisions made again, right
    after the answer."""
    worker.queue(after_answer, DECISIONS)


def on_pending_child(_name: str, _ids: Mapping[str, Any]) -> None:
    """`access.pending_child` (`agent_hub.models.signals`): decide the waiting subagents on their own lane, right after
    the answer."""
    worker.queue(children_after_answer, CHILDREN)
