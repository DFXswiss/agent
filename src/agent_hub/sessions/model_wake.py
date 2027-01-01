"""The hub continues a main session the model provider refused when no runner does (ADR-4686).

The runner continues a refused turn by the hub's schedule (`agent_hub.models.refusals`, `agent_runner.model.retry`) and
names the time (`session_wait`, `session.retry_wait_until`). A session it does not continue - an older runner gave an
overload up after three tries, a runner lost its note of the turn, a login the provider refused - stood still until a
person wrote. The hub continues such a session itself, by the same schedule.

- **Which** (`_STOPS`): an open task that is `idle` for a reason of `REASONS` or waits for nothing but a continuation
  (`derive.stands_still`), whose newest main session rests and ended its last turn that way, `GRACE` after the hub
  received the stop and after the runner's named time passed: until then the continuation is the runner's. Never one
  that waits for an access or is held by the urgency rule (each continues by itself), nor one a person stopped or
  interrupted (`failover.held`). A refused login goes on only once an access of the session may work again
  (`agent_hub.models.refused_login.renewed`). A stop for want of credit waits for a person. A task in the working mode
  `coordinator` is left to its mode.
- **When** (`plan`): the refusals since the last answered or person's turn are one chain (`chain`); its length is the
  attempt whose wait `refusals.wait` names, with the session's own part of the spread. The first continuation of the hub
  waits as the third of the runner, which had its tries before; a login that was renewed is tried at once, but
  `LOGIN_GRACE` after the stop at the earliest, the time the runner tries the renewed login itself. Never before the
  known end of a limit of the session's access.
- **How often**: until the newest refusals of the stop's class lasted `refusals.BOUNDS` of it, or all of the chain
  `refusals.LONGEST` (`Chain.ends`). Then the stop is `exhausted`: the task keeps its reason, its attention record is
  `needs_decision/model_refused`, and the audit names the end.
- **How**: a row `planned` of `hub.model_wake` once per stop (its unique index), listed to the session's device as a
  notice from `due_at` on (`agent_hub.notices.model_wake`), so a restart of the hub or the runner loses nothing. The
  session's `retry_wait_until` names the time, so the task shows that it goes on by itself. While a limit of the access
  or the answer another session on it waits for holds a due one (`holds`), the job names the next time (`_holding`): the
  known end of the limit, else the next look, at most `HELD` past `due_at`. The time of a device that is away is never
  moved: past `derive.RETRY_STARTS_S` its task no longer says that it goes on.

Every step is audited `session.model_wake`. `run` is the job (`agent_hub.models.jobs`): time passes without an event;
while no task stands still and none is due it is two reads of partial indexes and no write. With tasks that stand still
it reads their stops and their due continuations as well, and it writes only while a due one is held. A subagent whose
login was refused is continued by its runner alone; `on_refused` tells the person who can renew it, also when its task
never stood still for it. Each stop is decided in a transaction of its own under its task's lock.

**The tasks that wait for a login** are looked at in one circle of the process (`_Look`), `LOGIN_PAGE_LIMIT` tasks per
pass (`_look`). `on_access` is the event path of a renewed login: after the decisions that waited at the change, the
notification worker goes round once for all events until then (`signals.queue_last`), and page after page lets the
decisions that came meanwhile go first. Later decisions never put the look off, however many keep coming: an event
behind them gets a look of its own after them. A change that falls into an open circle adds one further circle after it.
`logins` is the safety net, a job of its own every `LOGIN_JOB_SECONDS`: it goes on with an open circle or begins one,
and is woken again until the circle is closed. A restart of the hub loses the position alone: the job begins anew.

The worker and the job may look at the same time, and either may fail or stop in the middle. What is open changes only
when a pass succeeded (`_passed`): a change stays noted (`_Look.again`) until the first page of a circle that began
after it was looked at, and the position moves only for the pass that began at it. A pass that fails therefore leaves
both as they were and wakes the job for them (`_failed`).

No step waits long for a lock, neither in the jobs nor on the event path (`agent_hub.jobs.turns`, ADR-4716 section 7):
one that finds a lock held longer is rolled back, and the job is woken after a second to do it first.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.jobs import turns
from agent_hub.jobs.runner import wake as wake_job
from agent_hub.models import limits, refusals, refused_login
from agent_hub.notifications import signals as worker
from agent_hub.notifications.rules import publish_rows
from agent_hub.sessions import failover, prompts
from agent_hub.sessions.derive import (
    ACTIVE_TASK_SQL,
    CONTINUED_TASK_SQL,
    MODEL_STOP_REASONS,
    MODEL_STOPS,
    RETRY_STARTS_S,
    RETRYING_TASK_SQL,
    stands_still,
)
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, Actor, TaskRow, audit, lock_task, refresh_task

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.sessions.model_wake")
AUDIT = "session.model_wake"
PLANNED, DELIVERED, EXHAUSTED = "planned", "delivered", "exhausted"
NOTICE_HINT = "notice_now"
"""The content-free hint to the device that is to hand a notice now (`agent_hub.notices.routes.NOTICE_HINT`)."""
LOGIN = refused_login.REASON
REASONS = tuple(sorted(MODEL_STOP_REASONS - {MODEL_STOPS["billing_error"]}))
"""The classes of a stop the hub continues after; every one but the want of credit."""
TIMED = tuple(reason for reason in REASONS if reason != LOGIN)
"""The reasons time alone ends, which `run` decides; a refused login ends with an event (`on_access`, `logins`)."""
BOUNDS = {MODEL_STOPS[error]: bound for error, bound in refusals.BOUNDS.items()}
JOB_SECONDS = 15.0
LOGIN_JOB_SECONDS = 300.0
JOB, LOGIN_JOB = "models.refusal_wake", "models.refused_logins"
WOKEN: turns.Turns[UUID] = turns.Turns(JOB)
"""The tasks whose stop another transaction's lock left undecided (`agent_hub.jobs.turns`)."""
KEPT: turns.Turns[UUID] = turns.Turns(JOB)
"""The tasks whose held continuation could not get its new time."""
LOGINS: turns.Turns[UUID] = turns.Turns(LOGIN_JOB)
"""The tasks that wait for a login and were left over, and as `_FIRST` the end of the notices."""
CHILDREN: turns.Turns[refused_login.Stop] = turns.Turns(LOGIN_JOB)
"""The refused subagents whose notice was left over. Unlike the others they are known to this process alone: after a
restart the next refusal of the same login tells the person."""
GRACE = timedelta(seconds=30)
"""How long after a stop, and after the time the runner named, the continuation is the runner's alone."""
LOGIN_GRACE = timedelta(seconds=330)
"""The runner tries a renewed login itself 300 s after the refusal (`agent_runner.model.fallback`); the hub after it."""
RUNNER_FIRST = 2
"""The continuations of a chain the hub leaves to the runner: its own first one waits as the third."""
HELD = timedelta(seconds=refusals.WAITS[-1][0])
"""How long after `due_at` a continuation may wait for the answer of another session on its access and still count as
one that goes on by itself (`_held_until`): as long as the runner holds one of its own."""
HINTED = timedelta(hours=1)
"""How long a due continuation its device has not handed is hinted by `_DUE`; one a limit held for longer is hinted once
nothing holds it any more (`_holding`)."""
PAGE_LIMIT = 100
LOGIN_PAGE_LIMIT = 25
"""The tasks that wait for a login one pass looks at: each may take two transactions of its own."""
HISTORY_PAGE_LIMIT = 500
"""The transitions of a session one statement reads of its chain (`_history`), which ends at `refusals.LONGEST`."""
_STOP_LIST = ", ".join(f"'{reason}'" for reason in sorted(MODEL_STOP_REASONS))
STOPPED_SQL = (
    f"SELECT x.id FROM ((SELECT id FROM hub.task WHERE {CONTINUED_TASK_SQL} AND state_reason = ANY(%(reasons)s)"
    " AND id > %(after)s ORDER BY id LIMIT %(page)s)"
    f" UNION ALL (SELECT id FROM hub.task WHERE state IN {ACTIVE_TASK_SQL} AND {RETRYING_TASK_SQL}"
    " AND id > %(after)s ORDER BY id LIMIT %(page)s)) x ORDER BY x.id LIMIT %(page)s"
)
"""One page of the tasks that stand still: those that rest with the reason of their stop, from the partial index
`task_model_stopped`, and those that wait for nothing but a continuation, from `task_active`; each arm names the
predicate of its index. A task of the second arm does not name the class of its stop, `_STOPS` reads it."""
_STOPS = (
    "SELECT m.task_id, m.id, x.seq, x.reason, x.received_at FROM unnest(%(tasks)s::uuid[]) k(id)"
    " CROSS JOIN LATERAL (SELECT s.* FROM hub.session s WHERE s.task_id = k.id AND s.depth = 0"
    " ORDER BY s.created_at DESC, s.id DESC LIMIT 1) m"
    " CROSS JOIN LATERAL (SELECT n.seq, n.state, n.reason, n.received_at FROM hub.session_transition n"
    f" WHERE n.session_id = m.id AND (n.state = 'working' OR (n.state = 'idle' AND n.reason IN ({_STOP_LIST})))"
    " ORDER BY n.seq DESC LIMIT 1) x"
    " WHERE m.state IN ('idle', 'suspended') AND m.device_id IS NOT NULL AND x.state = 'idle'"
    " AND x.reason = ANY(%(reasons)s) AND x.received_at <= %(before)s"
    " AND (m.retry_wait_until IS NULL OR m.retry_wait_until <= %(before)s)"
    " AND (m.wait_until IS NULL OR m.wait_until <= %(before)s)"
    " AND NOT EXISTS (SELECT 1 FROM hub.session_access q WHERE q.session_id = m.id AND q.wait IS NOT NULL)"
    " AND NOT EXISTS (SELECT 1 FROM hub.urgency_hold u WHERE u.session_id = m.id AND u.released_at IS NULL)"
    " AND NOT EXISTS (SELECT 1 FROM hub.task_mode o WHERE o.task_id = m.task_id AND o.mode = 'coordinator'"
    " AND o.state = 'on')"
    " AND NOT EXISTS (SELECT 1 FROM hub.model_wake w WHERE w.session_id = m.id AND w.stop_seq = x.seq"
    " AND w.event IN ('planned', 'exhausted')) ORDER BY m.task_id"
)
"""The stops of some tasks the hub may continue (module docstring, "Which"), each by lookups of its own session."""
_HISTORY = (
    "SELECT seq, state, reason, received_at FROM hub.session_transition WHERE session_id = %s AND seq < %s"
    " ORDER BY seq DESC LIMIT %s"
)
"""One page of a session's transitions before one of them, newest first, by the primary key."""
_INSERT = (
    "INSERT INTO hub.model_wake (id, wake_id, org_id, wg_id, task_id, session_id, stop_seq, event, reason, attempt,"
    " first_at, due_at, device_id, at) VALUES (%(id)s, %(wake)s, %(org)s, %(wg)s, %(task)s, %(session)s, %(seq)s,"
    " %(event)s, %(reason)s, %(attempt)s, %(first)s, %(due)s, %(device)s, %(at)s) ON CONFLICT DO NOTHING RETURNING id"
)
_DUE = (
    "SELECT DISTINCT s.device_id FROM hub.model_wake w JOIN hub.session s ON s.id = w.session_id"
    " WHERE w.event = 'planned' AND w.due_at <= %(now)s AND w.due_at > %(since)s"
    " AND s.state IN ('idle', 'suspended') AND s.device_id IS NOT NULL"
    " AND NOT EXISTS (SELECT 1 FROM hub.model_wake d WHERE d.wake_id = w.id AND d.event = 'delivered')"
    " AND COALESCE((SELECT n.seq FROM hub.session_transition n WHERE n.session_id = s.id AND n.state = 'working'"
    " ORDER BY n.seq DESC LIMIT 1), 0) < w.stop_seq"
)
"""The devices with a continuation that is due and not handed yet (the partial index `model_wake_due`)."""
_HANDING = (
    "SELECT m.device_id, m.task_id, m.id, w.due_at, m.retry_wait_until FROM unnest(%(tasks)s::uuid[]) k(id)"
    " CROSS JOIN LATERAL (SELECT s.* FROM hub.session s WHERE s.task_id = k.id AND s.depth = 0"
    " ORDER BY s.created_at DESC, s.id DESC LIMIT 1) m JOIN hub.device v ON v.id = m.device_id"
    " CROSS JOIN LATERAL (SELECT e.id, e.stop_seq, e.due_at FROM hub.model_wake e WHERE e.session_id = m.id"
    " AND e.event = 'planned' ORDER BY e.stop_seq DESC LIMIT 1) w"
    " WHERE m.state IN ('idle', 'suspended') AND w.due_at <= %(now)s"
    " AND v.offline_since IS NULL AND v.retired_at IS NULL"
    " AND NOT EXISTS (SELECT 1 FROM hub.model_wake d WHERE d.wake_id = w.id AND d.event = 'delivered')"
    " AND COALESCE((SELECT n.seq FROM hub.session_transition n WHERE n.session_id = m.id AND n.state = 'working'"
    " ORDER BY n.seq DESC LIMIT 1), 0) < w.stop_seq"
    " AND NOT EXISTS (SELECT 1 FROM hub.session_access q WHERE q.session_id = m.id AND q.wait IS NOT NULL)"
    " AND NOT EXISTS (SELECT 1 FROM hub.urgency_hold u WHERE u.session_id = m.id AND u.released_at IS NULL)"
    " ORDER BY w.due_at, w.id"
)
"""The continuations of some tasks that are due and not handed yet, on devices that are there: a silent device leaves
open what becomes of its session, so nothing prolongs the time its task names."""
_KEEP = (
    "UPDATE hub.session SET retry_wait_until = %(until)s, retry_wait_at = %(now)s WHERE id = %(session)s"
    " AND state IN ('idle', 'suspended') AND retry_wait_until = %(named)s RETURNING id"
)
"""The new time of a held continuation; nothing once a turn began or its runner named a time."""
_ACCESSES = (
    "SELECT s.id, "
    + limits.ACCESS_KEY.format(key="a.key", order="a")
    + " FROM hub.session_access a JOIN hub.session s ON s.id = a.session_id JOIN hub.device d ON d.id = s.device_id"
    + limits.PROGRAM_JOIN
    + " WHERE a.session_id = ANY(%s)"
)


