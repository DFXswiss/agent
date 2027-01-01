"""The end or the loss of a step wakes the task that waits for it, exactly once (ADR-4685).

A task rests while a step of it runs: an operation (a test run, a review, a subagent's request) or a subagent's turn.
The runner of the session tells it the end (`agent_runner.pings`), but it keeps that wake on its device and only for the
session that requested the step: once that session ended, moved or lost its device, nobody was told. The hub knows every
end, so it writes the durable ping of it (`hub.session_ping`, kinds `operation.finished` and `subagent.finished`), and
the device gets it with the section `pings` of its desired state, as it gets the ping of a whiteboard entry. The runner
stores it, wakes a resting main session for it and acknowledges the delivery with `ping.delivered`; every runner does.

**Who is told** (`operation_ended`, in the transaction that ends the operation). The newest main session of the open
task, for an operation a main session of the task requested:

- the session requested it itself and rests: the ping has the ID the runner gives its own (`ping_id`), so both are one
  ping and one wake;
- the session requested it itself and works: it sees the runner's own ping with its next tool call, so the hub asks
  nobody. It keeps the ping all the same (attempt 0, `_keep`): when the session rests or is lost before it saw it, the
  job wakes it, or the next main session takes it over. Only for an operation that ran longer than the session waits
  for it (`OWN_PING_AFTER`): the end of a shorter one is the answer of the tool call itself and makes no ping.
  When the hub ends the operation itself (`told` False: it expired, or its device failed), no runner tells anybody and
  the session is told also while it works;
- an earlier main session requested it: always. No runner tells the new session.

**A late real result** (`late`): the hub had ended the operation `expired`, and its runner reports the real end after
all (`agent_hub.outbox.handlers_operation`). The session is told once more, with an ID of its own, since the ID of the
first ping is used up on the device - unless that first ping is still open: whoever reads the operation for it reads the
real result.

An operation that asks a person, or whose end gives a session nothing to do (`QUIET`), wakes nobody, as at the runner.
Nothing here reads or needs a setting of the workgroup or a working mode of the task. A task a person put into the
mode whose own driver wakes it stays as it was: none of this acts for it (`derive.moded_sql`).

**A session that ended** cannot be told. Its ping waits (`next_at` `infinity`), and the next main session of the task
takes it over (`carry`, called for every new main session, whoever creates it).

**Delivery** (`wake_due`, the job `notifications.wake_steps`). The ping goes out with the hint `ping` right after the
commit, which is attempt 1. Only the device's `ping.delivered` proves that the session was told (KONZEPT E-106). A turn
the hub hears of proves nothing: a device that was away reports the beginning and the end of an old turn and the end of
the step in one batch, all received at once. The session journals the delivery in the turn that shows it, so the
acknowledgement reaches the hub before the end of that turn. Until then the job asks again: attempt 2 after 2 minutes,
attempt 3 after 10 more (`WAITS`). Meanwhile the resting task shows that wait with its cause and its beginning, the end
of the step (`step_ended_at`, however late the ping was written or taken over): `blocked/wake_pending`, or
`blocked/wake_unknown` while its device is away and nobody knows what its session does (`agent_hub.attention.derive`,
KONZEPT E-106); neither notifies anybody. Another 10 minutes later the hub gives up, stores the reason on the ping
(`gave_up_reason`) and the task shows `blocked/wake_undelivered` until it works again.
No attempt is counted while the session cannot be woken: it is on its way to a turn of its own, it holds its prompts on
purpose (credit, budget, model quota, `watchdog.HOLDS_SQL`; a continuation of a refused turn that is due goes first,
ADR-4686), or its device is offline - after `OFFLINE_LIMIT` the hub
gives up with `device_offline`. A ping the hub gave up stays in the desired state, so a device that comes back still
delivers it, and the next main session of the task takes it over like that of a session that ended. Everything is
stored, so a restart of the hub changes nothing.

**One faulty ping stops no other** (`_alone`). The job handles every ping in a savepoint of its own, as the coordinator
does its pull requests (`agent_hub.coordinator.failing`): a fault of one - an audit row the chain refuses, a statement
the database refuses - undoes and logs that ping alone, and the pass goes on. The fault counts as one of the ping's
attempts and the next one follows after its wait (`_failed`), so it is tried again at most `MAX_ATTEMPTS` times; then
the hub gives up and stores that without the audit row, which may be what fails - the log names the ping instead.

**The safety net for subagents** (`missed`). The runner tells a parent the end of its subagent's turn at once. Beside
that path the job looks for a subagent whose turn ended at least `MISSED_AFTER` ago while its parent rested, and of
which the parent was not told: it logs each as a defect of the event path (`MISSED_METRIC`) and writes the ping. It
reads a subagent once after each of its transitions, not in every pass: `hub.step_wake_cursor` keeps up to where it
looked, so a pass without a new transition reads nothing, and neither a restart nor an outage of any length loses an
end. Without that row (the first pass ever, or a restored hub) it looks back `MISSED_WINDOW`. A stop by the model
provider is no end of the turn, however long ago it was: the runner may still continue it. When the runner gives it up,
it ends the subagent's session, and that end is found like any other. The runner gives its own ping of such an end an ID
the hub cannot know; it recognizes the hub's ping as the same end and wakes the session once
(`agent_runner.pings.same_end`).

Every attempt writes the audit row `session.wake {step, step_id, cause, attempt, attempts}` and giving up the row
`session.wake_undelivered {step, step_id, reason, attempts}`.

Lock order: the callers of `operation_ended` and `carry` hold the audit lock; the job takes it first, waiting briefly
(`brief_audit_lock`), then the pings it reads (`SKIP LOCKED`), then the attention rows.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from functools import partial
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditHeld, AuditRow, append_audit, brief_audit_lock
from agent_hub.notifications.pings import hint_body
from agent_hub.sessions.derive import FINAL, WORKING, moded_sql
from agent_hub.sessions.effects import Effects
from agent_hub.whiteboards.projection import TASK

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.notifications")
OPERATION, SUBAGENT = "operation.finished", "subagent.finished"
KINDS = (OPERATION, SUBAGENT)
STEPS = {OPERATION: "operation", SUBAGENT: "subagent"}
"""The word of the audit detail for each kind."""
HINT = "ping"
ASK = frozenset(
    {
        "human.question",
        "human.approval",
        "person.request",
        "pull.note",
        "task.capture",
        "task.complete",
        "task.todo_add",
    }
)
"""Operations whose end wakes nobody at the runner: a person's answer comes as a prompt (`agent_runner.pings.note.ASK`,
a test compares them)."""
QUIET = frozenset({*ASK, "browser.close", "mac.release", "subagent.stop", "workvm.release"})
"""Operations nobody waits for: `ASK` and those that only give something back."""
MAX_ATTEMPTS = 3
WAITS = (timedelta(minutes=2), timedelta(minutes=10), timedelta(minutes=10))
"""How long the hub waits after attempt n (index n - 1) before it looks again."""
RESTS = ("idle", "suspended")
"""States of a main session that waits to be woken."""
SOON = timedelta(minutes=2)
"""When the job looks again at a session on its way to a turn or on an offline device."""
HELD = timedelta(minutes=10)
"""When the job looks again at a session that holds its prompts on purpose."""
OFFLINE_LIMIT = timedelta(hours=1)
OWN_PING_AFTER = timedelta(seconds=20)
"""An operation that ended at least this long after its request was still pending when the session's tool call returned,
so its runner tells the session the end with a ping of its own (`agent_runner.operations.pipeline.MCP_WAIT_S`, a test
compares them)."""
RESULT = "result"
"""The scope of the ping for a late real result (`operation_ended`, `late`)."""
UNDELIVERED, DEVICE_OFFLINE = "undelivered", "device_offline"
MISSED_AFTER = timedelta(minutes=3)
MISSED_WINDOW = timedelta(hours=1)
"""How far the safety net looks back while no row says where it looked last (`_missed_params`)."""
MISSED_METRIC = "agent_step_wake_missed_total"
"""The log metric of a subagent's turn end the event path did not tell the parent."""
LOOKED_SQL = "SELECT looked_at FROM hub.step_wake_cursor WHERE id = 1"
"""Up to which transition the safety net looked at the subagents."""
LOOK_SQL = (
    "INSERT INTO hub.step_wake_cursor (id, looked_at) VALUES (1, %s) ON CONFLICT (id) DO UPDATE"
    " SET looked_at = EXCLUDED.looked_at WHERE hub.step_wake_cursor.looked_at < EXCLUDED.looked_at"
)
"""Keep how far it looked, only ever forward: during a deployment two processes run the job."""
BATCH = 10
"""Pings per pass and transaction: every audited writer waits while the job holds the audit lock."""
ENDED, CARRIED, MISSED, AGAIN = "ended", "carried", "missed", "again"
"""The cause of an attempt: the step ended, a new main session took the ping over, the event path missed the end, or
the session was still not told."""


