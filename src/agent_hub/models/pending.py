"""The model access decisions a request or a device push leaves for just after its answer (ADR-818 section 6;
ADR-1191 section 4, "accept and return"; migration `20261218193348_access_pending`).

A change that can change which access the live sessions of an owner or a task may use decides those sessions again
(`agent_hub.models.occasions`). Each session's decision walks its accesses, so a request that decided every live
session of an owner in its own transaction grew with their number and crossed 100 ms. Such a request now writes its
change and one row of `hub.access_pending` in the same transaction (`owner`, `task`, `credential`; a device push
`session` and `access`), keeping the request's time and trigger, and records the signal `access.pending` on its
`Effects`. After its commit the subscriber queues a drain on a thread of the notification worker made for these
decisions (`agent_hub.notifications.signals.LANES`), which decides the open rows right after the answer:

1. one short transaction finds the sessions of a row (`asked`): the owner's or the task's live sessions, the session
   a device reported on, the live sessions without an access that a read access may serve (`occasions.unserved`), or
   the sessions of a stored or removed record - a stored one, but none that was removed or logged out, also ends the
   blocks a renewed own subscription ends (`occasions.end_blocks`: only where one is there to end, the task rows of the
   sessions that made them locked before the first audit row);
2. each session is looked at without a lock (`access.changes`, as in the periodic review; the sessions of one row
   read the rows of their own in sets, `occasions.Looks`, `access.Piece`), and only when its order
   would change one short transaction decides it again (`access.decide_again` of that session alone, with the row's
   trigger, `after_answer`: the hold by urgency begins and ends here, as in the periodic review), and its frames,
   hints and notification rows go out after its commit - the decisions, audit rows, notifications and the lock
   order (the audit chain, then the task row) are those the request made before;
3. one statement closes the row's version (`pos`): a request that made the row open again meanwhile keeps it open.

The rows are begun in the order they were opened (`pos`), so the facts of one push are decided in their order. Only a
row that did not end in its turn leaves that order: one left over because of a lock or its time is decided after later
ones, and a failed row after those of its wait. Each decision reads the facts as they stand then, so the last one holds.

**The queue keeps up** (#4724). A report on an access opens the rows of all its sessions again, so rows are opened again
faster than a drain gets through them:

- a drain reads its list once, all pages of it in one snapshot (`_list`), and decides each row of it at the version the
  row has when its turn comes, claimed so that no other drain decides it as well (`agent_hub.models.pending_claim`).
  Every row that was open at the start gets its turn, and the drain ends;
- a row takes its turn for `PIECE_SECONDS` at most. A subscription stored again names every live session of its owner,
  and on 2026-12-31 such a row held up every other one for 11 to 18 minutes. What is left of its sessions is kept
  (`Part`) for the next drain, which the worker runs right after and which takes the rows not begun yet first. So a row
  waits for one piece of each longer one, not for the whole of it. The sessions of a row are found once, with what is
  written then;
- what a drain reads of the hub's state it reads once for all rows it knows to be open (`Reading`): each of them was
  committed with its fact before that. So a session judged for one row is not judged again for another one whose fact
  that judgement saw already (`occasions.Seen`), and the platform's state and the subscriptions released for the waiting
  organizations are read once. A row opened after that begins a new reading, so a long drain never decides by a state
  from before the fact;
- every wait for a lock is bounded, so no row stops the ones after it. A row that found a lock held is tried again after
  the others, each round with a longer wait (`ROUNDS_MS`), then by the next drain or the job; that is no failed attempt.
  The longest wait is one the line of a busy lock is through in: PostgreSQL grants a lock in the order of the waits, so
  a drain that only ever waited briefly would decide nothing while the lock changes hands all the time. A lock that
  stays held costs a round `agent_hub.jobs.turns.REFUSALS` such waits, not one per row (`Round.wait`). Only the lock of
  the audit chain is waited for longer than `turns.HOLDING_MS`, and only as the first lock of a transaction that decides
  or ends a block (`turns.bound`, `_locks`), so a long wait holds no row a request could wait for;
- a pass of the job ends once its long waits took `turns.PASS_WAIT_MS` together, also in the middle of a row: after the
  locks of a stored own login and between two sessions (`turns.Round.pause`). Its next pass goes on with the rest;
- each drain writes one line `access.pending_drained`: the rows of its list, the sessions decided, unchanged and
  combined, the rows left behind a held lock, those that go on in the next drain and the failed ones, the longest
  decision of one session with its waits for locks, the age of the oldest row and how long the drain took. The hub's
  textfile names how long rows have been due while none was closed (`agent_hub.models.pending_figures`), and an alert
  fires on it.

No start of a session waits here (#4724): the registration of a `subagent.request` decides the access of the child it
places in its own transaction (`agent_hub.operations.children.create_child`). One open row does change what a child
finds: a stored own login ends the blocks of the former one. Every reader of the limits leaves those blocks out from the
commit of the login on (`limits._RENEWING`), whoever decides the child and on whichever path. Only the worker writes
their end, with the task rows and audit rows that go with it; the row stays open until then. A row with the trigger
`child`, which the hub before #4724 left for a child on another device than its parent's, is carried out by
`agent_hub.sessions.first_start` alone, beside every other row.

A failure to find the sessions or to decide one of them is logged and stops no other session; the row then stays open
with one more failed attempt (`attempts`) and the time of its next try (`retry_at`, `RETRY_SECONDS` doubled per
attempt, at most `RETRY_MAX_SECONDS`), and it is decided again - every session of it - once that time has come. The
time of a decision is the request's while the row is younger than `GRACE_SECONDS`, else the hub's clock less that
grace: a row left over by a restart or retried is not decided at a time long past. The job `models.access_pending`
(`agent_hub.models.jobs`) drains the rows older than `GRACE_SECONDS` every `JOB_SECONDS`, so a row whose signal was
lost (a hub process that stopped after the commit) or whose retry is due is decided within that period. It waits for a
lock only for a moment: a row it left over because of one stays open without a failed attempt and comes first in a pass
of the job that follows soon (`agent_hub.jobs.turns`, ADR-4716 section 7).

`user_id` names the person whose live sessions a row concerns (migration `20261218193348_access_pending`): the owner
of the settings or the record, also for a device's write of it, the person who changed the task, the owner of the
session a device reported on, the owner of an access key that names one. `open_count` serves that person's open and
failed rows to `GET /v1/me` (`access_decisions`): while the count is not zero, the hub has not decided yet what a
change means for that person's live sessions. Its `children` are the subagents among them whose first decision is open,
with the time of the oldest request; a user with a platform role also reads those of the whole hub (`all_children`).
The parent's device names the wait as the reason `UNDECIDED` of the child (`agent_hub.operations.remote.listing`). Both
can name only a row the hub before #4724 left.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub import signals
from agent_hub.audit.chain import BRIEF_WAIT_MS, AuditHeld
from agent_hub.crypto.encoding import format_time
from agent_hub.jobs import turns
from agent_hub.models import access, limits, listnames, occasions
from agent_hub.models.pending_claim import claimed
from agent_hub.models.pending_figures import PROGRESS
from agent_hub.notifications import signals as worker
from agent_hub.notifications.rules import Notification, publish_rows
from agent_hub.notifications.signals import DECISIONS
from agent_hub.scheduler import settings as bound
from agent_hub.sessions.effects import Effects

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.scheduler")

OWNER, TASK, SESSION, ACCESS, CREDENTIAL = "owner", "task", "session", "access", "credential"
"""The occasions of a row (migration `20261218193348_access_pending`)."""
SIGNAL = "access.pending"
"""The signal a writer of rows records on its `Effects`: the worker drains the open rows after the commit."""
GRACE_SECONDS = 10.0
"""How long a row is the worker's alone: the job drains only older rows, and a row older than this is decided at the
hub's time less this grace instead of the request's."""
JOB_SECONDS = 30.0
"""The period of the job `models.access_pending`."""
UNDECIDED = "access_pending"
"""Why a subagent placed on a device does not start yet: the hub has not decided its model access."""
BATCH = 100
"""The open rows one statement of a drain's list takes; it reads on until a statement takes fewer."""
ROUNDS_MS = (BRIEF_WAIT_MS, 320, 2000)
"""How often one drain of the worker tries a row while other transactions hold the locks it needs, and how long each
try waits for a lock. No request waits for the worker, and on 2026-12-31 a wait for the lock of the audit chain took
about a second in production. The last one is for that lock alone (`turns.HOLDING_MS`)."""
FREE_ONLY_MS = 1
"""The wait of the rest of a round once a holder stopped several decisions in a row: a free lock is taken."""
RETRY_SECONDS = 30.0
"""The wait before the first retry of a row whose decision failed; it doubles with each failed attempt."""
RETRY_MAX_SECONDS = 3600.0
"""The longest wait between two tries of a row whose decision keeps failing."""
LEFT: turns.Turns[tuple[str, str, str]] = turns.Turns("models.access_pending")
"""The rows (`Pending.key`) another transaction's lock left over in a pass of the job. The place and the longer wait of
a row stay with it when a report opens it again with a new version."""
PIECE_SECONDS = 1.0
"""How long one row is worked on before the others get their turn; the decision under way then still ends."""
DONE, HELD, MORE = "done", "held", "more"
"""How a turn of a row ended: it is closed, kept for a retry or another drain's; a held lock left a part of it; or its
time was up."""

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
    " AND (retry_at IS NULL OR retry_at <= %s) AND trigger <> 'child' AND pos > %s ORDER BY pos LIMIT %s"
)
"""The open rows whose next try is due, in the order they were opened, up to a time or all of them (null), by
`access_pending_open`. A row that holds the start of a child (trigger `child`, module docstring) is none of them."""
_SNAPSHOT = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
"""One state of the queue for every page of a list (`_list`)."""
_VERSIONS = "SELECT pos FROM hub.access_pending WHERE decided_at IS NULL AND trigger <> 'child'"
"""The versions that are open now, by `access_pending_open` (`Reading`)."""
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

    @property
    def key(self) -> tuple[str, str, str]:
        """The primary key of the row, the same for each of its versions."""
        return self.occasion, self.subject, self.trigger