@dataclass(frozen=True)
class Stop:
    """A main session's turn the provider refused: its `idle` transition `seq`, received at `at`."""

    task: UUID
    session: UUID
    seq: int
    reason: str
    at: datetime


@dataclass(frozen=True)
class Wake:
    """One row of `hub.model_wake` to write (`write`)."""

    stop: Stop
    event: str
    wake: UUID | None = None
    attempt: int | None = None
    first_at: datetime | None = None
    due_at: datetime | None = None
    device: UUID | None = None


def stops(connection: Connection, tasks: Sequence[UUID], reasons: Sequence[str], now: datetime) -> list[Stop]:
    """The stops of `tasks` for one of `reasons` the hub may continue at `now` (`_STOPS`)."""
    values = {"tasks": list(tasks), "reasons": list(reasons), "before": now - GRACE}
    return [Stop(*row) for row in connection.execute(_STOPS, values).fetchall()]


def ready(connection: Connection, stop: Stop, now: datetime) -> bool:
    """No person stopped or interrupted the session, and a refused login may work again."""
    if any(failover.held(connection, stop.session)):
        return False
    return stop.reason != LOGIN or refused_login.renewed(connection, stop.session, stop.at, now)


@dataclass(frozen=True)
class Chain:
    """The refusals a stop ends (`chain`): when they began, how many came before it, and when the newest ones of its
    own class began, which no other class interrupts."""

    first: datetime
    before: int
    same: datetime

    def ends(self, stop: Stop) -> bool:
        """The bound is reached: that of the class for its own refusals, or the longest one for all of them, so classes
        that take turns do not go on without end."""
        return stop.at - self.same >= BOUNDS[stop.reason] or stop.at - self.first >= refusals.LONGEST