def ping_id(kind: str, ref: UUID, *scope: object) -> UUID:
    """The ID of the ping for `ref`: without `scope` the one the runner of the requesting session gives its own ping
    (`agent_runner.pings.send.stable_ping_id`, a test compares them), with it one of its own per scope. The same end
    always gives the same ID, so an event that arrives twice writes one ping."""
    name = ":".join([kind, *(str(part) for part in scope), str(ref)])
    digest = bytearray(hashlib.sha256(name.encode()).digest()[:16])
    digest[:6] = ref.bytes[:6]
    digest[6] = 0x70 | (digest[6] & 0x0F)
    digest[8] = 0x80 | (digest[8] & 0x3F)
    return UUID(bytes=bytes(digest))


_ASKER = (
    "SELECT o.type, o.session_id, m.id, m.state, m.device_id, o.org_id, o.wg_id, o.task_id, o.created_at,"
    " o.decided_at FROM hub.operation o"
    " JOIN hub.task t ON t.id = o.task_id AND t.state <> 'closed'"
    " JOIN hub.session s ON s.id = o.session_id AND s.depth = 0"
    " JOIN LATERAL (SELECT n.id, n.state, n.device_id FROM hub.session n WHERE n.task_id = o.task_id AND n.depth = 0"
    f" ORDER BY n.created_at DESC, n.id DESC LIMIT 1) m ON true WHERE o.id = %s AND NOT {moded_sql('o.task_id')}"
)
"""An operation a main session of an open task requested, with the task's newest main session; no row for a task whose
working mode has a driver of its own (module docstring)."""


