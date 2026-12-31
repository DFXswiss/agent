"""The model access decisions a request or a device push leaves for just after its answer (ADR-818 section 6;
ADR-1191 section 4, "accept and return"; migration `20261218193348_access_pending`).

A change that can change which access the live sessions of an owner or a task may use decides those sessions again
(`agent_hub.models.occasions`). Each session's decision walks its accesses, so a request that decided every live
session of an owner in its own transaction grew with their number and crossed 100 ms. Such a request now writes its
change and one row of `hub.access_pending` in the same transaction (`owner`, `task`, `credential`; a device push
`session` and `access`), keeping the request's time and trigger, and records the signal `access.pending` on its
`Effects`. After its commit the subscriber queues `drain` on the notification worker
(`agent_hub.notifications.signals.queue`), which decides the open rows right after the answer:

1. one short transaction finds the sessions of a row (`asked`): the owner's or the task's live sessions, the session
   a device reported on, the live sessions without an access that a read access may serve (each looked at without a
   lock first, `access.changes`, as before), or the sessions of a stored or removed record - a stored
   one, but none that was removed or logged out, also ends the blocks a renewed own subscription ends
   (`occasions.credential_sessions`, the task rows locked before the first audit row, as before);
2. each session is looked at without a lock (`access.changes`, as in the periodic review), and only when its order
   would change one short transaction decides it again (`access.decide_again` of that session alone, with the row's
   trigger, `after_answer`: the hold by urgency begins and ends here, as in the periodic review), and its frames,
   hints and notification rows go out after its commit - the decisions, audit rows, notifications and the lock
   order (the audit chain, then the task row) are those the request made before;
3. one statement closes the row's version (`pos`): a request that made the row open again meanwhile keeps it open.

The rows are begun in the order they were opened (`pos`), so the facts of one push are decided in their order.

**The queue keeps up** (#4724). A report on an access opens the rows of all its sessions again, so rows are opened again
faster than a drain gets through them:

- a drain reads its list once and decides each row of it at the version the row has when its turn comes, claimed so that
  no other drain decides it as well (`agent_hub.models.pending_claim`). Every row that was open at the start gets its
  turn, and the drain ends;
- a row takes its turn for `PIECE_SECONDS` at most. A subscription stored again names every live session of its owner,
  and on 2026-12-31 such a row held up every other one for 11 to 18 minutes. What is left of its sessions is kept
  (`Part`) for the next drain, which the worker runs right after and which takes the rows not begun yet first. So a row
  waits for one piece of each longer one, not for the whole of it. The sessions of a row are found once, with what is
  written then;
- a session that several rows of the list name is judged once for all of them (`Round.covers`): the facts of each were
  committed before that judgement;
- every wait for a lock is bounded, so no row stops the ones after it. A row that found a lock held is tried again after
  the others, each round with a longer wait (`ROUNDS_MS`), then by the next drain or the job; that is no failed attempt.
  The longest wait is one the line of a busy lock is through in: PostgreSQL grants a lock in the order of the waits, so
  a drain that only ever waited briefly would decide nothing while the lock changes hands all the time. A lock that
  stays held costs a round `agent_hub.jobs.turns.REFUSALS` such waits, not one per row (`Round.wait`);
- each drain writes one line `access.pending_drained`: the rows of its list, the sessions decided, unchanged and
  combined, the rows left behind a held lock, those that go on in the next drain and the failed ones, the longest decision of one session with its waits
  for locks, the age of the oldest row and how long the drain took. The hub's textfile names how long rows have been
  due while none was closed (`agent_hub.models.pending_figures`), and an alert fires on it.

No start of a session waits here (#4724): the registration of a `subagent.request` decides the access of the child it
places in its own transaction (`agent_hub.operations.children.create_child`). A row with the trigger `child`, which the
hub before #4724 left for a child on another device than its parent's, is carried out by
`agent_hub.sessions.first_start` alone, ahead of and beside every other row.

A failure to find the sessions or to decide one of them is logged and stops no other session; the row then stays open
with one more failed attempt (`attempts`) and the time of its next try (`retry_at`, `RETRY_SECONDS` doubled per
attempt, at most `RETRY_MAX_SECONDS`), and it is decided again - every session of it - once that time has come. The
time of a decision is the request's while the row is younger than `GRACE_SECONDS`, else the hub's clock less that
grace: a row left over by a restart or retried is not decided at a time long past. The job `models.access_pending`
(`agent_hub.models.jobs`) drains the rows older than `GRACE_SECONDS` every `JOB_SECONDS`, so a row whose signal was
lost (a hub process that stopped after the commit) or whose retry is due is decided within that period. The job waits
for a lock only for a moment: a row it left over because of one stays open without a failed attempt and comes first in
a pass that follows soon (`agent_hub.jobs.turns`, ADR-4716 section 7).

`user_id` names the person whose live sessions a row concerns (migration `20261218193348_access_pending`): the owner
of the settings or the record, also for a device's write of it, the person who changed the task, the owner of the
session a device reported on, the owner of an access key that names one. `open_count` serves that person's open and
failed rows to `GET /v1/me` (`access_decisions`): while the count is not zero, the hub has not decided yet what a
change means for that person's live sessions.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import BRIEF_WAIT_MS, AuditHeld
from agent_hub.crypto.encoding import format_time
from agent_hub.jobs import turns
from agent_hub.models import access, limits, occasions
from agent_hub.models.pending_claim import claimed
from agent_hub.models.pending_figures import PROGRESS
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
GRACE_SECONDS = 10.0
"""How long a row is the worker's alone: the job drains only older rows, and a row older than this is decided at the
hub's time less this grace instead of the request's."""
JOB_SECONDS = 30.0
"""The period of the job `models.access_pending`."""
BATCH = 100
"""The open rows one statement of a drain's list takes; it reads on until a statement takes fewer."""
ROUNDS_MS = (BRIEF_WAIT_MS, 320, 2000)
"""How often one drain of the worker tries a row while other transactions hold the locks it needs, and how long each
try waits for a lock. No request waits for the worker, and on 2026-12-31 a wait for the lock of the audit chain took
about a second in production."""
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
_DECIDED = "UPDATE hub.access_pending SET decided_at = %s WHERE pos = %s AND decided_at IS NULL"
"""Close the version a drain decided (a later request gave the row a new `pos` and keeps it open)."""
_FAILED = "UPDATE hub.access_pending SET attempts = attempts + 1, retry_at = %s WHERE pos = %s AND decided_at IS NULL"
"""Keep the version whose decision failed open for its next try."""
_COUNT = (
    "SELECT count(*), min(requested_at), count(*) FILTER (WHERE attempts > 0) FROM hub.access_pending"
    " WHERE user_id = %s AND decided_at IS NULL"
)
"""A person's open rows, the time of the oldest and how many of them failed (`access_pending_user_open`)."""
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
begins the row anew."""


def _signal(effects: Effects) -> None:
    """Record the signal of the worker once per `Effects`."""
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
    _signal(effects)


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
    _signal(effects)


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


def _counted(row: Any) -> dict[str, Any]:
    found = cast(tuple[int, datetime | None, int], row)
    return {
        "pending": int(found[0]),
        "oldest_requested_at": None if found[1] is None else format_time(found[1]),
        "failed": int(found[2]),
    }


def open_count(connection: Connection, user: UUID, *, platform: bool = False) -> dict[str, Any]:
    """`access_decisions` of `GET /v1/me`: how many decisions that concern the person's live sessions are still open,
    the time of the oldest one's change (null while none is open) and how many of them failed and wait for their
    next try; for a person with a platform role (`platform`) also `platform`, the same of the rows that name no
    person."""
    found = _counted(connection.execute(_COUNT, (user,)).fetchone())
    if platform:
        found["platform"] = _counted(connection.execute(_PLATFORM_COUNT).fetchone())
    return found


def asked(connection: Connection, row: Pending, now: datetime, config: Any, verified: access.Pass) -> list[UUID]:
    """The sessions of `row` (module docstring, step 1), in the caller's transaction."""
    if row.occasion == OWNER:
        return occasions.owner_sessions(connection, UUID(row.subject))
    if row.occasion == TASK:
        return occasions.task_sessions(connection, UUID(row.subject))
    if row.occasion == SESSION:
        return [UUID(row.subject)]
    if row.occasion == ACCESS:
        return occasions.serving(connection, [row.subject], now, config, verified)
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

    at: dict[UUID, datetime] = field(default_factory=dict)
    """The sessions this drain decided or found unchanged, each with the time it was judged at."""
    decided: int = 0
    unchanged: int = 0
    combined: int = 0
    failed: int = 0
    longest: float = 0.0
    """The longest decision of one session with its waits for locks, in seconds."""
    refused: int = 0
    """The waits for a lock that ended without it since the last decision that got its locks."""

    def covers(self, session: UUID, row: Pending) -> bool:
        """The session was judged after the list was read, at a time not before the request of `row`: a second
        judgement for a row of that list would read the same facts."""
        judged = self.at.get(session)
        return judged is not None and judged >= row.requested_at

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
    now: datetime,
    verified: access.Pass,
    work: Round,
    wait_ms: int,
) -> None:
    """Decide one session: a look without a lock first, and under the locks only when its order would change
    (`access.changes`, as `occasions.review`). No lock is waited for longer than `wait_ms` (`turns.REFUSED`); the lock
    of the audit chain is taken where the decision takes it, right before the task row, so nothing is read while it is
    held that could be read before."""
    with connection.transaction():
        verified.holds.expect([session])
        changes = access.changes(connection, session, now, verified)
    if not changes:
        work.unchanged += 1
        return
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


