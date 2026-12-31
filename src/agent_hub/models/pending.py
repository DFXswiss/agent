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
2. one short transaction per session decides it again (`access.decide_again` of that session alone, with the row's
   trigger, `after_answer`: the hold by urgency begins and ends here, as in the periodic review), and its frames,
   hints and notification rows go out after its commit - the decisions, audit rows, notifications and the lock
   order (the task row, then the audit chain) are those the request made before; the row of a `subagent.request` whose
   child starts on another device than its parent's (`session` with the trigger `child`,
   `agent_hub.operations.children.create_child`) makes the child's first decision instead and announces the child
   (`agent_hub.sessions.child_retry.begin`), and is closed in that same transaction, because the state of the child's
   device leaves the child out while the row is open (`agent_hub.device.state.LIVE_SQL`);
3. one statement closes the row's version (`pos`): a request that made the row open again meanwhile keeps it open.

The rows are decided in the order they were opened (`pos`), so the facts of one push are decided in their order. The
job alone may leave that order: a row it left over because of a lock is decided after later ones of the same pass, and
a failed row after those of its wait. Each decision reads the facts as they stand then, so the last one holds.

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
GRACE_SECONDS = 10.0
"""How long a row is the worker's alone: the job drains only older rows, and a row older than this is decided at the
hub's time less this grace instead of the request's."""
JOB_SECONDS = 30.0
"""The period of the job `models.access_pending`."""
BATCH = 100
"""The open rows one read of a drain takes; a drain reads again until a read takes fewer."""
RETRY_SECONDS = 30.0
"""The wait before the first retry of a row whose decision failed; it doubles with each failed attempt."""
RETRY_MAX_SECONDS = 3600.0
"""The longest wait between two tries of a row whose decision keeps failing."""
LEFT: turns.Turns[int] = turns.Turns("models.access_pending")
"""The versions (`pos`) of the rows another transaction's lock left over in a pass of the job."""
_PART: dict[int, set[UUID]] = {}
"""The sessions the job decided already of a row it left over, by the row's version; only the job's one pass uses it,
and a restart decides them once more."""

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
    " AND (retry_at IS NULL OR retry_at <= %s) ORDER BY pos LIMIT %s"
)
"""The open rows whose next try is due, in the order they were opened, up to a time or all of them (null), by
`access_pending_open`."""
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
    """A device reported a fact about the access of `found` (an observation, a reading, a refusal), or a registration
    placed the child `found` on another device than its parent's (trigger `access.CHILD`): one row per session, for the
    session's owner."""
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


def open_rows(connection: Connection, upto: datetime | None, now: datetime) -> list[Pending]:
    """The open rows whose next try is due at `now`, in the order they were opened, at most `BATCH`, whose request is
    not later than `upto` (None: every such row)."""
    return [Pending(*found) for found in connection.execute(_OPEN, (upto, now, BATCH)).fetchall()]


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


def decide(
    context: Any,
    connection: Connection,
    row: Pending,
    verified: access.Pass,
    *,
    wait_ms: int | None = None,
    pause: Callable[[], None] = lambda: None,
) -> list[UUID]:
    """Decide the sessions of one open row and close its version, or keep it open for its next try when a part
    failed (module docstring); the sessions decided. With `wait_ms` (the job) a lock held longer is no failure: it is
    raised (`turns.REFUSED`), the row stays open as it is, and the sessions decided so far are not decided again when
    the row's turn comes (`_PART`). `pause` is asked after a decided session before the next one and may stop the row
    there in the same way (`turns.Round.pause`)."""
    refused: tuple[type[Exception], ...] = () if wait_ms is None else turns.REFUSED
    # finding the sessions and closing the row decide nothing, so they never take the audit lock first (`turns.bound`)
    brief_ms = None if wait_ms is None else min(wait_ms, turns.HOLDING_MS)
    part = set[UUID]() if wait_ms is None else _PART.setdefault(row.pos, set())
    now = max(row.requested_at, context.clock() - timedelta(seconds=GRACE_SECONDS))
    done: list[UUID] = []
    failed = False
    try:
        with _transaction(connection, brief_ms):
            found = asked(connection, row, now, context.config, verified)
    except refused:
        raise
    except Exception as error:
        LOG.warning(
            "access.pending_failed occasion=%s trigger=%s error=%s", row.occasion, row.trigger, type(error).__name__
        )
        found, failed = [], True
    for session in found:
        if session in part:
            continue
        if done:
            pause()
        effects, notices = Effects(), list[Notification]()
        try:
            with _transaction(connection, wait_ms):
                if row.trigger == access.CHILD:
                    from agent_hub.sessions import child_retry  # noqa: PLC0415 - the sessions area imports the models

                    child_retry.begin(connection, session, now, effects)
                    # closed with the decision, before its hint `session.start` goes out: the state of the child's
                    # device leaves the child out while the row is open (`agent_hub.device.state.LIVE_SQL`)
                    connection.execute(_DECIDED, (context.clock(), row.pos))
                else:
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
        except refused:
            raise
        except Exception as error:
            LOG.warning(
                "access.pending_failed session=%s trigger=%s error=%s", session, row.trigger, type(error).__name__
            )
            failed = True
            continue
        done.append(session)
        part.add(session)
        effects.flush()
        publish_rows(notices, context.pool)
    with _transaction(connection, brief_ms):
        if failed:
            connection.execute(_FAILED, (retry_at(context.clock(), row.attempts + 1), row.pos))
        else:
            connection.execute(_DECIDED, (context.clock(), row.pos))
    return done


def drain(context: Any) -> int:
    """Decide every open row whose next try is due until a read takes fewer than `BATCH`; the rows read (a failed row
    waits for its next try, so it is read once per drain)."""
    bound.bind(context.config)
    verified = access.platform_once(context.config.platform_root_key)
    total = 0
    with context.pool.connection() as connection:
        while True:
            with connection.transaction():
                rows = open_rows(connection, None, context.clock())
            for row in rows:
                decide(context, connection, row, verified)
            total += len(rows)
            if len(rows) < BATCH:
                return total


def left_over(context: Any) -> int:
    """The job `models.access_pending`: the rows older than `GRACE_SECONDS` (module docstring); the rows read. A pass
    that left a row over because of a lock ends after the rows it read: that row is still open and would be read again
    at once."""
    bound.bind(context.config)
    verified = access.platform_once(context.config.platform_root_key)
    total = 0
    with context.pool.connection() as connection, LEFT.round() as pass_:
        while True:
            now = context.clock()
            with connection.transaction():
                rows = open_rows(connection, now - timedelta(seconds=GRACE_SECONDS), now)
            by_pos = {row.pos: row for row in rows}
            for pos in pass_.turns(by_pos):
                with pass_.step(pos) as wait_ms:
                    decide(context, connection, by_pos[pos], verified, wait_ms=wait_ms, pause=pass_.pause)
            total += len(rows)
            if pass_.cut or len(rows) < BATCH:
                break
    kept = LEFT.left()
    for pos in [pos for pos in _PART if pos not in kept]:
        del _PART[pos]
    return total


def after_answer(context: Any) -> None:
    """The work the notification worker runs for `access.pending`: every open row."""
    drain(context)


def on_pending(_name: str, _ids: Mapping[str, Any]) -> None:
    """`access.pending` (`agent_hub.models.signals`): drain the open rows on the notification worker, right after the
    answer."""
    worker.queue(after_answer)