def _audit(
    connection: Connection,
    scope: tuple[UUID, UUID, UUID],
    session: UUID,
    device: UUID | None,
    now: datetime,
    *,
    action: str = "session.wake",
    result: str = "ok",
    **detail: str | int,
) -> None:
    org, wg, task = scope
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="hub",
            action=action,
            result=result,
            org_id=org,
            wg_id=wg,
            task_id=task,
            session_id=session,
            device_id=device,
            target_kind="session",
            target_id=str(session),
            detail=detail,
        ),
    )


def _write(
    connection: Connection,
    ping: UUID,
    kind: str,
    ref: UUID,
    session: tuple[UUID, str, UUID | None],
    *,
    scope: tuple[UUID, UUID, UUID],
    now: datetime,
    effects: Effects,
    cause: str,
    ended: datetime | None = None,
) -> bool:
    """Store the ping of `ref` for the main session `(id, state, device)` and ask its device to deliver it (attempt 1;
    0 for a session that ended, whose ping waits for the next one); False when the ping exists already. `ended`: when
    the step ended, None for now."""
    session_id, state, device = session
    over = state in FINAL
    attempt = 0 if over else 1
    written = connection.execute(
        "INSERT INTO hub.session_ping (id, session_id, kind, level, ref, created_at, attempts, next_at, step_ended_at)"
        " VALUES (%s, %s, %s, NULL, %s, %s, %s, CASE WHEN %s THEN 'infinity'::timestamptz ELSE %s::timestamptz END, %s)"
        " ON CONFLICT (id) DO NOTHING RETURNING id",
        (ping, session_id, kind, str(ref), now, attempt, over, now + WAITS[0], ended or now),
    ).fetchone()
    if written is None:
        return False
    _audit(
        connection,
        scope,
        session_id,
        device,
        now,
        step=STEPS[kind],
        step_id=str(ref),
        cause=cause,
        attempt=attempt,
        attempts=MAX_ATTEMPTS,
    )
    if device is not None and not over:
        effects.hint(device, HINT, hint_body(TASK, *scope, ref))
    return True