@dataclass
class Part:
    """What is done of one version of a row that is still open."""

    pos: int
    sessions: list[UUID] | None = None
    """Its sessions (`asked`), None before they are found."""
    judged: set[UUID] = field(default_factory=set)
    failed: bool = False
    """The decision of one of them failed: the whole row is tried again later."""


_PART: dict[tuple[str, str, str], Part] = {}
"""The begun rows (`Pending.key`). Only the drain that holds the claim of a row reads or writes its part, and a restart
begins the row anew. A part goes with its row: when this process closes it, when a turn finds it closed by another
one, or when the next list of a drain holds the row no more (`_forget`)."""


def announce(effects: Effects) -> None:
    """Record the signal of the worker once per `Effects`: with every row, and without a row when a provider's block of
    an access began or ended while no live session is on it, because the number of waiting subscriptions depends on the
    block as well (`agent_hub.health.signals`, ADR-4753). A drain without an open row reads once and decides nothing."""
    if (SIGNAL, {}) not in effects.signals:
        effects.signal(SIGNAL)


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
    announce(effects)


def owner(connection: Connection, effects: Effects, user: UUID, at: datetime) -> None:
    """The owner's access settings changed (`PUT /v1/me/settings`): the owner's live sessions, trigger `setting`."""
    _write(connection, effects, OWNER, [str(user)], access.SETTING, at, user)