def _history(connection: Connection, stop: Stop) -> Iterator[tuple[str, str | None, datetime]]:
    """The transitions before `stop`, newest first, read page by page as far as the caller asks. No number bounds them:
    a session whose device pauses in every wait writes several per refusal, and a chain cut short would begin anew."""
    seq = stop.seq
    while rows := connection.execute(_HISTORY, (stop.session, seq, HISTORY_PAGE_LIMIT)).fetchall():
        yield from ((state, reason, at) for _seq, state, reason, at in rows)
        seq = rows[-1][0]


def chain(connection: Connection, stop: Stop) -> Chain:
    """The stops back to the last turn that ended without one, that a person started, or that ran at least
    `refusals.WORKED` before it was refused. An `idle` without a stop is the end of a turn only when the session worked
    right before it: a session that is resumed after a pause reports the same `idle` once its agent is ready, and that
    ends nothing. What lies `refusals.LONGEST` before the stop is not read: the chain is at its bound by then."""
    first, before, ended, answered = stop.at, 0, stop.at, False
    same, other = stop.at, False
    for state, reason, at in _history(connection, stop):
        if stop.at - first >= refusals.LONGEST:
            break
        if state == "working":
            # `ended`: when the next transition ended this turn
            if answered or reason in (None, prompts.TYPED_TURN) or ended - at >= refusals.WORKED:
                break
        elif state == "idle" and reason in MODEL_STOP_REASONS:
            first, before, other = at, before + 1, other or reason != stop.reason
            same = same if other else at
        ended, answered = at, state == "idle" and reason not in MODEL_STOP_REASONS
    return Chain(first, before, same)


