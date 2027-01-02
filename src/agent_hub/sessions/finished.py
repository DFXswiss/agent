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
- its parent has no `subagent.instruct` that is open, was created or ended within `DELIVERY_BOUND`: which subagent an
  instruction names lies in its sealed parameters, so each subagent of that parent may be the one, and its next turn
  may not have begun yet;
- no operation of it is `accepted` or `executing` (a test run, a question to a person, an approval), its device
  reported no running job of it (`hub.child_jobs`), and no work VM of it was reported with a job running within
  `DELIVERY_BOUND` (`hub.workvm_assignment`);
- no subagent of its own lives;
- no ping of its turn end that the hub itself wrote for its parent is undelivered (`hub.session_ping`, the safety net
  of ADR-4685). The runner tells a parent the end of a subagent's turn on the device, and the hub gets no receipt of
  that: for it `DELIVERY_BOUND` since the turn end stands, as it did for the review subagents before;
- no person's terminal is open at it: the hub relays every terminal tunnel and audits its beginning and its end
  (`terminal.connect` with the session, `terminal.close`, both with the request as target), so a beginning within the
  life of its request (`TERMINAL`) without a later end of the same request is an open terminal. A tunnel whose hub
  process died without the closing row keeps its subagent for that time;
- its parent neither ended nor is ending: the children of such a parent end with it
  (`agent_hub.sessions.transitions`);
- its device is online, so the stop reaches it;
- it can save nothing itself (`_SAVES_NOTHING`): its rights profile allows no operation of the class `write`. The hub
  has no report of what a subagent's workspace holds, so it cannot know that a subagent that may commit and push left
  nothing unsaved; until that is decided, such a subagent and one without a profile end as before.

**The job** `sessions.end_finished` runs every `INTERVAL_SECONDS`. A pass reads the next `BATCH` resting subagents in
the order of their IDs from where the pass before stopped (`_RESTING`, the partial index `session_child_rested`; the
cursor lives in the process, and after the last one it begins again), judges them in one statement (`_FINISHED`) and
ends each finished one in a transaction of its own (`_end`): the global audit lock first, waited for briefly
(`agent_hub.audit.chain.brief_audit_lock`), then the task's row and the subagent's, then the judgement once more under
these locks, so an instruction that arrived in between keeps the subagent. While another transaction holds a lock
longer, the pass ends and the next one reads the same subagents again. A failure of one subagent is logged and stops no
other. Several hub processes may run passes at the same time: the second one finds the subagent `stopping`.

