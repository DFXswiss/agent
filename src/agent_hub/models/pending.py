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
   lock first, `access.changes`, as before), or the sessions of a stored or removed record - which also ends the
   blocks a renewed own subscription ends (`occasions.credential_sessions`, the task rows locked before the first
   audit row, as before);
2. one short transaction per session decides it again (`access.decide_again` of that session alone, with the row's
   trigger, `after_answer`: the hold by urgency begins and ends here, as in the periodic review), and its frames,
   hints and notification rows go out after its commit - the decisions, audit rows, notifications and the lock
   order (the task row, then the audit chain) are those the request made before;
3. one statement closes the row's version (`pos`): a request that made the row open again meanwhile keeps it open.

The rows are decided in the order they were opened (`pos`), so the facts of one push are decided in their order.

A session that fails is logged and stops no other; the row is closed all the same, and the periodic review
(`occasions.review`) decides again for the sessions a failure leaves behind, as it did after a failed decision after
an outbox push. The time of a decision is the request's while the row is younger than `GRACE_SECONDS`, else the hub's
clock less that grace: a row left over by a restart is not decided at a time long past. The job
`models.access_pending` (`agent_hub.models.jobs`) drains the rows older than `GRACE_SECONDS` every `JOB_SECONDS`, so a
row whose signal was lost (a hub process that stopped after the commit) is decided within that period.

`open_count` serves a person's open rows to `GET /v1/me` (`access_decisions`): while the count is not zero, the hub has
not decided yet what that person's last change means for their live sessions.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.models import access, occasions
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

_UPSERT = (
    "INSERT INTO hub.access_pending (occasion, subject, trigger, user_id, kind, record_id, removed, requested_at)"
    " SELECT %s, subject, %s, %s, %s, %s, %s, %s FROM unnest(%s::text[]) AS subject ORDER BY subject"
    " ON CONFLICT (occasion, subject, trigger) DO UPDATE SET user_id = EXCLUDED.user_id, kind = EXCLUDED.kind,"
    " record_id = EXCLUDED.record_id, removed = EXCLUDED.removed, pos = DEFAULT,"
    " requested_at = EXCLUDED.requested_at, decided_at = NULL"
)
"""One open row per subject (in the order of the subjects, so two writers of the same subjects never wait for each
other in turn); an existing row is made open again with the new request's values and a new `pos`."""
_OPEN = (
    "SELECT occasion, subject, trigger, user_id, kind, record_id, removed, pos, requested_at FROM hub.access_pending"
    " WHERE decided_at IS NULL AND requested_at <= COALESCE(%s::timestamptz, 'infinity') ORDER BY pos LIMIT %s"
)
"""The open rows in the order they were opened, up to a time or all of them (null), by `access_pending_open`."""
_DECIDED = "UPDATE hub.access_pending SET decided_at = %s WHERE pos = %s AND decided_at IS NULL"
"""Close the version a drain decided (a later request gave the row a new `pos` and keeps it open)."""
_COUNT = "SELECT count(*), min(requested_at) FROM hub.access_pending WHERE user_id = %s AND decided_at IS NULL"
"""A person's open rows and the time of the oldest (`access_pending_user_open`)."""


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
    if not subjects:
        return
    connection.execute(_UPSERT, (occasion, trigger, user, kind, record, removed, at, sorted(set(subjects))))
    if (SIGNAL, {}) not in effects.signals:
        effects.signal(SIGNAL)


def owner(connection: Connection, effects: Effects, user: UUID, at: datetime) -> None:
    """The owner's access settings changed (`PUT /v1/me/settings`): the owner's live sessions, trigger `setting`."""
    _write(connection, effects, OWNER, [str(user)], access.SETTING, at, user)


def task(connection: Connection, effects: Effects, task_id: UUID, trigger: str, at: datetime, *, user: UUID) -> None:
    """The task's consent (`access.CONSENT`) or model (`access.MODEL`) changed, by `user`: the task's live sessions."""
    _write(connection, effects, TASK, [str(task_id)], trigger, at, user)