def accesses(connection: Connection, sessions: Sequence[UUID]) -> dict[UUID, str]:
    """The access key (`limits.ACCESS_KEY`) of the current order of each of `sessions` that has one."""
    found = connection.execute(_ACCESSES, (list(sessions),)).fetchall()
    return {session: key for session, key in found if key is not None}


def holds(connection: Connection, sessions: Sequence[UUID], now: datetime) -> dict[UUID, limits.Limit | None]:
    """Which of a device's `sessions` with a due continuation, the oldest one first, must not start now: the limit that
    holds the session's access, or None for one that follows the answer of an earlier session on the same access."""
    keys = accesses(connection, sessions) if sessions else {}
    limited = limits.states(connection, keys.values(), now)
    held: dict[UUID, limits.Limit | None] = {}
    asking: set[str] = set()
    for session in sessions:
        key = keys.get(session)
        if key is None:
            continue
        if key in limited or key in asking:
            held[session] = limited.get(key)
        else:
            asking.add(key)
    return held


def _held_until(limit: limits.Limit | None, due_at: datetime, now: datetime) -> datetime | None:
    """The time a held continuation names: the known end of the limit, else the next look, at most `HELD` after
    `due_at`; None when nothing says that it goes on - past that bound, or on a refused login."""
    if limit is not None and limit.kind == limits.BLOCKED:
        return None
    if limit is not None and limit.until is not None:
        return limit.until
    until = min(due_at + HELD, now + timedelta(seconds=RETRY_STARTS_S))
    return until if until > now else None