def _keep(
    connection: Connection,
    ping: UUID,
    ref: UUID,
    session: UUID,
    now: datetime,
    *,
    kind: str = OPERATION,
    attempts: int = 0,
    ended: datetime | None = None,
) -> None:
    """Keep the ping of an operation whose end the runner tells its working session itself (module docstring, "Who is
    told"): attempt 0, asked of nobody and listed to no device (`pings.undelivered_read`), since the device has a ping
    with the same ID. The runner's `ping.delivered` marks it; until then the job looks at it. With `attempts` 1 the
    ping whose first attempt failed (`_keep_missed`). `ended` as for `_write`."""
    connection.execute(
        "INSERT INTO hub.session_ping (id, session_id, kind, level, ref, created_at, attempts, next_at, step_ended_at)"
        " VALUES (%s, %s, %s, NULL, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING",
        (ping, session, kind, str(ref), now, attempts, now + WAITS[0], ended or now),
    )


def _open(connection: Connection, ping: UUID) -> bool:
    """Whether the ping still wakes its session, or waits for the next one: nobody read the operation for it yet."""
    found = connection.execute(
        "SELECT 1 FROM hub.session_ping p WHERE p.id = %s AND p.delivered_at IS NULL AND p.next_at IS NOT NULL"
        " AND p.gave_up_at IS NULL",
        (ping,),
    ).fetchone()
    return found is not None


def operation_ended(
    connection: Connection,
    operation_id: UUID,
    now: datetime,
    effects: Effects,
    *,
    told: bool,
    at: datetime | None = None,
    late: bool = False,
) -> bool:
    """Tell the task that the operation ended (module docstring, "Who is told"); whether a wake was written. `told`:
    the runner of the requesting session reported the end (at `at` of its clock), so it tells that session itself while
    it works. `late`: it reported the real end of an operation the hub had ended `expired`. Called in the transaction
    that ends the operation, under the audit lock and before the task's attention record is refreshed."""
    row = connection.execute(_ASKER, (operation_id,)).fetchone()
    if row is None or row[0] in QUIET:
        return False
    asker, main, state, device = row[1:5]
    ping = ping_id(OPERATION, operation_id) if asker == main else ping_id(OPERATION, operation_id, main)
    if late:
        if _open(connection, ping):
            return False
        ping = ping_id(OPERATION, operation_id, RESULT, main)
    elif told and asker == main and state == WORKING:
        # by the clock of the device and by the hub's: another device may have executed it, whose clock differs, and a
        # report may reach the hub late
        requested, decided = row[8:10]
        if at is not None and min(at - requested, now - (decided or requested)) >= OWN_PING_AFTER:
            _keep(connection, ping, operation_id, main, now)
        return False
    return _write(
        connection,
        ping,
        OPERATION,
        operation_id,
        (main, state, device),
        scope=cast(tuple[UUID, UUID, UUID], tuple(row[5:8])),
        now=now,
        effects=effects,
        cause=ENDED,
    )


def carry(
    connection: Connection, scope: tuple[UUID, UUID, UUID], session_id: UUID, now: datetime, effects: Effects
) -> int:
    """Hand the pings of steps no earlier main session of the task was told of over to its new main session (module
    docstring, "A session that ended"), each with the time its step ended; how many. Called with the insert of the
    session, under the audit lock."""
    rows = connection.execute(
        "UPDATE hub.session_ping p SET next_at = NULL FROM hub.session s WHERE s.task_id = %s AND s.depth = 0"
        " AND s.id <> %s AND p.session_id = s.id AND p.delivered_at IS NULL AND p.next_at IS NOT NULL"
        f" AND NOT {moded_sql('s.task_id')} RETURNING p.kind, p.ref, COALESCE(p.step_ended_at, p.created_at)",
        (scope[2], session_id),
    ).fetchall()
    open_steps: dict[tuple[str, str], datetime] = {}
    for kind, ref, ended in rows:
        step = (str(kind), str(ref))
        open_steps[step] = min(ended, open_steps.get(step, ended))
    for (kind, ref), ended in sorted(open_steps.items()):
        # its device is chosen later: the ping goes out with the desired state of that device
        _write(
            connection,
            ping_id(kind, UUID(ref), session_id),
            kind,
            UUID(ref),
            (session_id, "requested", None),
            scope=scope,
            now=now,
            effects=effects,
            cause=CARRIED,
            ended=ended,
        )
    return len(open_steps)