def _close(context: Any, connection: Connection, row: Pending, *, failed: bool) -> None:
    """Close the version of `row`, or keep it open for its next try. A push that is opening the row again holds it
    until its commit: that version is closed by nobody, and nobody waits for the push."""
    closed = 0
    try:
        with connection.transaction():
            turns.bound(connection, BRIEF_WAIT_MS)
            if failed:
                connection.execute(_FAILED, (retry_at(context.clock(), row.attempts + 1), row.pos))
            else:
                closed = connection.execute(_DECIDED, (context.clock(), row.pos)).rowcount
    except psycopg.errors.LockNotAvailable:
        return
    if closed:
        PROGRESS.closed()


def _judged(
    context: Any,
    connection: Connection,
    row: Pending,
    verified: access.Pass,
    work: Round,
    *,
    listed: bool,
    wait_ms: int,
    part: Part,
    brief: bool = False,
    seconds: float = math.inf,
) -> str:
    """One turn of a row: how it ended (`DONE`, `HELD`, `MORE`), what is judged is in `part`. `listed`: the row is the
    version of the drain's list. With `brief` (the job) the first held lock ends the turn. After `seconds` no further
    session is begun; the first one always is, so each turn gets on."""
    now = max(row.requested_at, context.clock() - timedelta(seconds=GRACE_SECONDS))
    held, ends, begun = False, time.perf_counter() + seconds, False
    if part.sessions is None:
        try:
            with connection.transaction():
                # a stored record writes the audit rows of `renewed` while its sessions are found
                turns.bound(connection, work.wait(wait_ms))
                found = asked(connection, row, now, context.config, verified)
            part.sessions = found
        except turns.REFUSED:
            work.refused += 1
            held = True
        except Exception as error:
            LOG.warning(
                "access.pending_failed occasion=%s trigger=%s error=%s", row.occasion, row.trigger, type(error).__name__
            )
            part.failed = True
    for session in part.sessions or ():
        if session in part.judged:
            continue
        if listed and work.covers(session, row):
            work.combined += 1
            part.judged.add(session)
            continue
        if begun and time.perf_counter() >= ends:
            return MORE
        begun = True
        try:
            _session(
                context,
                connection,
                session,
                trigger=row.trigger,
                now=now,
                verified=verified,
                work=work,
                wait_ms=wait_ms,
            )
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
        work.at[session] = now
        part.judged.add(session)
    if held and not part.failed:
        return HELD
    _close(context, connection, row, failed=part.failed)
    work.failed += part.failed
    return DONE