def sessions(connection: Connection, effects: Effects, found: Sequence[UUID], trigger: str, at: datetime) -> None:
    """A device reported a fact about the access of `found` (an observation, a reading, a refusal)."""
    _write(connection, effects, SESSION, [str(session) for session in found], trigger, at)


def accesses(connection: Connection, effects: Effects, keys: Sequence[str], trigger: str, at: datetime) -> None:
    """New readings of the accesses `keys`, or an answered request that ended the block of one (trigger
    `observation`): the live sessions without an access that they may serve (`occasions.serving`)."""
    _write(connection, effects, ACCESS, list(keys), trigger, at)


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
    """A record of the owner's model access was stored, or `removed` (`occasions.credential_sessions`): `record` names a
    further subscription, None the owner's own record of `kind`. Nothing for a kind that is no model access."""
    if kind not in occasions.KINDS:
        return
    subject = f"{user}/{kind}/{'' if record is None else record}/{'removed' if removed else 'stored'}"
    trigger = access.STORED if record is None else access.RELEASE
    _write(connection, effects, CREDENTIAL, [subject], trigger, at, user, kind, record, removed)


def open_count(connection: Connection, user: UUID) -> dict[str, Any]:
    """`access_decisions` of `GET /v1/me`: how many decisions of the person's changes are still open and the time of
    the oldest one's request (null while none is open)."""
    row = cast(tuple[int, datetime | None], connection.execute(_COUNT, (user,)).fetchone())
    return {"pending": int(row[0]), "oldest_requested_at": None if row[1] is None else format_time(row[1])}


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
    )


def open_rows(connection: Connection, upto: datetime | None) -> list[Pending]:
    """The open rows in the order they were opened, at most `BATCH`, whose request is not later than `upto` (None:
    every open row)."""
    return [Pending(*found) for found in connection.execute(_OPEN, (upto, BATCH)).fetchall()]


def decide(context: Any, connection: Connection, row: Pending, verified: access.Pass) -> list[UUID]:
    """Decide the sessions of one open row and close its version (module docstring); the sessions decided."""
    now = max(row.requested_at, context.clock() - timedelta(seconds=GRACE_SECONDS))
    done: list[UUID] = []
    try:
        with connection.transaction():
            found = asked(connection, row, now, context.config, verified)
    except Exception as error:
        LOG.warning(
            "access.pending_failed occasion=%s trigger=%s error=%s", row.occasion, row.trigger, type(error).__name__
        )
        found = []
    for session in found:
        effects, notices = Effects(), list[Notification]()
        try:
            with connection.transaction():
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
        except Exception as error:
            LOG.warning(
                "access.pending_failed session=%s trigger=%s error=%s", session, row.trigger, type(error).__name__
            )
            continue
        done.append(session)
        effects.flush()
        publish_rows(notices, context.pool)
    with connection.transaction():
        connection.execute(_DECIDED, (context.clock(), row.pos))
    return done


def drain(context: Any, *, older_than: float | None = None) -> int:
    """Decide every open row - with `older_than` only those whose request is older by that many seconds (the job) -
    until a read takes fewer than `BATCH`; the rows decided."""
    bound.bind(context.config)
    verified = access.platform_once(context.config.platform_root_key)
    total = 0
    with context.pool.connection() as connection:
        while True:
            upto = None if older_than is None else context.clock() - timedelta(seconds=older_than)
            with connection.transaction():
                rows = open_rows(connection, upto)
            for row in rows:
                decide(context, connection, row, verified)
            total += len(rows)
            if len(rows) < BATCH:
                return total


def left_over(context: Any) -> int:
    """The job `models.access_pending`: the rows older than `GRACE_SECONDS` (module docstring)."""
    return drain(context, older_than=GRACE_SECONDS)


def after_answer(context: Any) -> None:
    """The work the notification worker runs for `access.pending`: every open row."""
    drain(context)


def on_pending(_name: str, _ids: Mapping[str, Any]) -> None:
    """`access.pending` (`agent_hub.models.signals`): drain the open rows on the notification worker, right after the
    answer."""
    worker.queue(after_answer)
