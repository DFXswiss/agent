"""The hub continues a main session the model provider refused when no runner does (ADR-4686).

The runner continues a refused turn by the hub's schedule (`agent_hub.models.refusals`, `agent_runner.model.retry`) and
names the time (`session_wait`, `session.retry_wait_until`). A session it does not continue - an older runner gave an
overload up after three tries, a runner lost its note of the turn, a login the provider refused - stood still until a
person wrote. The hub continues such a session itself, by the same schedule.

- **Which** (`_STOPS`): an open task that is `idle` for a reason of `REASONS`, whose newest main session rests and ended
  its last turn that way, `GRACE` after the hub received the stop and after the runner's named time passed: until then
  the continuation is the runner's. Never one that waits for an access or is held by the urgency rule (each continues by
  itself), nor one a person stopped or interrupted (`failover.held`). A refused login goes on only once an access of the
  session may work again (`agent_hub.models.refused_login.renewed`). A stop for want of credit waits for a person. A
  task in the working mode `coordinator` is left to its mode.
- **When** (`plan`): the refusals since the last answered or person's turn are one chain (`chain`); its length is the
  attempt whose wait `refusals.wait` names, with the session's own part of the spread. The first continuation of the hub
  waits as the third of the runner, which had its tries before; a login that was renewed is tried at once, but
  `LOGIN_GRACE` after the stop at the earliest, the time the runner tries the renewed login itself. Never before the
  known end of a limit of the session's access.
- **How often**: until the chain lasted `refusals.BOUNDS` of its class. Then the stop is `exhausted`: the task keeps its
  reason, its attention record is `needs_decision/model_refused`, and the audit names the end.
- **How**: a row `planned` of `hub.model_wake` once per stop (its unique index), listed to the session's device as a
  notice from `due_at` on (`agent_hub.notices.model_wake`), so a restart of the hub or the runner loses nothing. The
  session's `retry_wait_until` names the time, so the task shows that it goes on by itself.

Every step is audited `session.model_wake`. `run` is the job (`agent_hub.models.jobs`): time passes without an event;
while no task stands still and none is due it is two reads of partial indexes and no write. `on_access` is the event
path of a renewed login: after every change of an access the notification worker decided, it looks at the tasks that
wait for a login; `logins` is its safety net, a job of its own every `LOGIN_JOB_SECONDS`. A subagent whose login was
refused is continued by its runner alone; `on_refused` tells the person who can renew it, also when its task never stood
still for it. Each stop is decided in a
transaction of its own under its task's lock.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.models import limits, refusals, refused_login
from agent_hub.notifications import signals as worker
from agent_hub.notifications.rules import publish_rows
from agent_hub.sessions import failover, prompts
from agent_hub.sessions.derive import MODEL_STOP_REASONS, MODEL_STOPS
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
"""The reasons of an idle task the hub continues; every one but the want of credit."""
TIMED = tuple(reason for reason in REASONS if reason != LOGIN)
"""The reasons time alone ends, which `run` reads; a refused login ends with an event (`on_access`, `logins`)."""
BOUNDS = {MODEL_STOPS[error]: bound for error, bound in refusals.BOUNDS.items()}
JOB_SECONDS = 15.0
LOGIN_JOB_SECONDS = 300.0
GRACE = timedelta(seconds=30)
"""How long after a stop, and after the time the runner named, the continuation is the runner's alone."""
LOGIN_GRACE = timedelta(seconds=330)
"""The runner tries a renewed login itself 300 s after the refusal (`agent_runner.model.fallback`); the hub after it."""
RUNNER_FIRST = 2
"""The continuations of a chain the hub leaves to the runner: its own first one waits as the third."""
SHOWN = timedelta(seconds=60)
"""How long after `due_at` the task still names the continuation: the device takes it within this time."""
HINTED = timedelta(hours=1)
"""How long a due continuation its device has not handed is hinted; the device finds it with every listing after it."""
PAGE_LIMIT = 100
HISTORY_LIMIT = 2000
"""The newest transitions of a session a chain is read from: more than the longest chain of `refusals.BOUNDS` makes."""
_REASON_LIST = ", ".join(f"'{reason}'" for reason in REASONS)
_STOP_LIST = ", ".join(f"'{reason}'" for reason in sorted(MODEL_STOP_REASONS))
STOPPED_SQL = (
    f"SELECT t.id, t.state_reason FROM hub.task t WHERE t.state = 'idle' AND t.state_reason IN ({_REASON_LIST})"
    " AND t.state_reason = ANY(%s) AND t.id > %s ORDER BY t.id LIMIT %s"
)
"""One page of the tasks that stand still, from the partial index `task_model_stopped`, whose predicate it names."""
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
    "SELECT state, reason, received_at FROM hub.session_transition WHERE session_id = %s AND seq < %s"
    " ORDER BY seq DESC LIMIT %s"
)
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


def chain(connection: Connection, stop: Stop) -> tuple[datetime, int]:
    """When the refusals the stop ends began, and how many came before it: the stops back to the last turn that ended
    without one, that a person started, or that ran at least `refusals.WORKED` before it was refused."""
    first, before, ended = stop.at, 0, stop.at
    for state, reason, at in connection.execute(_HISTORY, (stop.session, stop.seq, HISTORY_LIMIT)):
        if state == "working":
            if reason in (None, prompts.TYPED_TURN) or ended - at >= refusals.WORKED:
                break
        elif state == "idle":
            if reason not in MODEL_STOP_REASONS:
                break
            first, before, ended = at, before + 1, at
    return first, before


