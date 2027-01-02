"""The hub ends a subagent whose job is done (ADR-4700 point 5 and its amendment PR-5811; 05-runner.md section 13).

A subagent gets a job, does it and answers with the last message of its turn. Before this job it then rested until its
parent stopped it, its parent ended or its task closed, and most parents never stop one: the subagents of a task sat
idle for hours, each counted for the live sessions of its task (`agent_hub.operations.placement`), and the runtime limit
of their unit ended them as failed. The hub knows when a turn ended, so it ends the subagent itself: it moves it to
`stopping` with the reason `REASON`, as `subagent.stop` and a person's stop do, and the subagent's device stops it
(`session.control`, and the reconcile of every runner for a child the hub lists as `stopping`). Its answer, its history
and its records stay. A further job goes to a new subagent.

**Finished** is a subagent (`depth` > 0) of which all of this holds (`finished`, one statement for the subagents of a
pass):

- it rests (`idle` or `suspended`), and the turn it worked last ended regularly at least `DELIVERY_BOUND` ago: the
  transition after its newest `working` one is an `idle` without a reason. A turn the model provider refused and the
  platform continues later (ADR-4686), and one a pause of the platform cut, end with a reason and are no end of the job;
- nothing is about to give it work (`agent_hub.operations.resting._KEPT`): no continuation of a refused turn is due or
  waits, no credit or model pause cut its turn, its device did not fail within a turn, no instruction routed to it is
  open, and no instruction it gave a subagent of its own runs;
- its parent has no `subagent.instruct` that is open or succeeded within `DELIVERY_BOUND`: which subagent an
  instruction names lies in its sealed parameters, so each subagent of that parent may be the one, and its next turn may
  not have begun yet. One that was refused, failed or expired gives nobody work and keeps none. A guest that took one
  the runner had given up begins its turn on it, and a subagent that works is not finished;
- no operation of it is `accepted` or `executing` (a test run, a question to a person, an approval) or ended within
  `DELIVERY_BOUND`: its runner wakes it with that end, and the turn for it may not have begun yet. Its device reported
  no running job of it (`hub.child_jobs`), and no work VM of it was sampled with a job running within `DELIVERY_BOUND`
  (`hub.workvm_assignment`). Any device that may read the workgroup can send a sample of the session, so only one of its
  own device counts, or of a device on which the hub placed a test run or a work VM of it: no other device can keep it;
- no browser of it is open, which a person may be using: no browser VM of it was sampled within `DELIVERY_BOUND` by
  such a device, and the hub placed none on another device that has not ended (`hub.work_placement`, scope `browser`;
  the samples of a placed one do not say that it is a browser). A browser nobody uses is closed by its runner;
- no subagent of its own lives, and none ended within `DELIVERY_BOUND`, whose end its runner wakes it with as well;
- no ping of its turn end that the hub itself wrote for its parent is undelivered (`hub.session_ping`, the safety net
  of ADR-4685). The runner tells a parent the end of a subagent's turn on the device, and the hub gets no receipt of
  that: for it `DELIVERY_BOUND` since the turn end stands, as it did for the review subagents before;
- no person's terminal is open at it: the hub relays every terminal tunnel and audits its beginning and its end
  (`terminal.connect` with the session, `terminal.close`, both with the request as target), so a beginning within the
  life of its request (`TERMINAL`) without a later end of the same request is an open terminal. A tunnel whose hub
  process died without the closing row keeps its subagent for that time;
- its parent neither ended nor is ending: the children of such a parent end with it
  (`agent_hub.sessions.transitions`);
- its device is online by the hub's own window (`device_online_seconds`), so the stop reaches it.

There is no difference between kinds of subagents: its rights profile, or that it has none, decides nothing here. Work
a subagent did not save ends with it. The agent saves its work itself, by committing and pushing it before its turn
ends, and its texts say so; the hub stores no copies of code (KONZEPT E-67). KONZEPT E-112 changes that with a later
step, which is not built.

**The events** (KONZEPT E-105). Whoever stores the end of something that keeps a subagent signals it after the commit,
and `agent_hub.sessions.signals` notes which subagents to look at, and when (`agent_hub.sessions.due`):

| Event, and the one place that stores it | Looked at |
|---|---|
| the turn of the subagent ended (`agent_hub.sessions.transitions.record_all`) | it, after `DELIVERY_BOUND` |
| it came to rest otherwise, as by a pause or after a resume (there) | it, at once |
| a subagent of its own ended (there) | it, after `DELIVERY_BOUND` |
| an operation of it ended (`operation.finished`) | it, after `DELIVERY_BOUND` |
| an instruction of its parent succeeded (`operation.finished`) | the parent's subagents, after `DELIVERY_BOUND` |
| an instruction of its parent failed or expired (`operation.finished`) | the parent's subagents, at once |
| its device reported the end of its jobs (`agent_hub.operations.remote.jobs`) | it, at once |
| its parent was told its end (`agent_hub.notifications.steps.told`, `_settle`) | it, at once |
| a terminal tunnel to it was closed (`agent_hub.terminal.routes`) | it, at once |
| its device came online (`device.presence`) | the subagents on the device, at once |
| the failure of its device within a turn is over (`agent_hub.failover.sweep.resume`) | it, at once |

An instruction the hub refuses needs none: its registration writes `received` and the decision in one transaction, so
no pass sees it open. `resume` runs after its device came online and is the later of the two.

Four ends have no such place, and the walk below finds them:

- a job in a work VM is known from the samples of its device alone (`hub.workvm_assignment`), and a sample that says so
  no longer, or no sample at all, is no event of its end;
- an open browser is known from the same samples, or from its placement, whose end no event names;
- a tunnel whose hub process died writes no closing row; the life of its request runs out instead;
- a heartbeat that comes after the online window, but before the hub counted the connection as ended
  (`agent_hub.stream.presence.expire`), is stored without reading the time before it, so nothing says that the device
  is online again.

**The job** `sessions.end_finished` is woken by these events (`run`). A pass takes the notes that are due and judges at
most `BATCH` subagents of them (`_end_noted`); what is left, and the next time a note falls due, is the next pass. A
bound that runs out is thereby found within a moment, without a pass that looks for it.

Beside that, at most once in `INTERVAL_SECONDS`, a pass walks on through the resting subagents (`end_finished`), as the
safety net for an event that was lost: the next `BATCH` in the order of their IDs from where the walk before stopped
(`_RESTING`, the partial index `session_child_rested`; the cursor lives in the process, and after the last one it
begins again). A subagent the walk ends that no note named is a defect of the event path, unless one of the four ends
above released it, and the next pass logs it (`_judge_walk`; a pass later, because an event may be stored a moment
before it is noted). The notes live in the memory of one process, so those of before its start are lost, and another
process that runs beside it in a rollout has its own: what the walk ends before it went round once, to the end, from
`DELIVERY_BOUND` after the start on is no defect; a page it repeats after a held lock is no round. Nor is
what it ends after notes were dropped at their bound (`due.NOTES_MAX`), until it went round once since: an event may
have named that subagent, and the log says so.

Both judge their subagents in one statement (`_FINISHED`) and end each finished one in a transaction of its own
(`_end`): the global audit lock first, waited for briefly (`agent_hub.audit.chain.brief_audit_lock`), then the task's
row and the subagent's, then the judgement once more under these locks, so an instruction that arrived in between keeps
the subagent. While another transaction holds a lock longer, the pass ends and the next one reads the same subagents
again. A failure of one subagent is logged, stops no other and is tried again after `INTERVAL_SECONDS`. Several hub
processes may run passes at the same time: the second one finds the subagent `stopping`.

**An instruction that meets the end** (`refuse_instruct`). The runner hands an instruction over by the state its device
knows, and it learns of the end a moment after the hub committed it: the instruction could reach a guest that is about
to be stopped, and be answered as succeeded. The registration of an instruction and the end of a subagent both hold the
global audit lock, so one comes first. An instruction registered first keeps the subagent (`_INSTRUCTED`). One that
comes after the end is not registered as long as the device may not know of it: `503 unavailable` with `Retry-After`,
and the runner sends the registration again. By then its device knows, and the runner refuses an instruction to that
subagent itself (`not_found`), while one to another subagent goes on.

The end itself reaches the user at once: the transition publishes the `session` frame and the task's derived state with
its commit.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any, NamedTuple
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditHeld, brief_audit_lock
from agent_hub.capacity.marks import DELIVERY_WINDOW
from agent_hub.db.pool import transaction
from agent_hub.errors import busy
from agent_hub.jobs import next_pass
from agent_hub.operations import resting
from agent_hub.operations.remote import CONTROL_HINT, INSTRUCT
from agent_hub.scheduler import load
from agent_hub.sessions import due
from agent_hub.sessions.derive import STOPPING
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, lock_task
from agent_hub.sessions.transitions import allowed, lock_session, record
from agent_hub.supervision.rules import DELIVERY_BOUND

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.sessions")
JOB = "sessions.end_finished"
INTERVAL_SECONDS = 30.0
"""The distance of two walks of the safety net (module docstring)."""
SPACING_SECONDS = 0.5
"""The least distance of the beginnings of two passes, however many events wake the job."""
HELD_SECONDS = 1.0
"""When a pass that met a held lock is repeated."""
BATCH = 20
"""Subagents per pass: of the notes that are due, and once more of the walk."""
REASON = "job_done"
"""The reason of the `stopping` transition and of its audit row `session.stopping`
(`contracts/common.json#/$defs/session_end_reason`)."""
TERMINAL = "terminal.attach"
"""The kind of request a terminal tunnel belongs to: the tunnel lives at most as long as it
(`agent_hub.requests.store.TTL_BY_KIND`), so an older beginning is no open terminal."""
_FIRST = due.FIRST
_RESTING = (
    "SELECT s.id FROM hub.session s WHERE s.depth > 0 AND s.state IN ('idle', 'suspended') AND s.id > %(after)s"
    " ORDER BY s.id LIMIT %(batch)s"
)
"""The next resting subagents after the cursor (`session_child_rested`, whose predicate these literals are)."""
_NOTED = {
    due.SESSION: (
        "SELECT s.id FROM hub.session s WHERE s.id = %(key)s AND s.depth > 0 AND s.state IN ('idle', 'suspended')"
        " AND s.id > %(after)s LIMIT %(batch)s"
    ),
    due.CHILDREN: (
        "SELECT c.id FROM hub.session c WHERE c.parent_session_id = %(key)s AND c.state IN ('idle', 'suspended')"
        " AND c.id > %(after)s ORDER BY c.id LIMIT %(batch)s"
    ),
    due.DEVICE: (
        "SELECT s.id FROM hub.session s WHERE s.device_id = %(key)s AND s.depth > 0"
        " AND s.state IN ('idle', 'suspended') AND s.state NOT IN ('stopped', 'failed') AND s.id > %(after)s"
        " ORDER BY s.id LIMIT %(batch)s"
    ),
}
"""The resting subagents a note names (`agent_hub.sessions.due`), after the last one of it a pass judged: a subagent by
`session_pkey`, those of a session by `session_parent`, those of a device by the sessions of it that have not ended
(`session_device_open`, whose predicate the third literal condition is) or by `session_child_rested`."""
_TURN_ENDED = (
    "COALESCE((SELECT n.state = 'idle' AND n.reason IS NULL AND n.received_at <= %(rested)s"
    " FROM hub.session_transition w LEFT JOIN hub.session_transition n ON n.session_id = w.session_id"
    " AND n.seq = w.seq + 1 WHERE w.session_id = s.id AND w.state = 'working' ORDER BY w.seq DESC LIMIT 1), false)"
)
"""SQL over `hub.session s`: it worked, and its newest turn ended regularly at least `DELIVERY_BOUND` ago, by the time
the hub heard of it. One lookup of `session_transition_pkey` from the newest transition back to the newest `working`
one, which is near the end for a session that rests."""
_INSTRUCTED = (
    "EXISTS (SELECT 1 FROM hub.operation o WHERE o.session_id = s.parent_session_id"
    f" AND o.type = '{INSTRUCT}' AND (o.state IN ('received', 'accepted', 'executing')"
    " OR (o.state = 'succeeded' AND o.finished_at > %(rested)s)) OFFSET 0)"
)
"""SQL over `hub.session s`: its parent instructs a subagent, or did with success within `DELIVERY_BOUND`
(`operation_instruct`, which holds the instructions alone with the columns asked for). One that ended `failed`,
`expired`, `rejected`, `denied` or `duplicate` keeps nobody (module docstring)."""
_OPERATES = (
    "(EXISTS (SELECT 1 FROM hub.operation o WHERE o.task_id = s.task_id AND o.session_id = s.id"
    " AND o.state IN ('accepted', 'executing') OFFSET 0)"
    " OR EXISTS (SELECT 1 FROM hub.operation e WHERE e.session_id = s.id AND e.finished_at > %(rested)s OFFSET 0))"
)
"""SQL over `hub.session s`: an operation of it has not ended (`operation_task_running`, whose predicate these literals
are) or ended within `DELIVERY_BOUND` (`operation_session_finished`). One that is only `received` is decided or expired
within minutes and belongs to a turn that still runs."""
_PLACED = " OR ".join(
    f"(SELECT p.session_id = a.session_id AND p.target = a.device_id FROM hub.{table} p"
    " WHERE (p.session_id, p.target) >= (a.session_id, a.device_id) ORDER BY p.session_id, p.target LIMIT 1)"
    for table in ("run_placement", "work_placement")
)
"""SQL over `hub.workvm_assignment a`: the hub placed a test run or a work VM of the session on the device of the
sample. The first entry from the pair on is the pair itself when there is one: one entry of
`run_placement_session_target` and one of `work_placement_session`, as in `_PLACED` of
`agent_hub.outbox.handlers_metrics`."""
_VM_USED = (
    "(EXISTS (SELECT 1 FROM hub.workvm_assignment a WHERE a.session_id = s.id AND (a.executing OR a.role = 'browser')"
    f" AND a.ts > %(rested)s AND (a.device_id = s.device_id OR {_PLACED}) OFFSET 0)"
    " OR EXISTS (SELECT 1 FROM hub.work_placement b WHERE b.session_id = s.id AND b.scope = 'browser'"
    " AND b.state IN ('placed', 'accepted', 'running') OFFSET 0))"
)
"""SQL over `hub.session s`: the newest sample of one of its work VMs names a job that runs in it, or is of an open
browser, and is of the last `DELIVERY_BOUND` and of a device the hub knows to hold VMs of the session
(`workvm_assignment_in_use`, whose predicate the literal condition is); or the hub placed a browser of it on another
device that has not ended (`work_placement_session`). The row of a VM that went keeps its last value and is never
sampled again, so an old one says nothing."""
_HAS_CHILD = (
    "EXISTS (SELECT 1 FROM hub.session c WHERE c.parent_session_id = s.id"
    " AND (c.state NOT IN ('stopped', 'failed') OR c.ended_at > %(rested)s) OFFSET 0)"
)
"""SQL over `hub.session s`: a subagent of its own has not ended, or did within `DELIVERY_BOUND` (`session_parent`)."""
_UNTOLD = (
    "EXISTS (SELECT 1 FROM hub.session_ping g WHERE g.ref = s.id::text AND g.kind = 'subagent.finished'"
    " AND g.delivered_at IS NULL OFFSET 0)"
)
"""SQL over `hub.session s`: a ping of its end that the hub wrote is undelivered (`session_ping_ref_undelivered`)."""
_ATTACHED = (
    "EXISTS (SELECT 1 FROM hub.audit a WHERE a.action = 'terminal.connect' AND a.detail ->> 'session_id' = s.id::text"
    " AND a.at > %(attached)s AND NOT EXISTS (SELECT 1 FROM hub.audit z WHERE z.action = 'terminal.close'"
    " AND z.target_id = a.target_id AND z.seq > a.seq OFFSET 0) OFFSET 0)"
)
"""SQL over `hub.session s`: a terminal tunnel to it began within the life of its request (`TERMINAL`) and has no
later end (module docstring; `audit_terminal_connect`, `audit_terminal_close`)."""
_FINISHED = (
    "SELECT s.id, s.task_id, s.parent_session_id, s.device_id FROM hub.session s"
    " JOIN hub.session p ON p.id = s.parent_session_id AND p.state NOT IN ('stopping', 'stopped', 'failed')"
    " JOIN hub.device_presence v ON v.device_id = s.device_id AND v.disconnected_at IS NULL"
    " AND v.last_heartbeat_at > %(online)s"
    " WHERE s.id = ANY(%(ids)s::uuid[]) AND s.depth > 0 AND s.state IN ('idle', 'suspended')"
    f" AND {_TURN_ENDED} AND NOT {resting._KEPT} AND NOT {resting._JOBS}"
    f" AND NOT {_INSTRUCTED} AND NOT {_OPERATES} AND NOT {_VM_USED} AND NOT {_HAS_CHILD} AND NOT {_UNTOLD}"
    f" AND NOT {_ATTACHED} ORDER BY s.id"
)
"""The finished ones among some subagents (`Finished`; module docstring). Every question is a subquery the
planner cannot turn into a join (`OFFSET 0`, a scalar subquery, or an `OR` of them), so each is one probe of its index
per subagent asked for, whatever the planner guesses for the tables."""
_ENDING = (
    "SELECT EXISTS (SELECT 1 FROM hub.session c WHERE c.parent_session_id = %(parent)s AND c.state = 'stopping'"
    f" AND c.state_reason = '{REASON}' AND c.active_at > %(since)s)"
)
"""Whether this job ended a subagent of the session a moment ago and the subagent has not reported `stopped`
(`session_parent`; `hub.session.active_at` is the hub time of its newest transition)."""


class Finished(NamedTuple):
    """A subagent whose job is done."""

    id: UUID
    task_id: UUID
    parent_id: UUID
    device_id: UUID


class _Cursor:
    """The last subagent of the newest complete walk of this process."""

    last: UUID = _FIRST


class _Walk:
    """The walks of this process (module docstring, "The job")."""

    began: datetime | None = None
    """When the first pass ran."""
    at: float | None = None
    """When the newest walk began, by the process's clock."""
    rounds: int = 0
    """How many rounds that began `DELIVERY_BOUND` or more after `began` went through all resting subagents to the end.
    The first of them still ends what the notes of an earlier process would have named."""
    round_at: datetime | None = None
    """When the round that goes on began; None between two rounds."""
    ended: tuple[tuple[Finished, bool, bool], ...] = ()
    """What the newest walk ended, each with whether an event of this process must have named it, and whether notes were
    dropped that may have named it (`due.Due.dropped`)."""