_ONLINE = (
    "EXISTS (SELECT 1 FROM hub.device_presence v WHERE v.device_id = s.device_id AND v.disconnected_at IS NULL"
    " AND v.last_heartbeat_at > %(online)s)"
)
"""SQL over `hub.session s`: its device is online."""


def _holds() -> str:
    """`watchdog.HOLDS_SQL` with a named parameter, or the time of a continuation of a refused turn is still ahead:
    every other prompt of the platform waits behind it (`agent_runner.prompts.queue.continuation_due`, ADR-4686)."""
    from agent_hub.failover import watchdog  # noqa: PLC0415 - it ends sessions, which creates their next ones here

    held = watchdog.HOLDS_SQL.replace("%s", "%(holding)s")
    return f"({held} OR COALESCE(s.retry_wait_until > %(now)s, false))"


def _params(context: Any, now: datetime) -> dict[str, Any]:
    from agent_hub.failover import watchdog  # noqa: PLC0415 - as in `_holds`
    from agent_hub.scheduler import load  # noqa: PLC0415 - as in `_holds`

    return {
        "now": now,
        "batch": BATCH,
        "holding": list(watchdog.HOLDING_REASONS),
        "online": load.online_after(now, context.config.device_online_seconds),
    }


DUE_SQL = "SELECT id FROM hub.session_ping WHERE next_at <= %(now)s ORDER BY next_at, id LIMIT %(batch)s"
"""The pings the job looks at now (`session_ping_due`)."""


_STOPPED = (
    "c.state = 'stopped' AND (EXISTS (SELECT 1 FROM hub.child_prompt r JOIN hub.operation o ON o.id = r.operation_id"
    " WHERE r.session_id = c.id AND o.type = 'subagent.stop' AND r.accepted_at IS NOT NULL)"
    " OR EXISTS (SELECT 1 FROM hub.operation o"
    " JOIN hub.operation_transition b ON b.operation_id = o.id AND b.state = 'executing'"
    " JOIN hub.operation_transition f ON f.operation_id = o.id AND f.state = 'succeeded'"
    " JOIN hub.session_transition x ON x.session_id = c.id AND x.state = 'stopped' AND x.at BETWEEN b.at AND f.at"
    " WHERE o.session_id = s.id AND o.type = 'subagent.stop' AND o.state = 'succeeded'"
    " AND NOT EXISTS (SELECT 1 FROM hub.child_prompt r WHERE r.operation_id = o.id)"
    " AND NOT EXISTS (SELECT 1 FROM hub.session k JOIN hub.session_transition y ON y.session_id = k.id"
    " AND y.state = 'stopped' AND y.at BETWEEN b.at AND f.at WHERE k.parent_session_id = s.id AND k.id <> c.id)))"
)
"""SQL over the subagent `c` of the main session `s`: `s` stopped it itself. The hub does not read which subagent a stop
names (its parameters are sealed), so it is the one whose accepted stop the hub routed to another device, or else the
only one that ended, by the clock of their device, while a stop of `s` that succeeded was carried out there. A stop that
was refused or failed stopped nobody, and where several ended during one stop, none counts as stopped: one wake too many
costs a turn, one too few the task."""