def _limited_until(connection: Connection, session: UUID, now: datetime) -> datetime | None:
    """The known end of the limit that holds the session's access; None without one."""
    key = accesses(connection, [session]).get(session)
    held = None if key is None else limits.of(connection, key, now)
    return None if held is None else held.until


def due(stop: Stop, attempt: int, now: datetime, limited_until: datetime | None = None) -> datetime:
    """When the continuation after `stop` starts, `attempt` stops of its chain before it (module docstring)."""
    first = refusals.spread(stop.session, stop.at, refusals.WAITS[0][1])
    earliest = now if limited_until is None else max(now, limited_until)
    if stop.reason == LOGIN and attempt == 0:
        return max(stop.at + LOGIN_GRACE, earliest) + first
    planned = stop.at + refusals.wait(stop.session, stop.at, attempt + RUNNER_FIRST)
    # one whose time passed already - the hub was away, a login came late, a limit ended - still starts spread
    return max(planned, earliest + first)


def write(connection: Connection, task: TaskRow, wake: Wake, now: datetime, *, actor: Actor = HUB) -> bool:
    """Append the row with its audit row; False when the step was written before (the unique indexes)."""
    row = UUID(uuid7())
    stop = wake.stop
    values = {
        "id": row,
        "wake": wake.wake or row,
        "org": task.org_id,
        "wg": task.wg_id,
        "task": task.id,
        "session": stop.session,
        "seq": stop.seq,
        "event": wake.event,
        "reason": stop.reason,
        "attempt": wake.attempt,
        "first": wake.first_at,
        "due": wake.due_at,
        "device": wake.device,
        "at": now,
    }
    if connection.execute(_INSERT, values).fetchone() is None:
        return False
    detail = {
        "wake_id": str(wake.wake or row),
        "step": wake.event,
        "reason": stop.reason,
        "attempt": wake.attempt,
        "due_at": None if wake.due_at is None else format_time(wake.due_at),
    }
    target = ("session", stop.session)
    audit(
        connection,
        actor,
        AUDIT,
        task,
        now,
        detail=detail,
        session_id=stop.session,
        device_id=wake.device,
        target=target,
    )
    return True


def plan(connection: Connection, task_id: UUID, now: datetime, effects: Effects) -> str | None:
    """Decide the stop of one task in the caller's transaction, read again under the task's lock; the step written, None
    when the hub has nothing to continue."""
    task = lock_task(connection, task_id)
    standing = task is not None and stands_still(task.state, task.state_reason)
    found = [] if not standing else stops(connection, [task_id], REASONS, now)
    if task is None or not found or not ready(connection, found[0], now):
        return None
    stop = found[0]
    found_chain = chain(connection, stop)
    first, attempt = found_chain.first, found_chain.before + 1
    if found_chain.ends(stop):
        wake = Wake(stop, EXHAUSTED, attempt=attempt, first_at=first)
    else:
        start = due(stop, found_chain.before, now, _limited_until(connection, stop.session, now))
        wake = Wake(stop, PLANNED, attempt=attempt, first_at=first, due_at=start)
    if not write(connection, task, wake, now):
        return None
    if wake.due_at is not None:
        connection.execute(
            "UPDATE hub.session SET retry_wait_until = %s, retry_wait_at = %s WHERE id = %s",
            (wake.due_at, now, stop.session),
        )
    refresh_task(connection, task, now, HUB, effects)
    return wake.event