The bound is a time that passes, not an event of a source, so a pass of a job finds it, as the hub's other delayed
decisions are found (`hub.session_ping.next_at`, the coordinator's waits). The change itself reaches the user at once:
the transition publishes the `session` frame and the task's derived state with its commit.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditHeld, brief_audit_lock
from agent_hub.db.pool import transaction
from agent_hub.operations import resting
from agent_hub.operations.remote import CONTROL_HINT, INSTRUCT
from agent_hub.profiles.model import WRITE, of_classes
from agent_hub.sessions.derive import STOPPING
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, lock_task
from agent_hub.sessions.transitions import allowed, lock_session, record
from agent_hub.supervision.rules import DELIVERY_BOUND

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.sessions")
JOB = "sessions.end_finished"
INTERVAL_SECONDS = 30.0
BATCH = 20
"""Resting subagents per pass."""
REASON = "job_done"
"""The reason of the `stopping` transition and of its audit row `session.stopping`
(`contracts/common.json#/$defs/session_end_reason`)."""
TERMINAL = "terminal.attach"
"""The kind of request a terminal tunnel belongs to: the tunnel lives at most as long as it
(`agent_hub.requests.store.TTL_BY_KIND`), so an older beginning is no open terminal."""
WRITES = tuple(sorted(of_classes((WRITE,))))
"""The operation types with which a session saves work (`agent_hub.profiles.model`)."""
_FIRST = UUID(int=0)
_RESTING = (
    "SELECT s.id FROM hub.session s WHERE s.depth > 0 AND s.state IN ('idle', 'suspended') AND s.id > %(after)s"
    " ORDER BY s.id LIMIT %(batch)s"
)
"""The next resting subagents after the cursor (`session_child_rested`, whose predicate these literals are)."""
_SAVES_NOTHING = (
    "(s.agent_profile IS NOT NULL"
    " AND NOT COALESCE(jsonb_exists_any(s.agent_profile -> 'operations', %(writes)s::text[]), true))"
)
"""SQL over `hub.session s`: its rights profile allows no operation of `WRITES`. No profile is every right, and a
profile without its list of operations is taken for one that writes."""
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
    " OR o.created_at > %(rested)s OR o.finished_at > %(rested)s) OFFSET 0)"
)
"""SQL over `hub.session s`: its parent instructs a subagent, or did within `DELIVERY_BOUND` (`operation_instruct`,
which holds the instructions alone with the columns asked for)."""
_OPERATES = (
    "EXISTS (SELECT 1 FROM hub.operation o WHERE o.task_id = s.task_id AND o.session_id = s.id"
    " AND o.state IN ('accepted', 'executing') OFFSET 0)"
)
"""SQL over `hub.session s`: an operation of it has not ended (`operation_task_running`, whose predicate these literals
are). One that is only `received` is decided or expired within minutes and belongs to a turn that still runs."""
_VM_JOB = (
    "EXISTS (SELECT 1 FROM hub.workvm_assignment a WHERE a.session_id = s.id AND a.executing"
    " AND a.ts > %(rested)s OFFSET 0)"
)
"""SQL over `hub.session s`: the newest sample of one of its work VMs names a job that runs in it, and is of the last
`DELIVERY_BOUND` (`workvm_assignment_executing`). The row of a VM that went keeps its last value and is never sampled
again, so an old one says nothing."""
_HAS_CHILD = (
    "EXISTS (SELECT 1 FROM hub.session c WHERE c.parent_session_id = s.id AND c.state NOT IN ('stopped', 'failed')"
    " OFFSET 0)"
)
"""SQL over `hub.session s`: a subagent of its own has not ended (`session_parent`)."""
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
    "SELECT s.id, s.task_id FROM hub.session s"
    " JOIN hub.session p ON p.id = s.parent_session_id AND p.state NOT IN ('stopping', 'stopped', 'failed')"
    " JOIN hub.device_presence v ON v.device_id = s.device_id AND v.disconnected_at IS NULL"
    " AND v.last_heartbeat_at > %(rested)s"
    " WHERE s.id = ANY(%(ids)s::uuid[]) AND s.depth > 0 AND s.state IN ('idle', 'suspended')"
    f" AND {_SAVES_NOTHING} AND {_TURN_ENDED} AND NOT {resting._KEPT} AND NOT {resting._JOBS}"
    f" AND NOT {_INSTRUCTED} AND NOT {_OPERATES} AND NOT {_VM_JOB} AND NOT {_HAS_CHILD} AND NOT {_UNTOLD}"
    f" AND NOT {_ATTACHED} ORDER BY s.id"
)
"""The finished ones among some subagents, each with its task (module docstring). Every question is a subquery the
planner cannot turn into a join (`OFFSET 0`, a scalar subquery, or an `OR` of them), so each is one probe of its index
per subagent asked for, whatever the planner guesses for the tables."""


class _Cursor:
    """The last subagent of the newest complete pass of this process."""

    last: UUID = _FIRST


def finished(connection: Connection, subagents: list[UUID], now: datetime) -> list[tuple[UUID, UUID]]:
    """Those of the `subagents` whose job is done, each with its task (module docstring), read without a lock."""
    from agent_hub.requests.store import TTL_BY_KIND  # noqa: PLC0415 - the requests area imports many others

    rested = now - DELIVERY_BOUND
    values = {"ids": subagents, "rested": rested, "attached": now - TTL_BY_KIND[TERMINAL], "writes": list(WRITES)}
    return [(row[0], row[1]) for row in connection.execute(_FINISHED, values).fetchall()]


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
        if not finished(connection, [subagent], now):
            return False  # it was instructed, works again or ended meanwhile
        record(connection, task, session, STOPPING, REASON, at=now, received_at=now, actor=HUB, effects=effects)
        effects.hint(session.device_id, CONTROL_HINT, {"session_id": str(session.id), "action": "stop"})
    effects.flush()
    return True


def end_finished(context: Any) -> int:
    """The job `sessions.end_finished` (module docstring); how many subagents it ended."""
    now = context.clock()
    with context.pool.connection() as connection:
        rows = connection.execute(_RESTING, {"after": _Cursor.last, "batch": BATCH}).fetchall()
        resting_now = [row[0] for row in rows]
        found = finished(connection, resting_now, now) if resting_now else []
    ended = 0
    for subagent, task_id in found:
        try:
            ended += _end(context, subagent, task_id, now)
        except (AuditHeld, psycopg.errors.LockNotAvailable):
            return ended  # the cursor stays: the next pass reads these subagents again
        except Exception as error:
            LOG.error("end_finished.failed session=%s error=%s", subagent, type(error).__name__, exc_info=error)
    _Cursor.last = resting_now[-1] if len(resting_now) == BATCH else _FIRST
    return ended