def refuse_instruct(connection: Connection, parent: UUID, now: datetime) -> None:
    """`503 unavailable` with `Retry-After` for a new instruction of `parent` while this job ended a subagent of it and
    the subagent's device may not know yet: until it reports `stopped`, at most `DELIVERY_WINDOW`, which covers the
    device's reconcile after a lost hint. The caller holds the audit lock (module docstring, "An instruction that meets
    the end")."""
    values = {"parent": parent, "since": now - timedelta(seconds=DELIVERY_WINDOW)}
    found = connection.execute(_ENDING, values).fetchone()
    if found is not None and found[0]:
        raise busy()


def finished(connection: Connection, subagents: Sequence[UUID], now: datetime, online_seconds: int) -> list[Finished]:
    """Those of the `subagents` whose job is done (module docstring), read without a lock; `online_seconds` is the
    hub's online window of a device."""
    from agent_hub.requests.store import TTL_BY_KIND  # noqa: PLC0415 - the requests area imports many others

    values = {
        "ids": list(subagents),
        "online": load.online_after(now, online_seconds),
        "rested": now - DELIVERY_BOUND,
        "attached": now - TTL_BY_KIND[TERMINAL],
    }
    return [Finished(*row) for row in connection.execute(_FINISHED, values).fetchall()]