def decide(context: Any, connection: Connection, row: Pending, verified: access.Pass) -> list[UUID]:
    """Decide the sessions of one open row at once and close its version, or keep it open for its next try when a part
    failed (module docstring); the sessions judged, also those whose order stays, in the order they were judged. A row
    for which another transaction held a lock stays open as it is."""
    part = Part(row.pos)
    _judged(context, connection, row, verified, Round(), listed=False, wait_ms=BRIEF_WAIT_MS, part=part)
    return [session for session in part.sessions or () if session in part.judged]


def _turn(  # noqa: PLR0917 - the drain's own state
    context: Any,
    connection: Connection,
    listed: Pending,
    verified: access.Pass,
    work: Round,
    wait_ms: int,
    *,
    brief: bool = False,
) -> str:
    """One turn of a row of the list at its version of now (`agent_hub.models.pending_claim`), going on where the last
    turn of that version ended (`_PART`); how it ended (`_judged`)."""
    with claimed(connection, listed.key, context.clock()) as found:
        if found is None:
            return DONE
        row = Pending(*found)
        part = _PART.get(row.key)
        if part is None or part.pos != row.pos:
            part = _PART[row.key] = Part(row.pos)
        ended = _judged(
            context,
            connection,
            row,
            verified,
            work,
            listed=row.pos == listed.pos,
            wait_ms=wait_ms,
            part=part,
            brief=brief,
            seconds=PIECE_SECONDS,
        )
        if ended == DONE:
            del _PART[row.key]
        return ended