def accesses(connection: Connection, sessions: Sequence[UUID]) -> dict[UUID, str]:
    """The access key (`limits.ACCESS_KEY`) of the current order of each of `sessions` that has one."""
    found = connection.execute(_ACCESSES, (list(sessions),)).fetchall()
    return {session: key for session, key in found if key is not None}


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
    found = [] if task is None or task.state != "idle" else stops(connection, [task_id], REASONS, now)
    if task is None or not found or not ready(connection, found[0], now):
        return None
    stop = found[0]
    first, before = chain(connection, stop)
    if stop.at - first >= BOUNDS[stop.reason]:
        wake = Wake(stop, EXHAUSTED, attempt=before + 1, first_at=first)
    else:
        start = due(stop, before, now, _limited_until(connection, stop.session, now))
        wake = Wake(stop, PLANNED, attempt=before + 1, first_at=first, due_at=start)
    if not write(connection, task, wake, now):
        return None
    if wake.due_at is not None:
        connection.execute(
            "UPDATE hub.session SET retry_wait_until = %s, retry_wait_at = %s WHERE id = %s",
            (wake.due_at + SHOWN, now, stop.session),
        )
    refresh_task(connection, task, now, HUB, effects)
    return wake.event


def _decide(context: Any, stop: Stop, now: datetime) -> str | None:
    """One stop, planned or given up; the task is locked only when there is something to decide. A failure is logged and
    stops no other task."""
    effects = Effects()
    try:
        with transaction(context.pool) as connection:
            step = plan(connection, stop.task, now, effects) if ready(connection, stop, now) else None
        effects.flush()
    except Exception:
        LOG.exception("model_wake task_id=%s failed", stop.task)
        return None
    return step


def _tell(context: Any, task_id: UUID, now: datetime) -> None:
    """Tell the person who can renew the login the task stands still for (`refused_login.tell`), also while the task's
    session waits for an access; a failure is logged and stops no other task."""
    try:
        with transaction(context.pool) as connection:
            stop = refused_login.stop_of(connection, task_id)
            waited = stop is not None and stop.at + LOGIN_GRACE <= now
            told = None if stop is None else refused_login.tell(connection, stop, now, waited=waited)
        publish_rows(told or [], context.pool)
    except Exception:
        LOG.exception("model_wake tell task_id=%s failed", task_id)


def tell_child(context: Any, session_id: UUID) -> None:
    """Tell the person who can renew the login the provider refused a subagent (`refused_login.tell`: once per login);
    nothing for a main session, whose task the attention record and `logins` cover."""
    now = context.clock()
    with transaction(context.pool) as connection:
        child = connection.execute("SELECT depth > 0 FROM hub.session WHERE id = %s", (session_id,)).fetchone()
        stop = refused_login.Stop(session_id, now)
        told = refused_login.tell(connection, stop, now, waited=False) if child is not None and child[0] else None
    publish_rows(told or [], context.pool)


def _page(context: Any, reasons: Sequence[str], after: UUID, now: datetime) -> tuple[UUID, list[str]]:
    """One page of the tasks that stand still after the task `after`: the last task read (`_FIRST` after the last page)
    and the steps written."""
    with transaction(context.pool) as connection:
        tasks = connection.execute(STOPPED_SQL, (list(reasons), after, PAGE_LIMIT)).fetchall()
        found = stops(connection, [row[0] for row in tasks], reasons, now) if tasks else []
    for task_id, reason in tasks:
        if reason == LOGIN:
            _tell(context, task_id, now)
    steps = [step for stop in found if (step := _decide(context, stop, now)) is not None]
    return (tasks[-1][0] if len(tasks) == PAGE_LIMIT else _FIRST), steps


_FIRST = UUID(int=0)


class _Cursor:
    """The last task of the job's newest full page in this process (as `agent_hub.sessions.model_retry.catch_up`)."""

    last: UUID = _FIRST


def run(context: Any) -> dict[str, int]:
    """The job: one page of the tasks that stand still, then a hint to every device with a continuation that is due;
    the number of steps written by step."""
    now = context.clock()
    _Cursor.last, steps = _page(context, TIMED, _Cursor.last, now)
    with transaction(context.pool) as connection:
        devices = [row[0] for row in connection.execute(_DUE, {"now": now, "since": now - HINTED}).fetchall()]
    effects = Effects()
    for device in devices:
        effects.hint(device, NOTICE_HINT, {})
    effects.flush()
    return _counted(steps)


def _counted(steps: list[str]) -> dict[str, int]:
    counted = {step: steps.count(step) for step in sorted(set(steps))}
    if counted:
        LOG.info("model_wake %s", " ".join(f"{step}={count}" for step, count in counted.items()))
    return counted


def logins(context: Any) -> dict[str, int]:
    """Every task that waits for a login, page by page; the number of steps written by step."""
    after, steps = _page(context, (LOGIN,), _FIRST, context.clock())
    while after != _FIRST:
        after, more = _page(context, (LOGIN,), after, context.clock())
        steps += more
    return _counted(steps)


def after_access(context: Any) -> None:
    """`logins` after an access was decided again."""
    logins(context)


def on_access(_name: str, _ids: Mapping[str, Any]) -> None:
    """`access.pending` (`agent_hub.models.signals`): after the worker decided the open rows (`pending.on_pending`)."""
    worker.queue(after_access)


def on_refused(_name: str, ids: Mapping[str, Any]) -> None:
    """`session.login_refused` (`agent_hub.sessions.transitions`): the turn of a session ended with a refused login."""
    session = UUID(str(ids["session_id"]))
    worker.queue(lambda context: tell_child(context, session))