def _end(context: Any, subagent: UUID, task_id: UUID, now: datetime) -> bool:
    """End one finished subagent in a transaction of its own (module docstring, "The job"); whether this pass did it.
    `AuditHeld` and `psycopg.errors.LockNotAvailable` leave it while another transaction holds a lock longer than
    `brief_audit_lock` bounds."""
    effects = Effects()
    with transaction(context.pool) as connection:
        brief_audit_lock(connection)
        task = lock_task(connection, task_id)
        session = lock_session(connection, subagent)
        if task is None or session is None or session.device_id is None or not allowed(session, STOPPING):
            return False
        if not finished(connection, [subagent], now, context.config.device_online_seconds):
            return False  # it was instructed, works again or ended meanwhile
        record(connection, task, session, STOPPING, REASON, at=now, received_at=now, actor=HUB, effects=effects)
        effects.hint(session.device_id, CONTROL_HINT, {"session_id": str(session.id), "action": "stop"})
    effects.flush()
    return True


def _end_each(context: Any, found: Sequence[Finished], now: datetime) -> tuple[list[Finished], bool]:
    """End each of `found`: those this pass ended, and whether it stopped at a lock another transaction holds."""
    ended = []
    for each in found:
        try:
            if _end(context, each.id, each.task_id, now):
                ended.append(each)
        except (AuditHeld, psycopg.errors.LockNotAvailable):
            return ended, True
        except Exception as error:
            LOG.error("end_finished.failed session=%s error=%s", each.id, type(error).__name__, exc_info=error)
            due.DUE.note((due.SESSION, each.id), now + timedelta(seconds=INTERVAL_SECONDS))
    return ended, False