def task(connection: Connection, effects: Effects, task_id: UUID, trigger: str, at: datetime, *, user: UUID) -> None:
    """The task's consent (`access.CONSENT`) or model (`access.MODEL`) changed, by `user`: the task's live sessions."""
    _write(connection, effects, TASK, [str(task_id)], trigger, at, user)


def sessions(connection: Connection, effects: Effects, found: Sequence[UUID], trigger: str, at: datetime) -> None:
    """A device reported a fact about the access of `found` (an observation, a reading, a refusal): one row per session,
    for the session's owner."""
    if not found:
        return
    connection.execute(_UPSERT_SESSIONS, (trigger, at, sorted({str(session) for session in found})))
    announce(effects)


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
    `observation`): the live sessions without an access that they may serve (`occasions.unserved`), one row per key,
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
    further subscription, None the owner's own record of `kind`. Nothing for a kind that is no model access.

    The stored model lists follow the same write (ADR-5092): the owner's own lists by the kept row itself
    (`agent_hub.models.lists.NAMED`), and for a further subscription every list, because it may be released to any
    organization - recorded on `effects` and sent after the commit (`listnames.SIGNAL`), no statement."""
    if kind not in occasions.KINDS:
        return
    subject = f"{user}/{kind}/{'' if record is None else record}/{'removed' if removed else 'stored'}"
    trigger = access.STORED if record is None else access.RELEASE
    _write(connection, effects, CREDENTIAL, [subject], trigger, at, user, kind, record, removed)
    if record is not None and (listnames.SIGNAL, {}) not in effects.signals:
        effects.signal(listnames.SIGNAL)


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


@dataclass
class Reading:
    """What a drain read of the hub's state, for the rows it knew to be open before it read any of it."""

    versions: frozenset[int]
    """The versions (`pos`) of those rows."""
    verified: access.Pass
    """The platform's state, each organization's figure and the open holds, each read at its first use."""
    seen: occasions.Seen = field(default_factory=occasions.Seen)
    """The sessions judged and the releases read since."""