@contextmanager
def _step(context: Any, wait_ms: int) -> Iterator[Connection]:
    """The transaction of one step, each of its waits for a lock bounded (`agent_hub.jobs.turns.bound`)."""
    with transaction(context.pool) as connection:
        turns.bound(connection, wait_ms)
        yield connection


def _decide(context: Any, stop: Stop, now: datetime, wait_ms: int) -> str | None:
    """One stop, planned or given up; the task is locked only when there is something to decide. A failure is logged and
    stops no other task; a lock held longer than `wait_ms` is raised (`turns.REFUSED`), as by every step below."""
    effects = Effects()
    try:
        with _step(context, wait_ms) as connection:
            step = plan(connection, stop.task, now, effects) if ready(connection, stop, now) else None
        effects.flush()
    except turns.REFUSED:
        raise
    except Exception:
        LOG.exception("model_wake task_id=%s failed", stop.task)
        return None
    return step


def _tell(context: Any, task_id: UUID, now: datetime, wait_ms: int) -> None:
    """Tell the person who can renew the login the task stands still for (`refused_login.tell`), also while the task's
    session waits for an access; a failure is logged and stops no other task."""
    try:
        with _step(context, wait_ms) as connection:
            stop = refused_login.stop_of(connection, task_id)
            waited = stop is not None and stop.at + LOGIN_GRACE <= now
            told = None if stop is None else refused_login.tell(connection, stop, now, waited=waited)
        publish_rows(told or [], context.pool)
    except turns.REFUSED:
        raise
    except Exception:
        LOG.exception("model_wake tell task_id=%s failed", task_id)


def tell_child(context: Any, stop: refused_login.Stop) -> None:
    """Tell the person who can renew the login the provider refused a subagent at `stop` (`refused_login.tell`: once per
    login); nothing for a main session, whose task the attention record and `logins` cover. However late the worker
    comes, the login is the one of the order in effect at the stop, also when another order replaced it since. A notice
    a lock leaves over is written by the job, which is woken soon (`CHILDREN`)."""
    _tell_children(context, [stop])


def _tell_children(context: Any, refused: Iterable[refused_login.Stop]) -> None:
    with CHILDREN.round() as pass_:
        # not all that is left over: the event and the job may run at the same time, so neither forgets the other's
        for stop in pass_.turns(refused, whole=False):
            with pass_.step(stop) as wait_ms:
                _tell_one(context, stop, wait_ms)


def _tell_one(context: Any, stop: refused_login.Stop, wait_ms: int) -> None:
    """`tell_child` for one refused turn; a failure is logged and stops no other one."""
    try:
        with _step(context, wait_ms) as connection:
            child = connection.execute("SELECT depth > 0 FROM hub.session WHERE id = %s", (stop.session,)).fetchone()
            now = context.clock()
            told = refused_login.tell(connection, stop, now, waited=False) if child and child[0] else None
        publish_rows(told or [], context.pool)
    except turns.REFUSED:
        raise
    except Exception:
        LOG.exception("model_wake tell session_id=%s failed", stop.session)


def _page(
    context: Any, reasons: Sequence[str], after: UUID, now: datetime, *, decided: Sequence[str], limit: int
) -> tuple[UUID, list[UUID], dict[UUID, Stop]]:
    """One page of at most `limit` tasks that stand still for one of `reasons` after the task `after`: the last task
    read (`_FIRST` after the last page), the tasks and, by task, their stops of the reasons `decided`. It only reads."""
    values = {"reasons": list(reasons), "after": after, "page": limit}
    with transaction(context.pool) as connection:
        tasks = connection.execute(STOPPED_SQL, values).fetchall()
        found = stops(connection, [row[0] for row in tasks], decided, now) if tasks else []
    last = tasks[-1][0] if len(tasks) == limit else _FIRST
    return last, [row[0] for row in tasks], {stop.task: stop for stop in found}