def _end_noted(context: Any) -> tuple[int, bool]:
    """End the finished ones of the next `BATCH` subagents whose notes are due (module docstring, "The job"): how many,
    and whether a held lock stopped it. At most `BATCH` notes are taken, each read by one statement."""
    now = context.clock()
    online = context.config.device_online_seconds
    subagents: dict[UUID, None] = {}
    with context.pool.connection() as connection:
        for _ in range(BATCH):
            room = BATCH - len(subagents)
            taken = due.DUE.take(now) if room else None
            if taken is None:
                break
            (kind, key), after = taken
            rows = connection.execute(_NOTED[kind], {"key": key, "after": after, "batch": room}).fetchall()
            subagents.update(dict.fromkeys(row[0] for row in rows))
            if len(rows) == room:
                due.DUE.back((kind, key), now, rows[-1][0])
        found = finished(connection, list(subagents), now, online) if subagents else []
    ended, held = _end_each(context, found, now)
    if held:
        done = {each.id for each in ended}
        for each in found:
            if each.id not in done:
                due.DUE.back((due.SESSION, each.id), now)
    return len(ended), held


def end_finished(context: Any) -> int:
    """One walk of the safety net (module docstring, "The job"); how many subagents it ended."""
    now = context.clock()
    online = context.config.device_online_seconds
    began = _Walk.round_at = _Walk.round_at or now
    with context.pool.connection() as connection:
        rows = connection.execute(_RESTING, {"after": _Cursor.last, "batch": BATCH}).fetchall()
        resting_now = [row[0] for row in rows]
        found = finished(connection, resting_now, now, online) if resting_now else []
    ended, held = _end_each(context, found, now)
    _Walk.ended += tuple((each, _Walk.rounds > 0, due.DUE.dropped()) for each in ended)
    if not held:  # else the cursor stays: the next walk reads these subagents again
        _Cursor.last = resting_now[-1] if len(resting_now) == BATCH else _FIRST
        if _Cursor.last == _FIRST:  # the round is complete
            if _Walk.began is not None and began >= _Walk.began + DELIVERY_BOUND:
                _Walk.rounds += 1
            _Walk.round_at = None
            due.DUE.settled(began)
    return len(ended)