def reading(context: Any, versions: Iterable[int]) -> Reading:
    """A new reading for the open `versions`."""
    return Reading(frozenset(versions), access.platform_once(context.config.platform_root_key))


def asked(connection: Connection, row: Pending, now: datetime, config: Any, read: Reading) -> list[UUID]:
    """The sessions of `row` (module docstring, step 1), in the caller's transaction."""
    if row.occasion == OWNER:
        return occasions.owner_sessions(connection, UUID(row.subject))
    if row.occasion == TASK:
        return occasions.task_sessions(connection, UUID(row.subject))
    if row.occasion == SESSION:
        return [UUID(row.subject)]
    if row.occasion == ACCESS:
        return occasions.unserved(connection, [row.subject], config, read.verified, read.seen)
    found = occasions.credential_sessions(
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
    read.seen.looked.clear()  # the row itself may have ended blocks: a judgement from before it no longer holds
    return found


def open_rows(connection: Connection, upto: datetime | None, now: datetime, *, after: int = 0) -> list[Pending]:
    """The open rows whose next try is due at `now`, in the order they were opened, at most `BATCH` after the position
    `after`, whose request is not later than `upto` (None: every such row)."""
    return [Pending(*found) for found in connection.execute(_OPEN, (upto, now, after, BATCH)).fetchall()]


def retry_at(now: datetime, attempts: int) -> datetime:
    """The next try of a row whose decision failed for the `attempts`-th time (1 for the first failure)."""
    return now + timedelta(seconds=min(RETRY_SECONDS * 2 ** (attempts - 1), RETRY_MAX_SECONDS))


@dataclass
class Round:
    """What one drain keeps while it works through its list, also for its log line."""

    read: Reading
    decided: int = 0
    unchanged: int = 0
    combined: int = 0
    failed: int = 0
    longest: float = 0.0
    """The longest decision of one session with its waits for locks, in seconds."""
    refused: int = 0
    """The waits for a lock that ended without it since the last decision that got its locks."""

    def wait(self, longest: int) -> int:
        """The bound of the next wait for a lock in milliseconds: `longest`, and `FREE_ONLY_MS` once a holder stopped
        `turns.REFUSALS` decisions in a row."""
        return longest if self.refused < turns.REFUSALS else FREE_ONLY_MS


def _session(
    context: Any,
    connection: Connection,
    session: UUID,
    *,
    trigger: str,
    looks: occasions.Looks,
    work: Round,
    wait_ms: int,
) -> None:
    """Decide one session: a look without a lock first, and under the locks only when its order would change
    (`access.changes`, as `occasions.review`; `looks`: the looks at the sessions of the row, at its time). No lock is
    waited for longer than `wait_ms` (`turns.REFUSED`); the lock
    of the audit chain is taken where the decision takes it, right before the task row, so nothing is read while it is
    held that could be read before. Only a wait above `turns.HOLDING_MS` takes it as the first lock (`turns.bound`)."""
    verified, now = looks.verified, looks.now
    with connection.transaction():
        changes = looks.change(connection, session)
    if not changes:
        work.unchanged += 1
        return
    looks.decided()
    effects, notices = Effects(), list[Notification]()
    begun = time.perf_counter()
    try:
        with connection.transaction():
            turns.bound(connection, work.wait(wait_ms))
            access.decide_again(
                connection,
                [session],
                now,
                trigger=trigger,
                effects=effects,
                notices=notices,
                verified=verified,
                # no request waits for this decision: the hold by urgency begins and ends here (ADR-1148)
                after_answer=True,
            )
    except turns.REFUSED:
        work.refused += 1
        raise
    finally:
        work.longest = max(work.longest, time.perf_counter() - begun)
    work.refused = 0
    work.decided += 1
    effects.flush()
    publish_rows(notices, context.pool)


def _close(context: Any, connection: Connection, row: Pending, *, failed: bool) -> bool:
    """Close the version of `row`, or keep it open for its next try. This note needs no lock of the audit chain, so its
    wait is always the brief one. False when another transaction held the row, as a push does that is opening it again:
    the version stays as it is, without a failed attempt, and nobody waits for the push."""
    closed = 0
    try:
        with connection.transaction():
            turns.bound(connection, BRIEF_WAIT_MS)
            if failed:
                connection.execute(_FAILED, (retry_at(context.clock(), row.attempts + 1), row.pos))
            else:
                closed = connection.execute(_DECIDED, (context.clock(), row.pos)).rowcount
    except psycopg.errors.LockNotAvailable:
        return False
    if closed:
        PROGRESS.closed()
    return True


def _locks(row: Pending) -> bool:
    """Whether finding the sessions of `row` may take locks: only a stored own login ends blocks, under the lock of the
    audit chain and the task rows (`occasions.credential_sessions`)."""
    return row.occasion == CREDENTIAL and row.record_id is None and not row.removed


def _found(
    context: Any,
    connection: Connection,
    row: Pending,
    now: datetime,
    *,
    work: Round,
    wait_ms: int,
    part: Part,
    pause: Callable[[], None],
) -> bool:
    """Find the sessions of a row (`asked`) for its `part`; False when another transaction held a lock. Only a row that
    may lock here (`_locks`) gets the longer waits, which take the lock of the audit chain first; its sessions are kept
    before `pause` may end the pass, so the next one does not lock for them again."""
    wait = work.wait(wait_ms)
    try:
        with connection.transaction():
            turns.bound(connection, wait if _locks(row) else min(wait, turns.HOLDING_MS))
            found = asked(connection, row, now, context.config, work.read)
    except turns.REFUSED:
        work.refused += 1
        return False
    except Exception as error:
        LOG.warning(
            "access.pending_failed occasion=%s trigger=%s error=%s", row.occasion, row.trigger, type(error).__name__
        )
        part.failed = True
        return True
    part.sessions = found
    # the open holds of all of them in one statement, only when the rule asks (ADR-1148 section 4)
    work.read.verified.holds.expect(found)
    if _locks(row):
        pause()
    return True


def _no_pause() -> None:
    """The worker's drain ends no pass in the middle of a row; `PIECE_SECONDS` bounds its turn."""


def _judged(
    context: Any,
    connection: Connection,
    row: Pending,
    work: Round,
    *,
    wait_ms: int,
    part: Part,
    brief: bool = False,
    seconds: float = math.inf,
    pause: Callable[[], None] = _no_pause,
) -> str:
    """One turn of a row: how it ended (`DONE`, `HELD`, `MORE`), what is judged is in `part`. With `brief` (the job) the
    first held lock ends the turn. After `seconds` no further session is begun; the first one always is, so each turn
    gets on. `pause` is asked after the locks of a stored own login and before each further session, and may stop the
    row there (the job's `turns.Round.pause`)."""
    now = max(row.requested_at, context.clock() - timedelta(seconds=GRACE_SECONDS))
    ends, begun, seen = time.perf_counter() + seconds, False, work.read.seen
    held = part.sessions is None and not _found(
        context, connection, row, now, work=work, wait_ms=wait_ms, part=part, pause=pause
    )
    # the sessions still to look at read their own rows in sets, as in the periodic review (`occasions.Looks`)
    left = [
        session
        for session in part.sessions or ()
        if session not in part.judged and not seen.covers(session, row.requested_at)
    ]
    looks = occasions.Looks(work.read.verified, now, left, shared=False)
    for session in part.sessions or ():
        if session in part.judged:
            continue
        if seen.covers(session, row.requested_at):
            work.combined += 1
            part.judged.add(session)
            continue
        if begun:
            pause()
            if time.perf_counter() >= ends:
                return MORE
        begun = True
        try:
            _session(context, connection, session, trigger=row.trigger, looks=looks, work=work, wait_ms=wait_ms)
        except turns.REFUSED:
            held = True
            if brief:
                break
            continue
        except Exception as error:
            LOG.warning(
                "access.pending_failed session=%s trigger=%s error=%s", session, row.trigger, type(error).__name__
            )
            part.failed = True
            continue
        seen.looked[session] = now
        part.judged.add(session)
    if held and not part.failed:
        return HELD
    if not _close(context, connection, row, failed=part.failed):
        part.failed = False  # the failure is not noted, so its next turn tries what failed again
        return HELD
    work.failed += part.failed
    return DONE


def decide(context: Any, connection: Connection, row: Pending) -> list[UUID]:
    """Decide the sessions of one open row at once and close its version, or keep it open for its next try when a part
    failed (module docstring); the sessions judged, also those whose order stays, in the order they were judged. A row
    for which another transaction held a lock stays open as it is."""
    part, work = Part(row.pos), Round(reading(context, [row.pos]))
    _judged(context, connection, row, work, wait_ms=BRIEF_WAIT_MS, part=part)
    return [session for session in part.sessions or () if session in part.judged]


def _turn(
    context: Any,
    connection: Connection,
    listed: Pending,
    work: Round,
    wait_ms: int,
    *,
    brief: bool = False,
    pause: Callable[[], None] = _no_pause,
) -> str:
    """One turn of a row of the list at its version of now (`agent_hub.models.pending_claim`), going on where the last
    turn of that version ended (`_PART`); how it ended (`_judged`). A version the drain does not know yet begins a new
    `Reading` for every row that is open now."""
    with claimed(connection, listed.key, context.clock()) as claim:
        if claim.closed:
            _PART.pop(listed.key, None)
        if claim.row is None:
            return DONE
        row = Pending(*claim.row)
        if row.pos not in work.read.versions:
            with connection.transaction():
                versions = [int(pos) for (pos,) in connection.execute(_VERSIONS).fetchall()]
            work.read = reading(context, [row.pos, *versions])
        part = _PART.get(row.key)
        if part is None or part.pos != row.pos:
            part = _PART[row.key] = Part(row.pos)
        ended = _judged(
            context,
            connection,
            row,
            work,
            wait_ms=wait_ms,
            part=part,
            brief=brief,
            seconds=PIECE_SECONDS,
            pause=pause,
        )
        if ended == DONE:
            _PART.pop(row.key, None)  # the list of another drain may have dropped it since the row was closed
        return ended


def _list(connection: Connection, upto: datetime | None, now: datetime) -> list[Pending]:
    """The whole list of a drain (`open_rows`), `BATCH` rows per statement, all of them in one snapshot: the rows that
    were open at the first statement. A row opened again between two statements would otherwise move behind the last
    page read, so while rows are opened as fast as they are read the list would never end and nothing be claimed."""
    found: list[Pending] = []
    with connection.transaction():
        connection.execute(_SNAPSHOT)
        while True:
            rows = open_rows(connection, upto, now, after=found[-1].pos if found else 0)
            found.extend(rows)
            if len(rows) < BATCH:
                return found


def _forget(kept: Mapping[tuple[str, str, str], Part], listed: Sequence[Pending]) -> None:
    """Drop the parts `kept` before a drain read its list of every row that is due, `listed`, where the row is not in
    it: another hub process closed the row or noted its failure, so no turn of this process may ever come to it again,
    and a later try decides every session of it. A part begun since the list was read stays."""
    due = {row.key for row in listed}
    for key, part in kept.items():
        if key not in due and _PART.get(key) is part:
            _PART.pop(key, None)


def _drained(  # noqa: PLR0917 - the figures of one line
    listed: Sequence[Pending], held: int, more: int, work: Round, now: datetime, begun: float
) -> int:
    """End a drain: write its log line when it had rows (module docstring); the rows of its list."""
    if listed:
        LOG.info(
            "access.pending_drained rows=%d decided=%d unchanged=%d combined=%d held=%d failed=%d more=%d"
            " longest_ms=%.1f oldest_seconds=%.1f seconds=%.1f",
            len(listed),
            work.decided,
            work.unchanged,
            work.combined,
            held,
            work.failed,
            more,
            work.longest * 1000,
            (now - min(row.requested_at for row in listed)).total_seconds(),
            time.perf_counter() - begun,
        )
    return len(listed)


def drain(context: Any) -> int:
    """Decide every row that is open now and whose next try is due; the rows of the list. The list is read once, so a
    drain ends however fast rows are opened again, and each row of it gets its turn: what is opened meanwhile has a
    signal of its own. A row a held lock left open is tried again after the others (`ROUNDS_MS`), then by the next
    drain or the job. A row whose time was up goes on in the next drain, behind the rows not begun yet."""
    bound.bind(context.config)
    begun, now, kept = time.perf_counter(), context.clock(), dict(_PART)
    with context.pool.connection() as connection:
        listed = _list(connection, None, now)
        _forget(kept, listed)
        work = Round(reading(context, (row.pos for row in listed)))
        left, more = sorted(listed, key=lambda row: row.key in _PART), 0
        for wait_ms in ROUNDS_MS:
            work.refused = 0
            ended = [(row, _turn(context, connection, row, work, wait_ms)) for row in left]
            more += sum(how == MORE for _row, how in ended)
            left = [row for row, how in ended if how == HELD]
    if more:
        worker.queue(after_answer, DECISIONS)
    return _drained(listed, len(left), more, work, now, begun)


def left_over(context: Any) -> int:
    """The job `models.access_pending`: the rows older than `GRACE_SECONDS` (module docstring); the rows of its list,
    which is read once as that of `drain`. A pass ends after a few held locks or a second of long waits, also in the
    middle of a row, which the next pass goes on with (`agent_hub.jobs.turns`); a row whose time was up is the worker's
    from then on. It is handed over with the signal, as a new row is: what follows the decisions of a signal, such as
    the look at renewed logins (`agent_hub.sessions.model_wake.on_access`), then comes after the rest of the row too."""
    bound.bind(context.config)
    begun, now, more = time.perf_counter(), context.clock(), 0
    with context.pool.connection() as connection, LEFT.round() as pass_:
        listed = _list(connection, now - timedelta(seconds=GRACE_SECONDS), now)
        work, rows = Round(reading(context, (row.pos for row in listed))), {row.key: row for row in listed}
        for key in pass_.turns(rows):
            with pass_.step(key) as wait_ms:
                ended = _turn(context, connection, rows[key], work, wait_ms, brief=True, pause=pass_.pause)
                more += ended == MORE
                if ended == HELD:
                    raise AuditHeld
    if more:
        signals.emit(SIGNAL)
    return _drained(listed, len(LEFT.left()), more, work, now, begun)


def after_answer(context: Any) -> None:
    """The notification worker's work for `access.pending`: every open decision."""
    drain(context)


def on_pending(_name: str, _ids: Mapping[str, Any]) -> None:
    """`access.pending` (`agent_hub.models.signals`): drain the open rows on the worker's thread of these decisions,
    right after the answer."""
    worker.queue(after_answer, DECISIONS)