def _holding(context: Any, tasks: Sequence[UUID], now: datetime) -> tuple[set[UUID], bool]:
    """The due continuations of `tasks` that must not start yet go on naming a time (`_held_until`) once the one they
    named passed, so their tasks keep showing the wait that ends by itself (KONZEPT E-106). The devices that may hand
    one that was held longer than `_DUE` hints it, and whether a lock left a continuation over (`KEPT`)."""
    named: dict[UUID, dict[str, Any]] = {}
    free: set[UUID] = set()
    with transaction(context.pool) as connection:
        found = connection.execute(_HANDING, {"tasks": list(tasks), "now": now}).fetchall()
        for device in {row[0] for row in found}:
            own = [row[1:] for row in found if row[0] == device]
            held = holds(connection, [session for _task, session, _due, _until in own], now)
            for task, session, due_at, until in own:
                if session not in held:
                    free |= {device} if due_at <= now - HINTED else set()
                    continue
                ends = _held_until(held[session], due_at, now)
                if ends is not None and until is not None and until <= now:
                    named[task] = {"session": session, "named": until, "until": ends, "now": now}
    with KEPT.round() as pass_:
        for task in pass_.turns(named):
            with pass_.step(task) as wait_ms:
                _keep(context, task, named[task], wait_ms)
    return free, pass_.cut


def _keep(context: Any, task_id: UUID, values: Mapping[str, Any], wait_ms: int) -> None:
    """Store the new time of one held continuation (`_KEEP`) and derive its task; never for a session a person stopped.
    A failure is logged and stops no other task."""
    effects = Effects()
    try:
        with _step(context, wait_ms) as connection:
            task = lock_task(connection, task_id)
            if task is None or any(failover.held(connection, values["session"])):
                return
            if connection.execute(_KEEP, values).fetchone() is not None:
                refresh_task(connection, task, values["now"], HUB, effects)
        effects.flush()
    except turns.REFUSED:
        raise
    except Exception:
        LOG.exception("model_wake hold task_id=%s failed", task_id)


_FIRST = UUID(int=0)


class _Cursor:
    """The last task of the job's newest full page in this process (as `agent_hub.sessions.model_retry.catch_up`)."""

    last: UUID = _FIRST


class _Look:
    """The circle over the tasks that wait for a login in this process (module docstring), under `_LOOK_LOCK`: the job
    and the event path go on with the same one."""

    after: UUID = _FIRST
    """The last task an open circle looked at; `_FIRST` while none is open."""
    again: bool = False
    """An access changed, and no circle that began after it has its first page behind it: another one follows."""
    changes: int = 0
    """How many changes were noted: a pass that began before the newest one does not settle it."""
    moves: int = 0
    """How often the position moved: of two passes from one page the first one moves it, also when a later circle came
    back to that page meanwhile."""
    pause: float = turns.AGAIN_S
    """The pause before the job repeats a failed pass: it doubles with each failure in a row up to the job's interval,
    so a lasting failure is no load."""


_LOOK_LOCK = threading.Lock()


@dataclass(frozen=True)
class _Begun:
    """What a pass found when it began (`_Look`)."""

    after: UUID
    changes: int
    moves: int


def run(context: Any) -> dict[str, int]:
    """The job: one page of the tasks that stand still, then a hint to every device with a continuation that is due;
    the number of steps written by step. A pass that a lock cut short reads the same page again."""
    now = context.clock()
    after, tasks, found = _page(context, REASONS, _Cursor.last, now, decided=TIMED, limit=PAGE_LIMIT)
    steps: list[str | None] = []
    with WOKEN.round() as pass_:
        for task in pass_.turns(found):
            with pass_.step(task) as wait_ms:
                steps.append(_decide(context, found[task], now, wait_ms))
    free, cut = _holding(context, tasks, now) if tasks else (set[UUID](), False)
    if not (cut or pass_.cut):
        _Cursor.last = after
    with transaction(context.pool) as connection:
        devices = {row[0] for row in connection.execute(_DUE, {"now": now, "since": now - HINTED}).fetchall()}
    effects = Effects()
    for device in sorted(devices | free):
        effects.hint(device, NOTICE_HINT, {})
    effects.flush()
    return _counted(steps)


def _counted(steps: Sequence[str | None]) -> dict[str, int]:
    counted = {step: steps.count(step) for step in sorted({step for step in steps if step is not None})}
    if counted:
        LOG.info("model_wake %s", " ".join(f"{step}={count}" for step, count in counted.items()))
    return counted


def _close(context: Any, wait_ms: int) -> None:
    """The notices of the logins that work again end (`refused_login.close`), also on the open pages of their
    recipients; a failure is logged and stops no task."""
    try:
        with _step(context, wait_ms) as connection:
            ended = refused_login.close(connection, context.clock())
        publish_rows(ended, context.pool)
    except turns.REFUSED:
        raise
    except Exception:
        LOG.exception("model_wake close failed")