def _judge_walk() -> None:
    """Log what the walk before ended and no event named (module docstring, "The job"). A note that names it still waits
    here: only a pass takes notes, and none ran since."""
    ended, _Walk.ended = _Walk.ended, ()
    for each, expected, dropped in ended:
        if due.DUE.holds((due.SESSION, each.id), (due.CHILDREN, each.parent_id), (due.DEVICE, each.device_id)):
            continue
        if expected and dropped:
            LOG.warning(
                "end_finished.overflow session=%s: the safety net ended a finished subagent after some of more than %s"
                " notes were dropped; an event may have announced it",
                each.id,
                due.NOTES_MAX,
            )
        elif expected:
            LOG.warning(
                "end_finished.unannounced session=%s: the safety net ended a finished subagent that no event announced;"
                " this is a defect of the event path unless one of the ends without an event released it",
                each.id,
            )
        else:
            LOG.info("end_finished.found session=%s: finished before this process heard of it", each.id)


def run(context: Any) -> int:
    """The job `sessions.end_finished` (module docstring); how many subagents the pass ended."""
    began = time.monotonic()
    if _Walk.began is None:
        _Walk.began = context.clock()
    _judge_walk()
    ended, held = _end_noted(context)
    if not held and (_Walk.at is None or began - _Walk.at >= INTERVAL_SECONDS):
        _Walk.at = began
        ended += end_finished(context)
    if held or _Walk.at is None:
        next_pass(JOB, HELD_SECONDS)
        return ended
    walk = _Walk.at + INTERVAL_SECONDS - time.monotonic()
    noted = due.DUE.wait(context.clock())
    next_pass(JOB, walk if noted is None else min(walk, noted))
    return ended