def _missed_sql() -> str:
    """The subagents whose turn ended while their parent rested and of which the parent was not told (module docstring,
    "The safety net"): the end of the newest turn, as the runner tells it - an `idle` without a reason, neither a cut of
    the platform nor a stop by the model provider, or the end of a session that never got there: a stop the runner does
    not continue ends the session (`agent_runner.subagents.turns`), whatever its waits between the attempts are. Not a
    turn a person typed, a subagent the parent stopped itself (`_STOPPED`), or one the hub starts again elsewhere
    (`retry_of`). A parent that cannot be woken now is found too, since the subagent is read only once: `_step` waits
    for it. What came first, the end or a turn of the parent, says the hub's clock and, for reports of one batch, which
    the hub received at once, the clock of the device."""
    return (
        "SELECT c.id, e.at, s.id, s.state, s.device_id, t.org_id, t.wg_id, t.id FROM hub.session c"
        " JOIN hub.session s ON s.id = c.parent_session_id AND s.depth = 0 AND s.state IN ('idle', 'suspended')"
        f" JOIN hub.task t ON t.id = s.task_id AND t.state <> 'closed' AND NOT {moded_sql('t.id')}"
        " LEFT JOIN LATERAL (SELECT w.seq, w.reason FROM hub.session_transition w WHERE w.session_id = c.id"
        " AND w.state = 'working' ORDER BY w.seq DESC LIMIT 1) w ON true"
        " LEFT JOIN hub.session_transition n ON n.session_id = c.id AND n.seq = w.seq + 1"
        " LEFT JOIN LATERAL (SELECT f.received_at, f.at FROM hub.session_transition f WHERE f.session_id = c.id"
        " AND f.state IN ('stopped', 'failed') ORDER BY f.seq DESC LIMIT 1) f ON true"
        " CROSS JOIN LATERAL (SELECT CASE WHEN n.state = 'idle' AND n.reason IS NULL THEN n.received_at"
        " ELSE f.received_at END AS at, CASE WHEN n.state = 'idle' AND n.reason IS NULL THEN n.at ELSE f.at END"
        " AS said) e"
        " WHERE c.parent_session_id IS NOT NULL AND c.active_at > %(looked)s AND c.active_at <= %(to)s"
        " AND e.at > %(from)s AND e.at <= %(to)s AND w.reason IS DISTINCT FROM %(typed)s"
        " AND NOT EXISTS (SELECT 1 FROM hub.session x WHERE x.retry_of = c.id)"
        " AND NOT EXISTS (SELECT 1 FROM hub.session x WHERE x.task_id = s.task_id AND x.depth = 0"
        " AND (x.created_at, x.id) > (s.created_at, s.id))"
        " AND NOT EXISTS (SELECT 1 FROM hub.session_transition x WHERE x.session_id = s.id AND x.state = 'working'"
        " AND (x.received_at, x.at) >= (e.at, e.said))"
        # it rested when the turn ended: a turn that still ran then was told by its next tool call
        " AND NOT EXISTS (SELECT 1 FROM hub.session_transition x WHERE x.session_id = s.id AND x.state = 'idle'"
        " AND (x.received_at, x.at) > (e.at, e.said))"
        " AND NOT EXISTS (SELECT 1 FROM hub.session_ping p WHERE p.session_id = s.id AND p.kind = 'subagent.finished'"
        " AND p.ref = c.id::text AND p.created_at >= e.at)"
        f" AND NOT ({_STOPPED})"
        " ORDER BY c.active_at, c.id LIMIT %(batch)s"
    )


def _missed_params(connection: Connection, now: datetime) -> dict[str, Any]:
    """The parameters of `_missed_sql` for this pass: the subagents whose newest transition came after the last complete
    pass looked, however long ago that was, those of the last `MISSED_WINDOW` while no pass was complete. An end more
    than `MISSED_WINDOW` before a later transition of the same subagent was looked at before, unless the last pass was
    before it."""
    from agent_hub.sessions.prompts import TYPED_TURN  # noqa: PLC0415 - as in `_holds`

    start = now - MISSED_WINDOW
    row = connection.execute(LOOKED_SQL).fetchone()
    looked = start if row is None else row[0]
    return {
        "looked": looked,
        "from": min(start, looked),
        "to": now - MISSED_AFTER,
        "typed": TYPED_TURN,
        "batch": BATCH,
    }


def _alone(connection: Connection, ping: UUID, effects: Effects, action: Callable[[Effects], bool]) -> bool | None:
    """What `action` answers for the ping, run in a savepoint of its own (module docstring, "One faulty ping stops no
    other"); None when it failed: it is undone with its effects and logged. A row another transaction holds and a lost
    connection are no fault of the ping: they end the pass."""
    own = Effects()
    try:
        with connection.transaction():
            answer = action(own)
    except psycopg.errors.LockNotAvailable:
        raise
    except Exception as error:
        if connection.broken or connection.closed:
            raise
        LOG.error("step_wake_failed ping=%s reason=%s: undone alone", ping, type(error).__name__, exc_info=error)
        return None
    effects.extend(own)
    return answer


def _shown(connection: Connection, task: UUID, now: datetime, effects: Effects) -> bool:
    """Derive the attention record of the task again; whether it changed."""
    from agent_hub.attention import store as attention  # noqa: PLC0415 - the attention area reads sessions

    return attention.refresh(connection, task, now, effects)