def _look(context: Any) -> tuple[dict[str, int], bool]:
    """One pass of the circle (`_look_at`). The number of steps written by step, and whether the caller has to go on.
    Nothing of the circle changes before the pass succeeded, so one that fails or is stopped loses neither a change nor
    the page (module docstring)."""
    with _LOOK_LOCK:
        begun = _Begun(_Look.after, _Look.changes, _Look.moves)
    try:
        steps, after = _look_at(context, begun.after)
    except BaseException:
        _failed()
        raise
    return _counted(steps), _passed(begun, after)


def _passed(begun: _Begun, after: UUID | None) -> bool:
    """A pass succeeded up to the task `after`, None when a lock cut it short: whether its caller has to go on. The
    position moves unless another pass from the same page moved it first. The first page of a circle settles the changes
    noted before the pass began: every later page of that circle is read after them as well."""
    with _LOOK_LOCK:
        _Look.pause = turns.AGAIN_S
        if after is not None and _Look.moves == begun.moves:
            _Look.after, _Look.moves = after, begun.moves + 1
            if begun.after == _FIRST and _Look.changes == begun.changes:
                _Look.again = False
        return after is not None and (_Look.after != _FIRST or _Look.again)


def _failed() -> None:
    """A pass failed or was stopped: while a circle is open or a change waits for one the job repeats it soon, whoever
    made it. Else it was a look of the safety net alone, which the job's interval repeats."""
    with _LOOK_LOCK:
        if _Look.after == _FIRST and not _Look.again:
            return
        pause, _Look.pause = _Look.pause, min(_Look.pause * 2, LOGIN_JOB_SECONDS)
    wake_job(LOGIN_JOB, after=pause)


def _look_at(context: Any, start: UUID) -> tuple[list[str | None], UUID | None]:
    """The page after the task `start`: at the beginning of a circle the notices of the logins that work again end (the
    step `_FIRST`), then `LOGIN_PAGE_LIMIT` tasks that wait for a login, and the notices of refused subagents a lock
    left over. The steps written, and the last task of the page (`_page`). A pass that a lock cut short has none: it
    stays at its page, and the job goes on with it, woken for what was left over (`LOGINS`)."""
    now = context.clock()
    after, tasks, found = _page(context, (LOGIN,), start, now, decided=(LOGIN,), limit=LOGIN_PAGE_LIMIT)
    steps: list[str | None] = []
    with LOGINS.round() as pass_:
        for task in pass_.turns([_FIRST, *tasks] if start == _FIRST else tasks):
            with pass_.step(task) as wait_ms:
                if task == _FIRST:
                    _close(context, wait_ms)
                    continue
                _tell(context, task, now, wait_ms)
                if task in found:
                    steps.append(_decide(context, found[task], now, wait_ms))
    _tell_children(context, CHILDREN.left())
    return steps, None if pass_.cut else after


def logins(context: Any) -> dict[str, int]:
    """The job: one pass over the tasks that wait for a login (`_look`), woken again while the circle is open; the
    number of steps written by step."""
    counted, more = _look(context)
    if more:
        wake_job(LOGIN_JOB, after=turns.AGAIN_S)
    return counted


def after_access(context: Any) -> None:
    """After the accesses were decided again, on the notification worker: the change is noted, because a circle that is
    open began before it, and the event makes its first pass itself, whatever the job does at this moment."""
    with _LOOK_LOCK:
        _Look.again = True
        _Look.changes += 1
    _look_on(context)


def go_on(context: Any) -> None:
    """A further pass of the circle on the notification worker; none when the circle is closed already and every change
    is settled, as the job may have left it."""
    with _LOOK_LOCK:
        if _Look.after == _FIRST and not _Look.again:
            return
    _look_on(context)


def _look_on(context: Any) -> None:
    """One pass on the notification worker, and the next one behind what was queued meanwhile."""
    if _look(context)[1]:
        worker.queue_last(go_on, worker.DECISIONS)


def on_access(_name: str, _ids: Mapping[str, Any]) -> None:
    """`access.pending` (`agent_hub.models.signals`): a look after the worker decided the rows that are open now
    (`pending.on_pending`), one for all events until it begins; events behind later decisions share the next one."""
    worker.queue_last(after_access, worker.DECISIONS)


def on_refused(_name: str, ids: Mapping[str, Any]) -> None:
    """`session.login_refused` (`agent_hub.sessions.transitions`): the turn of a session ended with a refused login, and
    when the hub received that (`stopped_at`)."""
    stop = refused_login.Stop(UUID(str(ids["session_id"])), datetime.fromisoformat(ids["stopped_at"]))
    worker.queue(lambda context: tell_child(context, stop))