def _list(connection: Connection, upto: datetime | None, now: datetime) -> list[Pending]:
    """The whole list of a drain (`open_rows`), `BATCH` rows per statement."""
    found: list[Pending] = []
    while True:
        with connection.transaction():
            rows = open_rows(connection, upto, now, after=found[-1].pos if found else 0)
        found.extend(rows)
        if len(rows) < BATCH:
            return found


def _drained(  # noqa: PLR0917 - the figures of one line
    listed: Sequence[Pending], held: int, more: int, work: Round, now: datetime, begun: float
) -> int:
    """End a drain: write its log line when it had rows (module docstring), and let the worker go on with the rows
    whose time was up; the rows of its list."""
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
    if more:
        worker.queue(after_answer)
    return len(listed)


def drain(context: Any) -> int:
    """Decide every row that is open now and whose next try is due; the rows of the list. The list is read once, so a
    drain ends however fast rows are opened again, and each row of it gets its turn: what is opened meanwhile has a
    signal of its own. A row a held lock left open is tried again after the others (`ROUNDS_MS`), then by the next
    drain or the job. A row whose time was up goes on in the next drain, behind the rows not begun yet."""
    bound.bind(context.config)
    verified = access.platform_once(context.config.platform_root_key)
    work, begun, now = Round(), time.perf_counter(), context.clock()
    with context.pool.connection() as connection:
        listed = _list(connection, None, now)
        left, more = sorted(listed, key=lambda row: row.key in _PART), 0
        for wait_ms in ROUNDS_MS:
            work.refused = 0
            ended = [(row, _turn(context, connection, row, verified, work, wait_ms)) for row in left]
            more += sum(how == MORE for _row, how in ended)
            left = [row for row, how in ended if how == HELD]
    return _drained(listed, len(left), more, work, now, begun)


def left_over(context: Any) -> int:
    """The job `models.access_pending`: the rows older than `GRACE_SECONDS` (module docstring); the rows of its list,
    which is read once as that of `drain`. A pass ends after a few held locks (`agent_hub.jobs.turns`); a row whose
    time was up is the worker's from then on."""
    bound.bind(context.config)
    verified = access.platform_once(context.config.platform_root_key)
    work, begun, now, more = Round(), time.perf_counter(), context.clock(), 0
    with context.pool.connection() as connection, LEFT.round() as pass_:
        listed = _list(connection, now - timedelta(seconds=GRACE_SECONDS), now)
        rows = {row.key: row for row in listed}
        for key in pass_.turns(rows):
            with pass_.step(key) as wait_ms:
                ended = _turn(context, connection, rows[key], verified, work, wait_ms, brief=True)
                more += ended == MORE
                if ended == HELD:
                    raise AuditHeld
    return _drained(listed, len(LEFT.left()), more, work, now, begun)


def after_answer(context: Any) -> None:
    """The work the notification worker runs for `access.pending`: every open row."""
    drain(context)


def on_pending(_name: str, _ids: Mapping[str, Any]) -> None:
    """`access.pending` (`agent_hub.models.signals`): drain the open rows on the notification worker, right after the
    answer."""
    worker.queue(after_answer)