def _tell_missed(connection: Connection, ping: UUID, row: tuple[Any, ...], now: datetime, effects: Effects) -> bool:
    """Write the ping of one row of `_missed_sql` and show the wait for the wake on its task."""
    child, ended, session, state, device, org, wg, task = row
    _write(
        connection,
        ping,
        SUBAGENT,
        child,
        (session, state, device),
        scope=(org, wg, task),
        now=now,
        effects=effects,
        cause=MISSED,
        ended=ended,
    )
    _shown(connection, task, now, effects)
    return True


def _keep_missed(connection: Connection, ping: UUID, row: tuple[Any, ...], now: datetime, _effects: Effects) -> bool:
    """Keep the ping `_tell_missed` failed for, without an audit row: that was its first attempt, and the job follows
    it like any other. The safety net reads a subagent only once, so nothing else would tell its end."""
    _keep(connection, ping, row[0], row[2], now, kind=SUBAGENT, attempts=1, ended=row[1])
    return True


def _missed(connection: Connection, params: dict[str, Any], now: datetime, effects: Effects) -> int:
    """Write the pings of the turn ends the event path lost (`_missed_sql`), each logged as a defect of that path, and
    show the wait for each wake on its task; how many devices were asked."""
    asked = 0
    for row in connection.execute(_missed_sql(), params).fetchall():
        child, ended_at, session = row[:3]
        LOG.warning(
            "metric %s session=%s subagent=%s: the event path did not tell the end of its turn",
            MISSED_METRIC,
            session,
            child,
        )
        ping = ping_id(SUBAGENT, child, "hub", session, ended_at.isoformat())
        if _alone(connection, ping, effects, partial(_tell_missed, connection, ping, row, now)):
            asked += 1
        else:
            _alone(connection, ping, effects, partial(_keep_missed, connection, ping, row, now))
            _alone(connection, ping, effects, partial(_shown, connection, row[7], now))
    return asked


def _look_again(connection: Connection, ping: UUID, at: datetime | None) -> None:
    connection.execute("UPDATE hub.session_ping SET next_at = %s WHERE id = %s", (at, ping))


def _stop_asking(connection: Connection, ping: UUID, reason: str, now: datetime) -> None:
    """Never due again here; the task's next main session takes the ping over (`carry`)."""
    connection.execute(
        "UPDATE hub.session_ping SET next_at = 'infinity', gave_up_at = %s, gave_up_reason = %s WHERE id = %s",
        (now, reason, ping),
    )


def _give_up(connection: Connection, row: tuple[Any, ...], reason: str, now: datetime, effects: Effects) -> None:
    """Stop asking for the ping of the `_step` row, keep why and show it on the task."""
    from agent_hub.attention import store as attention  # noqa: PLC0415 - the attention area reads sessions

    ping, session, kind, ref, _created, attempts = row[:6]
    device, org, wg, task = row[7:11]
    _stop_asking(connection, ping, reason, now)
    _audit(
        connection,
        (org, wg, task),
        session,
        device,
        now,
        action="session.wake_undelivered",
        result="failed",
        step=STEPS[kind],
        step_id=ref,
        reason=reason,
        attempts=attempts,
    )
    LOG.warning("step_wake_undelivered session=%s kind=%s ref=%s reason=%s", session, kind, ref, reason)
    attention.refresh(connection, task, now, effects)


def _step(connection: Connection, row: tuple[Any, ...], now: datetime, effects: Effects) -> bool:
    """One due ping (module docstring, "Delivery"); whether its device was asked. The hour of an offline device counts
    from the ping, or from the rest of a session that still worked then."""
    from agent_hub.attention import store as attention  # noqa: PLC0415 - the attention area reads sessions

    ping, session, kind, ref, created, attempts, state, device, org, wg, task, closed, held, online, active = row
    if closed:  # the task is over, or its working mode wakes it from now on: this wait is over
        _look_again(connection, ping, None)
        attention.refresh(connection, task, now, effects)
    elif state in FINAL:
        connection.execute("UPDATE hub.session_ping SET next_at = 'infinity' WHERE id = %s", (ping,))
    elif held:
        _look_again(connection, ping, now + HELD)
    elif state not in RESTS:
        _look_again(connection, ping, now + SOON)
    elif not online:
        if now - max(created, active) >= OFFLINE_LIMIT:
            _give_up(connection, row, DEVICE_OFFLINE, now, effects)
        else:
            _look_again(connection, ping, now + SOON)
    elif attempts >= MAX_ATTEMPTS:
        _give_up(connection, row, UNDELIVERED, now, effects)
    else:
        attempt = attempts + 1
        connection.execute(
            "UPDATE hub.session_ping SET attempts = %s, next_at = %s WHERE id = %s",
            (attempt, now + WAITS[attempt - 1], ping),
        )
        _audit(
            connection,
            (org, wg, task),
            session,
            device,
            now,
            step=STEPS[kind],
            step_id=ref,
            cause=AGAIN if attempts else ENDED,  # attempt 0: until now its own runner was to tell it (`_keep`)
            attempt=attempt,
            attempts=MAX_ATTEMPTS,
        )
        effects.hint(device, HINT, hint_body(TASK, org, wg, task, UUID(ref)))
        return True
    return False


def _failed(connection: Connection, row: tuple[Any, ...], now: datetime, _effects: Effects) -> bool:
    """Count the fault of the ping of the `_step` row as an attempt, or give up when none is left; whether it gave up.
    One statement without an audit row, since that may be what failed (module docstring, "One faulty ping")."""
    ping, attempts = row[0], row[5]
    if attempts >= MAX_ATTEMPTS:
        _stop_asking(connection, ping, UNDELIVERED, now)
        return True
    connection.execute(
        "UPDATE hub.session_ping SET attempts = %s, next_at = %s WHERE id = %s",
        (attempts + 1, now + WAITS[attempts], ping),
    )
    return False


def _look(connection: Connection, row: tuple[Any, ...], now: datetime, effects: Effects) -> bool:
    """`_step` for one due ping, whose fault stops no other; whether its device was asked."""
    ping, session, kind, ref = row[:4]
    asked = _alone(connection, ping, effects, partial(_step, connection, row, now))
    if asked is None and _alone(connection, ping, effects, partial(_failed, connection, row, now)):
        LOG.error("step_wake_undelivered session=%s kind=%s ref=%s: given up without an audit row", session, kind, ref)
        _alone(connection, ping, effects, partial(_shown, connection, row[10], now))
    return bool(asked)


def _pass(context: Any, now: datetime, params: dict[str, Any], missed: dict[str, Any] | None, effects: Effects) -> int:
    """One pass under the audit lock; `missed`: the parameters of `_missed_sql` when the search without a lock found a
    turn end nobody told, else None."""
    asked = 0
    with context.pool.connection() as connection, connection.transaction():
        brief_audit_lock(connection)
        rows = connection.execute(
            "SELECT p.id, p.session_id, p.kind, p.ref, p.created_at, p.attempts, s.state, s.device_id, t.org_id,"
            f" t.wg_id, t.id, t.state = 'closed' OR {moded_sql('t.id')}, {_holds()}, {_ONLINE},"
            " s.active_at FROM hub.session_ping p"
            " JOIN hub.session s ON s.id = p.session_id JOIN hub.task t ON t.id = s.task_id"
            f" WHERE p.id IN ({DUE_SQL}) AND p.next_at <= %(now)s ORDER BY p.next_at, p.id FOR UPDATE OF p SKIP LOCKED",
            params,
        ).fetchall()
        for row in rows:
            asked += _look(connection, row, now, effects)
        if missed is not None:
            asked += _missed(connection, missed, now, effects)
    return asked


def wake_due(context: Any) -> int:
    """The job `notifications.wake_steps` (module docstring); how many wakes it asked for. It searches without a lock
    and takes the audit lock only when it found something; while another transaction holds that lock or a row it needs,
    the pass ends and the next one goes on, from where the last complete one looked."""
    now = context.clock()
    params = _params(context, now)
    with context.pool.connection() as connection:
        missed = _missed_params(connection, now)
        due = connection.execute(DUE_SQL, params).fetchone()
        found = len(connection.execute(_missed_sql(), missed).fetchall())
    asked = 0
    if due is not None or found:
        effects = Effects()
        try:
            asked = _pass(context, now, params, missed if found else None, effects)
        except (AuditHeld, psycopg.errors.LockNotAvailable):
            return 0
        effects.flush()
    if found < BATCH:  # a full batch: the next pass looks at the rest
        with context.pool.connection() as connection:
            connection.execute(LOOK_SQL, (missed["to"],))
    return asked
