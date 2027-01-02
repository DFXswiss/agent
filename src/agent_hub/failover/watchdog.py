"""The watchdog of the transitional session states (HOT-51 point 2, ADR-371).

A session passes through states that last seconds to minutes when everything works: the start chain (`requested` on
a device, `vm_assigning`, `vm_ready`, `sandbox_ready`, `agent_starting`, `prompt_delivering`), `resuming` and
`stopping`. On 2026-12-01 a task sat 7.5 hours in `starting` (its session `resuming`, two prompts unanswered) and the
overview counted it as running, until a person stopped it by hand. Each of these states now has a maximum duration
(`MAX_SECONDS`). `run(context)` (job `failover.watchdog`, every `INTERVAL_SECONDS` of `agent_hub.failover.jobs`, in
every hub process) ends a session that stays longer:

- **Age** of the state: the hub time of the session's newest transition; for `requested` the time the scheduler placed
  it on a device (`session.placed_at`, else its creation; a session still waiting for a device is not placed - its
  task is `scheduling` with the scheduler's reason - and is not watched).
- **Not watched:** a session marked interrupted and a session whose
  device is not online - a device that is away is the device failure's (`agent_hub.failover.sweep`, ADR-087), which
  moves or keeps its sessions.
- **A start, resume or delivery that does not end:** the hub ends the session `failed` with the reason `stalled` (actor
  the hub), sends its device the hint `reconcile` - the runner no longer finds the session in its desired state and
  stops its processes in the VM - and, for a main session, lets `agent_hub.sessions.recovery` start the next attempt
  with the unanswered instruction (HOT-51 point 1, within its limit; also the instruction of a turn its device resumed
  again while it ran, `working` -> `resuming`, unless a later prompt replaced it, `recovery.cut_by_platform`, ADR-371
  addendum of 2026-12-11); only when that
  does not help either does the task count as stuck.
- **A start that gets no VM** (ADR-2928, KONZEPT E-78: no start depends on one certain device): a session still
  `requested` or `vm_assigning` on its device after `PLACE_SECONDS` is placed again as soon as another device has room
  for it now (`_elsewhere`, the placement's own judgment, read before any lock) and its device announced
  `start.confirmed` (`agent_hub.device.features.START_CONFIRMED`): such a runner runs nothing of a start the hub ended.
  While no other device has room the start goes on, at most `MAX_SECONDS`; then it is placed again as well. A main
  session ends `failed`/`stalled` and its attempt starts at once (`recovery.planned` with `placing`: never the end of
  the task, however often).
- **A start that only waits for room** (2026-12-30: starts sat on full devices and ended `stalled` although nothing had
  failed, which counted against the device and against the row of start failures): the session is still `requested`
  after `PLACE_SECONDS`, so its device did not take it up, and the device has no room for its VM now, by the placement's
  own judgment (`_full`, read before any lock). The hub then ends the start as the device's own refusal would,
  `failed`/`capacity_exhausted`, also while no other device has room, and the attempt of a refusal follows
  (`agent_hub.sessions.retry`, `agent_hub.sessions.child_retry`; for a main session without a prompt, which such an
  attempt needs, `agent_hub.sessions.recovery` with the same reason): it goes to a device with room or waits in the
  queue of the scheduler, bound to no device. One in `vm_assigning` is judged as any start that gets no VM: its device
  took it up and would have refused it for want of room, so what hangs there is the device, and the room it lacks may be
  what the session's own VM takes.
- **A subagent whose start does not end** - in any state of the start chain, before it ever worked - ends
  `failed`/`stalled` too, and `agent_hub.sessions.child_retry` creates its next attempt with the request it was
  created for, as after a refusal. Every attempt leaves the device out while another one is eligible
  (`health.avoided`).
- **A resume of a resting session that does not end** (task 01a29cae, 2026-12-22: `idle` -> `suspended` ->
  `resuming`, and 20 minutes later `stalled` on a device that was online throughout; a resume that answers `retry`
  after its request went out leaves the session `resuming`, and only the prompt delivery (an open prompt of the queue),
  the hand-over of a subagent's instruction, a person's terminal, the Telegram bridge (a waiting text) and the
  continuation of a credit or model pause take a `resuming` session again; the runner puts
  one whose request never went out back to `suspended` and makes one whose agent is ready `idle` when no prompt
  follows, `agent_runner.prompts.resume`, so an agent that never gets ready is left here): ended the same way, and the
  attempt goes to another device while one is eligible (`agent_hub.scheduler.health.avoided`). When its turn ended
  to wait for a subagent or an operation at work below it, the attempt takes its last instruction again
  (`recovery.repeats_open`); when nothing of it is open, the task rests like an idle task and its next prompt or
  notice starts a session from the newest checkpoint (`recovery.resume_stalled`) - it never stands `failed` for it,
  except after a credit, budget, model-quota or model-switch pause, whose continuation only the device holds.
- **Not stalled:** a main session in `prompt_delivering` without a prompt of the queue to deliver - it started without
  a first prompt (`POST /v1/tasks` with `start`, KONZEPT E-56) and its Claude Code waits in its terminal for the person
  of the window, however long that takes (`at_terminal`).
- **Not stalled yet:** a `resuming` main session of an active monitor whose `resuming` carries no reason (a runner
  before ADR-1495 section 7, which resumed it for a monitor run without a wake reason and left it `resuming`) while a
  run on that very session was reported `ok` after the resume began and within the last `MAX_SECONDS['resuming']` and
  no prompt routed to the session is still undelivered, at most `GUARD_FACTOR` x `MAX_SECONDS['resuming']` (3600 s)
  after the resume began (`monitor_runs`). A resume a fixed runner names (`platform_wake`) that does not end, a resume
  for an undelivered prompt (which a fixed runner also starts without a reason), a resume past the bound and one whose
  runs stop reporting `ok` are judged as before: a real stall is ended and the next attempt heals it.
- **A stop that does not end** (`stopping`): the hub ends the session `stopped` with the reason `stalled`; nothing is
  started again (a person or a closing task asked for the stop); the hint `reconcile` goes to its device. A session
  the device ends for a move (`stopping` with `device_short`, or one with an open release mark, ADR-631 section 3 step
  4) is the exception: its end creates the next main session on the device with room (`prompts.carry_over`), unless a
  person asked to stop it (`session.control` `stop`): then none follows (03-api.md section 4.6.3).
- **A prompt that is never delivered** (owner's addendum of 2026-12-01: three prompts to a waiting or suspended
  session were not delivered for 30 minutes to hours, and each time only `session stop` and the same prompt again
  helped): a main session `idle` or `suspended` that holds a prompt undelivered for `PROMPT_SECONDS` (both the prompt
  and the session's state that old) is ended the same way, `failed`/`stalled`, and the automatic next attempt takes
  the prompt at once, without the wait of `agent_hub.sessions.recovery` (a person waits for the answer). A session
  that holds its prompts on purpose - a model-quota wait (`wait_until`), a credit or budget stop (`HOLDING_REASONS`)
  - is left alone. A model-quota wait holds only while the hub's order waits (`wait_until` set, or the session's
  current access order still names a wait, `hub.session_access.wait` - an order without an access keeps its wait in no
  `wait_until`) or, credit first, while its organization's credit is used up: the reason `model_quota_exhausted` of the
  `suspended` transition stays on the session after the hub lifted the wait (an urgency hold released, quota back;
  `agent_hub.models.moves.wait` clears `wait_until`), and the runner then resumes the session with its next prompt.
  Taken as a hold, that stale reason left a prompt to such a session waiting for good, unseen by this watchdog
  (owner's report of 2026-12-19: tasks #1718 and #2216 stayed idle with their prompts `waiting`).

- **Not stalled: a session that demonstrably works** (2026-12-30: the outboxes of several devices ran 3 to 20 minutes
  behind, so the transitions of a session reached the hub long after the session had started, worked and even ended
  its turn; the hub ended such sessions `failed`/`stalled` out of `vm_ready` and `requested` while it had already
  carried out their operations, and each false end started one more session on the loaded devices). A transition
  travels through the device's outbox, in order behind every other item of the device; an operation of the session
  reaches the hub directly, and an agent that runs requests them (`PROVED_BY_WORK` names the one other source). So
  an operation the session requested since
  its state began proves that the start, the resume or the delivery has ended, whatever the transition rows say yet:
  the age of the state counts from the newest such operation (`worked_since`). A session whose transitions never
  arrive and that requests nothing any more is still ended, `MAX_SECONDS` after its last operation; `stopping` and
  the waiting states are judged as before (a session that stops may still request operations).
- **Judged only as far as the reports of its device reach** (the same day: the failures began in the ten minutes in
  which the delay of the reports passed `PLACE_SECONDS['requested']`, and every false end placed one more session).
  What ends a transitional state is a transition of the device, and it reaches the hub as late as the device's outbox
  runs behind. The hub knows that delay from the newest transition the device reported for one of its open sessions:
  its hub time less its device time (`report_lag`; up to `ON_TIME_SECONDS` a report is on time). The age of a
  transitional state the hub counts from a moment the device acts on at once (`LAGGING`), and of one an operation
  moved, counts later by that delay (`judged_since`), so a limit runs out only once the hub holds the
  device's reports up to its end. The delay is bounded (`LAG_CAP_SECONDS`) and read only from a report the hub
  received lately (`LAG_FRESH_SECONDS`): a start that really hangs is placed again or ended later by that bound at
  most. A device that reports nothing has no delay and is judged by the hub's clock alone. The same delay moves
  `PROMPT_SECONDS` of a waiting main session (`lost_prompt`): the report of `working` that shows a delivery is a
  transition of the device too, so a prompt counts as lost only once the hub holds the device's reports that far.
- **What the device's heartbeat names counts before its late reports** (addendum to ADR-371 of 2026-12-31).
  The delay above is an estimate from the last report that arrived: it is too small while the delay grows, and it is
  bounded. The heartbeat names the state of every open session every 15 s and does not pass the outbox
  (`device_presence.reported_states`, `agent_hub.stream.presence`), so it needs no clock of the device:
  a session it names `working` works and is never ended here; one it names in another state than the hub reads has
  moved on (`moved_on`), and its limit runs out `HELD_SECONDS` later at the earliest, so a device whose outbox never
  empties again still loses the start in the end; one it names in the very state the hub reads really is in it and is
  judged as above. A subagent the hub reads in its start chain and the device names `idle` or `suspended` is past its
  start - its first turn ended or waits for the model -, and the reports of that still wait in the outbox: it is never
  ended here, as the hub watches no resting subagent (`rests`, seventh addendum of 2027-01-02). A
  waiting session the device names waiting again may have taken its prompt
  and ended the turn meanwhile: the hub keeps when a heartbeat last named it `working` (`device_presence.worked_at`),
  and a time after the prompt came and after its last known turn ended, by the device's clock (`ENDED_SQL`), holds its
  limit back as long (`Judged.prompt_behind`). A turn between two heartbeats, under 15 s, stays unseen there
  and only the delay above covers it. `stopping` is judged as before. What a frame named of a session
  holds until a later frame names it again or a complete heartbeat left it out, because a heartbeat may be split into
  several frames and break off with its connection: only the next one with a load measurement over the same connection
  proves it complete (`agent_hub.stream.presence.WHOLE`), and one of a device that could not read its sessions never
  is. A session no frame names is judged as of the newest complete heartbeat, so its
  limits stand still until the next one (`Heard.late`), and what that heartbeat said counts however the device connects
  meanwhile. Without any for `HELD_SECONDS` (`agent_hub.stream.presence.UNSTEADY`) the newest frame counts instead, so
  a device whose connections end too soon hides no lost session for good. One last named over an earlier connection is
  not judged until the present one names it or that word is gone; otherwise the rules above alone count
  (`Heard.works`).
  What the heartbeat says is read again with the locked row (`Watched.heard`), and a session of which it says something
  else by then is left to the next pass. A prompt that came to a session at its terminal gets the later limit from its
  own arrival (`Judged.delivering`).

Each session is handled in a transaction of its own, under the lock order of the tasks area with `SKIP LOCKED` (the
audit lock first, then the task row and the session row, as `failover.sweep`): a session another writer holds is taken
at the next run, and its state and age are read again under the lock. The end of a session and its next attempt write
audit rows, so they cannot do without the global audit lock, but no pass waits long for it (`brief_audit_lock`, 80 ms
for each lock): while another transaction holds it longer, the pass ends there and the next one begins again, and a
session whose further locks are held is passed over. The effects go out after each commit. The
function answers the number of sessions ended; each is logged (`session_stalled`).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditHeld, brief_audit_lock
from agent_hub.billing import credit
from agent_hub.capacity import room
from agent_hub.db.pool import transaction
from agent_hub.device.features import START_CONFIRMED, announced
from agent_hub.monitor import store as monitors
from agent_hub.scheduler import load, reschedule, sessionvms
from agent_hub.sessions import child_retry, prompts, recovery, retry
from agent_hub.sessions.derive import FAILED, INTERRUPTED_SQL, STARTUP, STOPPED, STOPPING
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, TaskRow
from agent_hub.sessions.transitions import SessionRow, record
from agent_hub.stream.presence import BEFORE, FRAME, NAMED_KEPT_SECONDS, UNSTEADY, WHOLE
from agent_hub.usage import binding

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.failover.watchdog")
MAX_SECONDS = {
    "requested": 600,
    "vm_assigning": 600,
    "vm_ready": 600,
    "sandbox_ready": 600,
    "agent_starting": 900,
    "prompt_delivering": 1200,
    "resuming": 1200,
    "stopping": 600,
}
"""The maximum duration of each transitional state in seconds: well above a slow but working start (on 2026-12-01
fourteen starts at once took 5 to 8 minutes, HOT-42), far below the hours a lost one stayed. A session without a VM
(`PLACE_SECONDS`) goes elsewhere before that when another device has room."""
PLACE_SECONDS = {"requested": 120, "vm_assigning": 300}
"""How long a placed session may wait for its VM while another device has room for it (module docstring, "A start that
gets no VM"): `requested` - its device did not take the start up; `vm_assigning` - no VM yet, more than a clone and a
boot take. A runner that refuses by itself (`agent_runner.vm.lifecycle.LOCK_WAIT_S`) is faster."""
REQUESTED = "requested"
PROMPT_DELIVERING = "prompt_delivering"
RESUMING = "resuming"
WAITING = ("idle", "suspended")
"""States of a main session that waits for its next prompt: a prompt routed to it is delivered at once (an idle one)
or after a resume (a suspended one) - unless the session holds its prompts on purpose (`HOLDING_REASONS`, a wait)."""
PROMPT_SECONDS = 300
"""The maximum time a prompt waits undelivered for an idle or suspended main session (module docstring)."""
HOLDING_REASONS = ("credit_exhausted", "budget_exceeded")
"""Reasons for which a waiting session holds its prompts on purpose (credit, budget; 12-billing.md). A model-quota wait
(ADR-081) holds by its `wait_until`, by its waiting access order (`HOLDS_SQL`) or, credit first, while its
organization's credit is used up (`_due`), never by its reason `model_quota_exhausted` alone, which outlives the wait
(module docstring)."""
RECONCILE_HINT = "reconcile"
STALLED = recovery.STALLED
SINCE_SQL = (
    "CASE WHEN s.state = 'requested' THEN COALESCE(s.placed_at, s.created_at) ELSE"
    " (SELECT max(t.received_at) FROM hub.session_transition t WHERE t.session_id = s.id) END"
)
"""SQL over `hub.session s`: since when the session is in its current state (module docstring, "Age")."""
QUOTA_PAUSED = "(s.state = 'suspended' AND s.state_reason = 'model_quota_exhausted')"
"""SQL over `hub.session s`: suspended for a model-quota wait - a reason that outlives the wait (module docstring)."""
ORDER_WAITS = "EXISTS (SELECT 1 FROM hub.session_access a WHERE a.session_id = s.id AND a.wait IS NOT NULL)"
"""SQL over `hub.session s`: the session's current access order still waits (by the primary key of
`hub.session_access`), also an order without an access, whose wait the hub keeps in no `wait_until`
(`agent_hub.models.access._written`)."""
HOLDS_SQL = (
    f"(s.wait_until IS NOT NULL OR COALESCE(s.state_reason, '') = ANY(%s) OR ({QUOTA_PAUSED} AND {ORDER_WAITS}))"
)
"""SQL over `hub.session s`: the session holds its prompts on purpose (module docstring); a session suspended for model
quota whose wait was lifted holds them only while its org's credit is used up, which `_due` reads."""
_WATCHED = (
    f"SELECT s.id, s.task_id, s.state, {SINCE_SQL}, s.depth, s.device_id FROM hub.session s WHERE (s.state = ANY(%s)"
    f" OR (s.state = ANY(%s) AND s.depth = 0 AND NOT {HOLDS_SQL} AND {SINCE_SQL} <= %s))"
    f" AND s.device_id IS NOT NULL AND NOT {INTERRUPTED_SQL}"
    " AND EXISTS (SELECT 1 FROM hub.device_presence p WHERE p.device_id = s.device_id AND p.disconnected_at IS NULL"
    " AND p.last_heartbeat_at > %s)"
    " ORDER BY s.created_at, s.id"
)


@dataclass(frozen=True)
class Watched:
    """A watched session, locked: its device, state, since when, its depth, whether it holds its prompts, whether
    it is suspended for model quota (`QUOTA_PAUSED`), when it requested its newest operation (`worked`, read with the
    locked row), what the heartbeats say of it (`heard`, read with the locked row too) and its judgment from before the
    locks (`Judged`). `began`: since when it is in its state in fact, once `handle` judges it from a later moment
    (`since`); what counts from the state's real beginning reads it (`began_at`)."""

    id: UUID
    device_id: UUID
    state: str
    since: datetime
    depth: int
    holds: bool
    quota_paused: bool = False
    worked: datetime | None = None
    heard: Heard | None = None
    judgment: Judged | None = None
    began: datetime | None = None

    @property
    def began_at(self) -> datetime:
        return self.since if self.began is None else self.began


def overdue(state: str, since: datetime, now: datetime) -> bool:
    """The session stayed longer in its transitional state than allowed (`MAX_SECONDS`; any other state: never)."""
    limit = MAX_SECONDS.get(state)
    return limit is not None and since <= now - timedelta(seconds=limit)


def unplaced(state: str, since: datetime, now: datetime) -> bool:
    """The placed session waited `PLACE_SECONDS` or longer for its VM."""
    limit = PLACE_SECONDS.get(state)
    return limit is not None and since <= now - timedelta(seconds=limit)


def undelivered_since(connection: Connection, task_id: UUID, session_id: UUID) -> datetime | None:
    """Since when the oldest prompt the main session holds undelivered waits (`agent_hub.sessions.prompts`); None
    without one."""
    pending = prompts.routing(connection, [task_id])[str(session_id)].pending
    return pending[0].received_at if pending else None


def lost_prompt(waited: datetime | None, since: datetime, now: datetime, lag: timedelta = timedelta(0)) -> bool:
    """A prompt waits longer than `PROMPT_SECONDS` for a session that has been waiting at least as long - and longer
    by `lag`, what the reports of the session's device run behind (`report_lag`): the report of `working` that shows
    the delivery reaches the hub that much later (module docstring, "the reports of its device")."""
    return waited is not None and max(waited, since) + lag <= now - timedelta(seconds=PROMPT_SECONDS)


PROVED_BY_WORK = frozenset(MAX_SECONDS) - {STOPPING}
"""The states an operation of the session ends in fact (module docstring, "a session that demonstrably works"): the
start chain and `resuming`. An agent that runs requests operations; the runner's mode driver records one for the main
session of a task at a change of a working mode as well (`agent_runner.modes.drivers.request`), which moves the limit
of a start that hangs once by its length and no further."""
WORKED_SQL = (
    "SELECT o.created_at FROM hub.operation o WHERE o.session_id = %s AND o.created_at > %s"
    " ORDER BY o.created_at DESC, o.id DESC LIMIT 1"
)
"""The newest operation the session requested after a moment, by the index `operation_session`: one row at most."""


def worked_since(connection: Connection, session_id: UUID, state: str, since: datetime, now: datetime) -> datetime:
    """Since when the age of the session's state counts (module docstring, "a session that demonstrably works"):
    `since`, or the later moment the session requested its newest operation, which reached the hub directly while the
    transitions that end the state may still wait in the device's outbox. That moment is the requesting side's clock,
    so it counts at `now` at the latest; on a device whose clock runs behind, an operation may lie before `since` and
    then proves nothing. Any other state keeps `since`."""
    if state not in PROVED_BY_WORK:
        return since
    found = connection.execute(WORKED_SQL, (session_id, since)).fetchone()
    return proved_at(state, since, None if found is None else cast(datetime, found[0]), now)


def proved_at(state: str, since: datetime, newest: datetime | None, now: datetime) -> datetime:
    """`worked_since` from the moment of the session's newest operation, however it was read: `since` for a state an
    operation proves nothing of, without an operation or with one that is not later, else that moment, at `now` at the
    latest."""
    if state not in PROVED_BY_WORK or newest is None or newest <= since:
        return since
    return min(newest, max(now, since))


def _lag_sql(device: str) -> str:
    """The statement of `LAG_SQL` for a device, named by an SQL expression. `COALESCE` changes no result, only
    what the planner expects. For a plain `r.reported_by = s.device_id` it takes the two columns as independent, expects
    one step of the device among hundreds and may read and sort the whole history of every session. With `COALESCE` it
    expects many, so a backward read of the primary key that ends at the first match costs less. That is its choice and
    no guarantee, and newer steps the device did not report are read on the way to the first match."""
    return (
        "SELECT t.received_at - t.at FROM hub.session s CROSS JOIN LATERAL (SELECT r.at, r.received_at"
        " FROM hub.session_transition r WHERE r.session_id = s.id AND COALESCE(r.reported_by = s.device_id, false)"
        " AND NOT r.ahead ORDER BY r.seq DESC LIMIT 1) t"
        f" WHERE s.device_id = {device} AND s.state NOT IN ('stopped', 'failed')"
        " AND t.received_at > %s ORDER BY t.received_at DESC LIMIT 1"
    )


LAG_SQL = _lag_sql("%s")
"""How late the newest transition the device reported for one of its open sessions reached the hub, when it came after
a moment: its hub time less its device time. The open sessions of the device by the index `session_device_open`, the
newest report of each by the primary key of its transitions. The steps of a start that came ahead of the device's outbox
(`agent_hub.outbox.ahead`) are on time whatever waits there, so they say nothing of it and are left out."""
CONNECTED_LAGS_SQL = (
    f"SELECT p.device_id, ({_lag_sql('p.device_id')}) FROM hub.device_presence p"
    " WHERE p.disconnected_at IS NULL AND p.last_heartbeat_at > %s ORDER BY p.device_id"
)
"""`LAG_SQL` for every device with a heartbeat after a moment whose connection has not ended, in one statement."""
NO_JIT = "SELECT pg_catalog.set_config('jit', 'off', true)"
"""JIT off for the rest of the transaction of `report_lags`, as `agent_hub.automerge.hubdecide.NO_JIT` for its
statements: with hundreds of devices the planner counts `CONNECTED_LAGS_SQL` as expensive, and the first call of a
connection then took up to 140 ms, the later ones 64 to 79 ms. `unheard` sets it for `UNHEARD_SQL` as well."""


ON_TIME_SECONDS = 10
"""A report that reached the hub at most this long after its device time is on time: a push leaves within 100 ms
(`agent_runner.sync.push`), and the clocks of a device and the hub differ by less. Only a longer delay is a lag."""
LAG_FRESH_SECONDS = 1200
"""Only a report the hub received within this time tells how far the device's reports run behind now (the longest
limit of `MAX_SECONDS`, so the report that began a state still counts when its limit runs out). A device whose reports
run behind keeps reporting, each report late; one that reported nothing for this long tells nothing of a delay, so an
old report - of a device that was cut off for hours, or whose clock ran behind - holds a start back no longer. What such
a device owes the hub all the same shows its heartbeat (`unheard`, for the placement alone)."""
LAG_CAP_SECONDS = 1800
"""The longest delay a limit is moved by, above the 20 minutes measured on 2026-12-30: the device's time of a report
is the device's own word and not bounded when the hub takes it, so the delay it yields is. A start that hangs on a
device whose reports run behind is therefore placed again or ended at most this much later than its limit."""
HELD_SECONDS = 3600
"""How much later a limit runs out for a session whose device's heartbeat proves that its reports are late (`moved_on`,
`Judged.prompt_behind`): above the 38 minutes measured on 2026-12-30. It is longer than `LAG_CAP_SECONDS`, because the
proof is the hub's own observation of the heartbeats, and bounded, because an outbox may never empty again."""
LAGGING = frozenset({"requested", "vm_ready"})
"""The transitional states whose age the hub counts from a moment the device acts on at once, so the report that ends
them is late by the whole delay: `requested` (since the hub placed the session) and `vm_ready` (the device creates
the session in its VM only once the hub took that report, `agent_runner.sync.confirm`). Every other state of the start
chain and `resuming` begin with a report of the device and end with the next, both late alike while the delay stays the
same; while it grows, the device's heartbeat shows that the session moved on (`moved_on`). A
`stopping` the hub begins itself (a stop a person or the hub ordered) is not corrected either: its end is `stopped` with
the reason `stalled`, after which nothing is started again, so a report that comes late costs only the reason of the
end."""


def report_lag(connection: Connection, device_id: UUID, now: datetime) -> timedelta:
    """How far the reports of the device run behind (module docstring, "the reports of its device"): the delay of the
    newest transition it reported, `LAG_CAP_SECONDS` at most; none without a report of an open session within
    `LAG_FRESH_SECONDS`, and none for a device whose clock runs ahead."""
    found = connection.execute(LAG_SQL, (device_id, now - timedelta(seconds=LAG_FRESH_SECONDS))).fetchone()
    return _bounded(None if found is None else cast(timedelta, found[0]))


def report_lags(connection: Connection, now: datetime, online_after: datetime) -> dict[str, timedelta]:
    """`report_lag` of every device with a heartbeat after `online_after` whose connection has not ended, read with one
    statement however many devices are connected. A device whose reports stopped has none here (`unheard`)."""
    fresh = now - timedelta(seconds=LAG_FRESH_SECONDS)
    connection.execute(NO_JIT)
    rows = connection.execute(CONNECTED_LAGS_SQL, (fresh, online_after)).fetchall()
    return {str(device): _bounded(cast("timedelta | None", lag)) for device, lag in rows}


def _bounded(lag: timedelta | None) -> timedelta:
    """The delay a device's newest report shows, within the bounds of `report_lag`; None: it reported nothing."""
    if lag is None or lag <= timedelta(seconds=ON_TIME_SECONDS):
        return timedelta(0)
    return min(lag, timedelta(seconds=LAG_CAP_SECONDS))


def judged_since(state: str, since: datetime, worked: datetime, lag: timedelta) -> datetime:
    """Since when the age of a transitional state counts for the hub's judgment (module docstring): from `worked`, the
    newest operation of a session that works (`worked_since`), and, for a state of `LAGGING` or one such an operation
    moved, later by `lag`, the longer of what the reports of its device run behind (`report_lag`) and of the age of its
    newest complete heartbeat (`Heard.late`) - the hub judges a state only once it holds the device's reports up to the
    end of the state's limit. A state that is not transitional keeps
    `since`."""
    if state not in MAX_SECONDS or (state not in LAGGING and worked == since):
        return since
    return worked + lag


NEWEST_SQL = (
    "(SELECT o.created_at FROM hub.operation o WHERE o.session_id = s.id ORDER BY o.created_at DESC, o.id DESC LIMIT 1)"
)
"""SQL over `hub.session s`: when the session requested its newest operation, by the index `operation_session`; part
of the statement that locks the session row (`_locked`), so an operation registered until then is seen."""
WORKING = "working"
HEARD_SECONDS = 45
"""In a row a hub process of a release before wrote, which knows no complete heartbeats: how long the word of a frame
holds, and how long after its connect no session it does not name is judged. Three heartbeats, as in that release."""


def _heard_sql(session: str, device: str) -> str:
    """SQL: what the heartbeats of the device's connection say of a session (`Heard.of`), by the primary key of the
    row; NULL for a device without a connection. The last element is the time of the connect in a row a hub process of
    a release before wrote (`WHOLE`), else NULL."""
    return (
        f"(SELECT jsonb_build_array(COALESCE(p.reported_states -> {session},"
        f" p.reported_states -> '{BEFORE}' -> {session}), p.worked_at -> {session},"
        f" (p.reported_states -> {session}) IS NULL, p.reported_states -> '{WHOLE}', p.reported_states -> '{FRAME}',"
        f" p.reported_states -> '{UNSTEADY}',"
        f" CASE WHEN p.reported_states ? '{WHOLE}' THEN NULL ELSE extract(epoch FROM p.connected_at) END)"
        f" FROM hub.device_presence p WHERE p.device_id = {device} AND p.disconnected_at IS NULL)"
    )


HEARD_SQL = "SELECT " + _heard_sql("%s::text", "%s")
HEARD_NOW = _heard_sql("s.id::text", "s.device_id")
"""`HEARD_SQL` over `hub.session s`: part of the statement that locks the session row (`_locked`), so a heartbeat
committed until then is seen."""


@dataclass(frozen=True)
class Heard:
    """What the heartbeats of a device say of a session (module docstring, "What the device's heartbeat names"): the
    state the last frame that named it gave (None: none did, or a complete heartbeat left it out since), whether that
    frame came over an earlier connection than the device's present one (`before`), when a frame last named it `working`
    (None: not lately, `agent_hub.stream.presence.WORKED_KEPT_SECONDS`), and how long ago the device said last that it
    does not have the session (`late`): the age of its newest complete heartbeat for a session no frame names, None when
    it sent none yet."""

    named: str | None = None
    before: bool = False
    worked: datetime | None = None
    late: timedelta | None = timedelta(0)

    @classmethod
    def of(cls, found: Any, now: datetime) -> Heard:
        """`found`: the answer of `_heard_sql`. A session is judged as of the moment the device last said which ones it
        has (`seen`): its newest complete heartbeat, which stays that moment while frames of a later one are missing and
        however often the device connects. Once none was complete for `HELD_SECONDS`, its newest frame counts, or `now`
        when that is as old, so a device whose connections all end too soon hides a lost session no longer than late
        reports do. In a row of a release before it is `now`, `HEARD_SECONDS` after the connect."""
        if found is None:
            return cls()
        # `before` by the key the word stands under, not by its time: a connect takes its time before the row's lock, so
        # a frame of the connection before it may be stored with a later one
        said, worked, before, seen, frame, unsteady, connected = found
        at, kept = now.timestamp(), NAMED_KEPT_SECONDS
        if connected is not None:
            seen, kept = at if connected <= at - HEARD_SECONDS else None, HEARD_SECONDS
        elif unsteady is not None and unsteady <= at - HELD_SECONDS:
            seen = frame if frame is not None and frame > at - HELD_SECONDS else at
        named, named_at = said if isinstance(said, list) else (None, 0.0)  # a state without a time says nothing
        if seen is not None and named_at <= seen - kept:
            named = None
        return cls(
            named,
            named is not None and before,
            None if worked is None else datetime.fromtimestamp(worked, UTC),
            None if seen is None else timedelta(seconds=max(0.0, at - seen)) if named is None else timedelta(0),
        )

    @property
    def works(self) -> bool:
        """The session is not to be ended for what the hub reads of it: the last frame that named it says `working`, or
        the device connected again since that frame, so its state may have changed unheard; or none names it, and the
        device did not say yet which sessions it has."""
        if self.named is None:
            return self.late is None
        return self.before or self.named == WORKING


def heard(connection: Connection, device_id: UUID, session_id: UUID, now: datetime) -> Heard:
    """What the heartbeats of the device's connection say of the session."""
    found = connection.execute(HEARD_SQL, (*[str(session_id)] * 4, device_id)).fetchone()
    return Heard.of(None if found is None else found[0], now)


ENDED_SQL = "SELECT t.at FROM hub.session_transition t WHERE t.session_id = %s ORDER BY t.seq DESC LIMIT 1"
"""The device's time of the newest transition of a session, by the primary key: when a waiting session began to wait in
fact, however late its report came."""


def moved_on(state: str, named: str | None) -> bool:
    """The device names the session (`named`) in a state that shows that what the watchdog waits for in `state` went
    on, while the report of it is still on its way: for a state of the start chain and `resuming` any other state, for
    a waiting session one that is neither waiting nor stopping (its prompt is being delivered), for `stopping` none."""
    if named is None or state == STOPPING:
        return False
    if state in WAITING:
        return named not in (*WAITING, STOPPING)
    return named != state


@dataclass(frozen=True)
class Unheard:
    """A report the device of an open session owes the hub (`unheard`): the session's state at the hub since `began`,
    when a heartbeat named it in a later one for the first time (`first`), and the device's time of its newest sample
    that came through its outbox (`passed`). `missed`: a read did not find it any more, since then (None: the newest
    read found it); it is kept for a while and counts for nothing until a read finds it again (`unheard`)."""

    device: str
    began: datetime
    first: datetime
    passed: datetime
    missed: datetime | None = None

    @property
    def waits(self) -> bool:
        """The report still waits in the outbox of the device. The outbox is one queue in order, and the device writes
        the report with the change of the state itself, before a heartbeat names it. So a sample taken after `first`
        that reached the hub shows that the queue passed the report: the hub refused it, and nothing is late.

        `passed` is the device's time and `first` the hub's, so the two clocks count: on a device whose clock runs ahead
        a sample from before the standstill may look later, and its missing report is not found; on one whose clock
        runs behind a refused report counts as missing for that much longer. A device that sends no such samples any
        more (its backlog is too long for them, `agent_runner.metrics.outbox.BACKLOG_LIMIT`) keeps its last one, so
        there a refused report counts as missing until the next report of the session. Either way the device only
        comes last."""
        return self.passed <= self.first + timedelta(seconds=ON_TIME_SECONDS)


UNHEARD_KEPT_SECONDS = LAG_CAP_SECONDS
"""How long `unheard` keeps a missing report that its reads do not find any more (`Unheard.missed`), by the time its
reads count a device as connected from: as long as a delay counts at most, so the memory of the job stays small."""
UNHEARD_SQL = (
    "SELECT p.device_id::text, s.id::text, s.state, s.named, s.at, s.since, s.ts FROM hub.device_presence p"
    " CROSS JOIN LATERAL (SELECT o.id, o.state, f.state AS named, f.at, q.ts,"
    " CASE WHEN o.state = 'requested' THEN GREATEST(o.active_at, o.placed_at) ELSE o.active_at END AS since"
    " FROM hub.device_vm_queue q JOIN hub.session o ON o.device_id = q.device_id"
    " AND o.state NOT IN ('stopped', 'failed') AND o.state <> 'stopping' JOIN ("
    "SELECT e.key, e.value ->> 0 AS state, (e.value ->> 1)::float8 AS at FROM"
    f" jsonb_each(COALESCE(p.reported_states -> '{BEFORE}', '{{}}'::jsonb) || p.reported_states) e"
    " WHERE jsonb_typeof(e.value) = 'array'"
    f" UNION ALL SELECT w.key, '{WORKING}', w.value::float8 FROM jsonb_each(p.worked_at) w) f"
    " ON f.key = o.id::text AND f.state <> o.state WHERE q.device_id = p.device_id OFFSET 0) s"
    " WHERE p.disconnected_at IS NULL AND p.last_heartbeat_at > %s AND s.since < to_timestamp(s.at - %s)"
    " AND (s.state = 'requested' OR (SELECT t.reported_by FROM hub.session_transition t WHERE t.session_id = s.id"
    " ORDER BY t.seq DESC LIMIT 1) = p.device_id) ORDER BY p.device_id, s.id, s.at"
)
"""The open sessions of every connected device that a heartbeat named in another state than the hub reads, more than a
moment after the hub received that state (`requested`: after it placed the session), with both states: what the last
frame said, and when one last said `working` (`device_presence.worked_at`, which also shows a turn that ended again).
Both times are the hub's: of the frame, and of the newest transition (`session.active_at`). A state the hub set itself
is no report of the device and left out.

Its reads follow the open sessions, never what a device names: per device the open sessions on it (the partial index
`session_device_open`), joined with the words of its heartbeats by their text, and, where the states differ for so
long, the newest transition of the session. `worked_at` keeps a session for 2 hours, also one that ended meanwhile, so
a read of the session row for every word - as the statement did at first - cost one read for each session that ended
on the device lately, up to 2,000 per device, which no maximum holds with hundreds of devices. A word that names no
open session of the device is dropped without a read. The words themselves are bounded: a device names at most
`agent_hub.stream.presence.KEPT_SESSIONS` sessions in each of the three places (twice as many from before a connect
until its first frame). `OFFSET 0` keeps the planner from merging the inner query into the outer one, so the words of
each device are unpacked once."""


def unheard(connection: Connection, online_after: datetime, before: Mapping[str, Unheard]) -> dict[str, Unheard]:
    """The reports the connected devices owe the hub, by session: a heartbeat, which does not pass the outbox, showed
    that the session moved on (`moved_on`), and the report of that has not come. A device that has nothing to report
    names its sessions as the hub reads them and owes none. `before`: the last answer, whose `first` stays while the
    hub holds no newer report of the session from the same device, so the time since then is a delay the report has at
    least.

    **A sample that passed it.** Once a sample shows that the outbox passed the report `before` counts from
    (`Unheard.waits`), that report did not wait, and its `first` says nothing of a later one: the hub may keep the state
    it refused the report for, and the outbox may stand still afterwards. So the count of the session begins anew with
    the first frame after that sample that names it further on, and stays as it is until one does.

    **A read that does not find it.** A report of `before` that this read does not find is kept for
    `UNHEARD_KEPT_SECONDS` (`Unheard.missed`) and counts for nothing meanwhile: the connection of its device may have
    dropped for a moment, and a device that connects every few seconds would never be found late otherwise. Found again
    in the same state of the hub and on the same device, it keeps its `first`: the hub held no report since, so the one
    a heartbeat proved then is still owed. A report that came changes `began`, and the count begins anew.

    A heartbeat sent while a report was on its way may arrive after it, so the first `ON_TIME_SECONDS` of a state prove
    nothing. Left out is a device whose samples never came (`hub.device_vm_queue`), since nothing shows then whether its
    outbox passed the report (`Unheard.waits`). A session `before` does not hold begins anew with the time of the
    earliest frame that names it now, after a start of the hub for one.

    One statement however many devices are connected, without JIT as `report_lags`: the planner counts the words of
    every heartbeat as expensive, and compiling the statement anew with every pass costs more than it saves."""
    connection.execute(NO_JIT)
    named: dict[str, tuple[str, datetime, datetime, list[datetime]]] = {}
    for device, session, state, said, at, since, passed in connection.execute(
        UNHEARD_SQL, (online_after, ON_TIME_SECONDS)
    ).fetchall():
        if moved_on(state, said):  # the frames of a session come in the order of their times
            named.setdefault(session, (device, since, passed, []))[3].append(datetime.fromtimestamp(at, UTC))
    found: dict[str, Unheard] = {}
    for session, (device, since, passed, frames) in named.items():
        first, known = frames[0], before.get(session)
        if known is not None and (known.device, known.began) == (device, since):
            if replace(known, passed=passed).waits:
                first = min(first, known.first)
            else:
                first = next((frame for frame in frames if frame > passed), known.first)
        found[session] = Unheard(device, since, first, passed)
    kept = timedelta(seconds=UNHEARD_KEPT_SECONDS)
    for session, known in before.items():
        missed = online_after if known.missed is None else known.missed
        if session not in found and online_after - missed < kept:
            found[session] = replace(known, missed=missed)
    return found


def unheard_lags(found: Mapping[str, Unheard], now: datetime) -> dict[str, timedelta]:
    """How long the oldest report each device owes the hub (`unheard`) waits at least, within the bounds of
    `report_lag`; a device that owes none is missing, and a report the newest read did not find counts for nothing."""
    lags: dict[str, timedelta] = {}
    for owed in found.values():
        if owed.missed is None and owed.waits:
            lags[owed.device] = max(lags.get(owed.device, timedelta(0)), _bounded(now - owed.first))
    return lags


def rests(state: str, depth: int, named: str | None) -> bool:
    """The device names a subagent waiting (`named`) which the hub still reads in its start chain (`state`): it is past
    its start - its first turn ended or waits for the model -, and the reports of that are late. The hub watches no
    resting subagent, so this one is left alone too."""
    return depth > 0 and state in STARTUP and named in WAITING


@dataclass(frozen=True)
class Judged:
    """How the watchdog judges a session it reads in a state (module docstring): the moment the age of the state counts
    from, how far the hub's knowledge of a waiting session's prompts runs behind, whether the device shows the session
    at work (`Heard.works`) or a subagent at rest (`rests`), which ends the judgment, when it last named a waiting
    session at work, how much later the limit of a session that moved on or that no frame names runs out (`held`,
    `Heard.late`), the state the heartbeat named (`named`), and when the last turn of a waiting session ended by its
    device's clock (`ended`, `ENDED_SQL`)."""

    since: datetime
    behind: timedelta = timedelta(0)
    works: bool = False
    worked: datetime | None = None
    held: timedelta = timedelta(0)
    named: str | None = None
    ended: datetime | None = None

    def delivering(self, since: datetime, waited: datetime | None) -> datetime:
        """`delivering_since` as far as the reports reach: `since` holds `held` already, and a prompt that came later
        (`at_terminal`) gets it from its own arrival, not from the start of the wait before it."""
        return delivering_since(since, None if waited is None else waited + self.held)

    def prompt_behind(self, waited: datetime | None) -> timedelta:
        """How far the hub's knowledge of the prompt a waiting session holds since `waited` runs behind: `HELD_SECONDS`
        when the device named the session `working` after the prompt came and after the last turn the hub knows ended -
        a turn the hub holds no report of took the prompt -, else `behind`. That end counts by the device's clock, since
        its report may be late itself and arrive after the next turn (`ended`; at `since` at the latest). A heartbeat
        sent while that turn ended may cross the report of it, so the first `ON_TIME_SECONDS` after it prove nothing;
        the prompt's arrival is the hub's own time and needs no such margin."""
        if waited is None or self.worked is None:
            return self.behind
        ended = self.since if self.ended is None else min(self.ended, self.since)
        taken = self.worked > max(waited, ended + timedelta(seconds=ON_TIME_SECONDS))
        return timedelta(seconds=HELD_SECONDS) if taken else self.behind


def judged(
    connection: Connection,
    session_id: UUID,
    device_id: UUID,
    state: str,
    since: datetime,
    *,
    depth: int = 0,
    now: datetime,
    lags: dict[UUID, timedelta] | None = None,
) -> Judged:
    """The judgment of a session in a watched state, from the heartbeat, the operations and the reports of its device;
    `lags` keeps the delay of each device for the pass. Any other state, and `stopping`, counts from `since`."""
    if state == STOPPING or (state not in MAX_SECONDS and state not in WAITING):
        return Judged(since)
    said = heard(connection, device_id, session_id, now)
    if said.works or rests(state, depth, said.named):
        return Judged(since, works=True, named=said.named)
    lags = {} if lags is None else lags
    if device_id not in lags:
        lags[device_id] = report_lag(connection, device_id, now)
    lag = lags[device_id]
    late = said.late or timedelta(0)
    held = timedelta(seconds=HELD_SECONDS) if moved_on(state, said.named) else late
    if state in WAITING:
        # read only where a heartbeat named the session at work: without one the end of its last turn decides nothing
        found = None if said.worked is None else connection.execute(ENDED_SQL, (session_id,)).fetchone()
        ended = None if found is None else cast(datetime, found[0])
        return Judged(since, behind=max(held, lag), worked=said.worked, named=said.named, ended=ended)
    # the limit stands still from an operation on too: it may be younger than the newest complete heartbeat
    counted = judged_since(state, since, worked_since(connection, session_id, state, since, now), max(lag, late))
    return Judged(max(counted, since + held), held=held, named=said.named)


def _evidence(
    connection: Connection, session_id: UUID, now: datetime
) -> tuple[tuple[UUID, str, datetime], Judged] | None:
    """The device, state and `since` of a session on a device as read without a lock (`PLACED_SQL`), with its judgment
    (`judged`); None for a session without a device. `handle` reads it before the audit
    lock, so no statement of it runs under that lock, and uses it only when the locked row still shows the same."""
    row = connection.execute(PLACED_SQL, (session_id,)).fetchone()
    if row is None or row[0] is None:
        return None
    device, state, since = cast(UUID, row[0]), cast(str, row[1]), cast(datetime, row[2])
    return (device, state, since), judged(connection, session_id, device, state, since, depth=row[3], now=now)


def _locked(connection: Connection, task_id: UUID, session_id: UUID, now: datetime) -> tuple[TaskRow, Watched] | None:
    """The task and the session, both locked `SKIP LOCKED`; None when another writer holds one of them. `now`: the time
    what the heartbeats said is judged by."""
    task = connection.execute(
        "SELECT id, org_id, wg_id, owner_id, state, state_reason FROM hub.task WHERE id = %s"
        " FOR NO KEY UPDATE SKIP LOCKED",
        (task_id,),
    ).fetchone()
    if task is None:
        return None
    found = connection.execute(
        f"SELECT s.id, s.device_id, s.state, {SINCE_SQL}, s.depth, {HOLDS_SQL}, {QUOTA_PAUSED}, {NEWEST_SQL}"
        f", {HEARD_NOW} FROM hub.session s WHERE s.id = %s"
        " FOR NO KEY UPDATE SKIP LOCKED",
        (list(HOLDING_REASONS), session_id),
    ).fetchone()
    if found is None:
        return None
    row = cast(tuple[UUID, UUID, str, datetime, int, bool, bool, datetime | None], found[:-1])
    return TaskRow(*task), Watched(*row, heard=Heard.of(found[-1], now))


def at_terminal(state: str, depth: int, waited: datetime | None) -> bool:
    """A main session that started without a first prompt and waits in its terminal for the person (KONZEPT E-56,
    `POST /v1/tasks` with `start`): `prompt_delivering` with no prompt of the queue to deliver. Its start is done;
    nothing stalls, however long the person takes to type."""
    return state == PROMPT_DELIVERING and depth == 0 and waited is None


def delivering_since(since: datetime, waited: datetime | None) -> datetime:
    """Since when a delivery runs: the later of the state's start and the arrival of the prompt it waits for (a session
    that waited at its terminal, `at_terminal`, starts a delivery only when a prompt reaches it)."""
    return since if waited is None or waited < since else waited


GUARD_FACTOR = 3
"""The guard of `monitor_runs` holds a `resuming` session at most this many times `MAX_SECONDS['resuming']` after its
resume began (3600 s): a run needs only the VM, not the agent, so ok runs never prove the agent ready."""
RUNS_OK_SQL = (
    "SELECT (SELECT t.state = 'resuming' AND t.reason IS NULL FROM hub.session_transition t WHERE t.session_id = %s"
    " ORDER BY t.seq DESC LIMIT 1) AND EXISTS (SELECT 1 FROM hub.monitor_run r JOIN hub.task t ON t.id = r.task_id"
    f" WHERE r.session_id = %s AND r.state = 'ok' AND r.reported_at > %s AND r.reported_at > %s AND {monitors.ACTIVE})"
)
"""The session's newest transition is a `resuming` without a reason (a runner before ADR-1495 section 7), and a monitor
run on the session reported `ok` after its resume began and within the last `MAX_SECONDS['resuming']`, while its task's
monitor may run (`monitor_runs`)."""


def monitor_runs(connection: Connection, task_id: UUID, session_id: UUID, since: datetime, now: datetime) -> bool:
    """A `resuming` main session of a runner before the fix whose VM demonstrably runs (ADR-1495 section 7): its newest
    transition is the `resuming` without a reason that such a runner's `prompts.wake.wake_vm` sent - it left the session
    `resuming` although its agent was ready -, no prompt of the queue routed to the session is still undelivered, a run
    of its task's active monitor on this very session was reported `ok` after the resume began (`since`) and within the
    last `MAX_SECONDS['resuming']`, and the resume began less than `GUARD_FACTOR` x `MAX_SECONDS['resuming']` ago.

    A fixed runner names its resume for a wake (`platform_wake`, or another wake reason), so its `resuming` that does
    not end is a real stall and is ended as any other. A fixed runner also resumes without a reason for a prompt of the
    queue (a person's prompt to a suspended session); that resume waits for the prompt's delivery, so a session that
    holds an undelivered prompt is never guarded (`undelivered_since`) - an older runner's `wake_vm` resume for a
    monitor run carries none and stays covered. Every resume past the bound is ended as well, since a run needs only
    the VM, not the agent - the automatic next attempt then heals it."""
    if since <= now - timedelta(seconds=GUARD_FACTOR * MAX_SECONDS[RESUMING]):
        return False
    recent = now - timedelta(seconds=MAX_SECONDS[RESUMING])
    found = connection.execute(RUNS_OK_SQL, (session_id, session_id, since, recent)).fetchone()
    if found is None or not found[0]:
        return False
    return undelivered_since(connection, task_id, session_id) is None


def _due(connection: Connection, task: TaskRow, found: Watched, now: datetime) -> bool:
    """The locked session is still to be ended now (module docstring); what the hub's knowledge of a waiting session
    runs behind (`Watched.judgment`) was read before the locks (`_evidence`)."""
    # the guard counts from the real beginning of the resume: an operation since moves the limit, never its bound
    began = found.began_at
    if found.state == RESUMING and found.depth == 0 and monitor_runs(connection, task.id, found.id, began, now):
        return False
    if found.state in WAITING:
        if found.holds:  # a quota or credit pause began since the candidates were read
            return False
        if found.quota_paused and credit.exhausted(connection, task.org_id, now):
            # credit first (ADR-081 section 4 point 6): the quota wait was lifted, but the device keeps the session
            # suspended while the organization's credit is used up
            return False
        waited = undelivered_since(connection, task.id, found.id)
        behind = timedelta(0) if found.judgment is None else found.judgment.prompt_behind(waited)
        return lost_prompt(waited, found.since, now, behind)
    if found.state == PROMPT_DELIVERING and found.depth == 0:
        # read again under the lock: a prompt routed meanwhile makes the waiting start a delivery that must end
        waited = undelivered_since(connection, task.id, found.id)
        judgment = found.judgment or Judged(found.since)
        delivering = judgment.delivering(found.since, waited)
        return not at_terminal(found.state, 0, waited) and overdue(found.state, delivering, now)
    return overdue(found.state, found.since, now)


TASK_SQL = "SELECT id, org_id, wg_id, owner_id, state, state_reason FROM hub.task WHERE id = %s"
"""The task as `_elsewhere` reads it, without a lock, by its primary key."""
PLACED_SQL = f"SELECT s.device_id, s.state, {SINCE_SQL}, s.depth FROM hub.session s WHERE s.id = %s"
"""The session as `_elsewhere` reads it, without a lock, by its primary key and the one of its transitions."""


def _elsewhere(connection: Connection, task_id: UUID, session_id: UUID, now: datetime) -> UUID | None:
    """The device of a session that got no VM there within `PLACE_SECONDS` while another device has room for it now
    (module docstring, "A start that gets no VM"); None otherwise. Read before the audit lock and the rows, like
    `prompts.move_plan`: `handle` ends the session only when it still waits on this device under its locks, and the
    attempt is placed by a judgment of its own."""
    row = connection.execute(PLACED_SQL, (session_id,)).fetchone()
    if row is None or row[0] is None or not unplaced(row[1], row[2], now):
        return None
    device = cast(UUID, row[0])
    if not announced(connection, device, START_CONFIRMED):
        return None  # an older runner may still start what the hub ended: it keeps the long limit
    task = TaskRow(*cast(tuple[Any, ...], connection.execute(TASK_SQL, (task_id,)).fetchone()))
    if row[3] == 0:
        found = reschedule.elsewhere(connection, task, device, now, binding.online_window())
    else:
        plan = child_retry.planned(connection, task, session_id, now, reason=STALLED)
        found = plan is not None and child_retry.elsewhere(connection, task, plan, now)
    return device if found else None


WAITS_SQL = f"SELECT s.device_id, s.state, {SINCE_SQL}, s.wg_id, s.join_vm_id FROM hub.session s WHERE s.id = %s"
"""The session as `_full` reads it, without a lock, by its primary key and the one of its transitions."""


def _full(connection: Connection, task_id: UUID, session_id: UUID, now: datetime) -> UUID | None:
    """The device that did not take a session up within `PLACE_SECONDS` and has no room for it now (module docstring,
    "A start that only waits for room"); None otherwise, also for a session in `vm_assigning`, for one that joins a
    running VM, which needs no room, and for an older runner, which may still start what the hub ended. The session
    itself reserves nothing there any more (`agent_hub.scheduler.diskroom.PENDING`). Read before the locks, as
    `_elsewhere`."""
    row = connection.execute(WAITS_SQL, (session_id,)).fetchone()
    if row is None or row[0] is None or row[1] != REQUESTED or not unplaced(row[1], row[2], now) or row[4] is not None:
        return None
    device = cast(UUID, row[0])
    if not announced(connection, device, START_CONFIRMED):
        return None
    found = load.candidates(connection, row[3], now, binding.online_window())
    own = next((item for item in found if item.device_id == str(device)), None)
    if own is None:
        return None
    program = sessionvms.program_of(connection, task_id, session_id)
    return device if replace(own, program=program).fit().level == 0 else None


def _again(
    connection: Connection,
    task: TaskRow,
    found: Watched,
    now: datetime,
    effects: Effects,
    *,
    room_beside: UUID | None,
    full: UUID | None,
    move: room.Plan | None,
) -> bool:
    """Start a session that did not come up on its device again (module docstring, "A start that gets no VM", "A start
    that only waits for room" and "A subagent whose start does not end"); False when it is not that long, or when no
    attempt would follow: then `handle` ends it as any other. `room_beside`: the device another one has room beside
    (`_elsewhere`); `full`: the device that has no room for it (`_full`)."""
    waits = full == found.device_id and found.state == REQUESTED
    early = (waits or room_beside == found.device_id) and unplaced(found.state, found.since, now)
    late = overdue(found.state, found.since, now)
    row = SessionRow(found.id, task.id, found.device_id, found.state)
    if found.depth > 0 and (early or late) and found.state != STOPPING:
        reason = child_retry.REASON if waits else STALLED
        attempt = child_retry.planned(connection, task, found.id, now, reason=reason)
        if attempt is None:
            return False
        record(connection, task, row, FAILED, reason, at=now, received_at=now, actor=HUB, effects=effects, derive=False)
        child_retry.start(connection, task, attempt, now, effects)
    elif found.depth == 0 and (early or late) and found.state in PLACE_SECONDS:
        reason = retry.REASON if waits else STALLED
        refused = retry.planned(connection, task, found.id, now) if waits else None
        plan = None
        if refused is None:
            # also a session that waits for room without a prompt to carry over (started for a terminal), which gets no
            # attempt of a refusal: its end and its attempt name the room all the same
            plan = recovery.planned(connection, task, found.id, STALLED, was=found.state, now=now, placing=True)
            if plan is None:
                return False
            plan = replace(plan, cause=reason)
        record(connection, task, row, FAILED, reason, at=now, received_at=now, actor=HUB, effects=effects, derive=False)
        if refused is not None:
            retry.start(connection, task, refused, effects)
        elif plan is not None:
            recovery.start(connection, task, found.id, plan, now=now, effects=effects, wait=plan.held)
        prompts.carry_over(connection, task, found.id, now, effects, by_device=False, create=False, plan=move)
    else:
        return False
    effects.hint(found.device_id, RECONCILE_HINT, {})
    LOG.warning(
        "session_replaced session_id=%s device=%s state=%s since=%s",
        found.id,
        found.device_id,
        found.state,
        found.since.isoformat(),
    )
    return True


def _weighed(found: Watched, read: tuple[UUID, str, datetime], judgment: Judged, now: datetime) -> Watched | None:
    """The locked session with what was read of it before the locks (`_evidence`); None when it moved on or its device
    said something else since: the next pass judges it anew."""
    if (found.device_id, found.state, found.since) != read:
        return None
    said = found.heard or Heard()
    if found.state != STOPPING and (said.named != judgment.named or said.works):
        return None
    # the newest operation as the locked row shows it: one registered since the evidence was read counts too, here
    # without the delay of the device's reports or of its complete heartbeats, which the next pass adds (`judged`)
    worked = proved_at(found.state, found.since, found.worked, now)
    return replace(found, since=max(judgment.since, worked), judgment=judgment, began=found.since)


def handle(connection: Connection, task_id: UUID, session_id: UUID, now: datetime, effects: Effects) -> bool:
    """End one stalled session (module docstring); whether it ended. `AuditHeld` when the audit lock stays held longer
    than `brief_audit_lock` waits, `psycopg.errors.LockNotAvailable` for a later lock: the caller rolls back."""
    # what may be read before the locks: the room of a session without a VM on another device, and of the next session
    # of one a move released (ADR-631, `prompts.move_plan`)
    evidence = _evidence(connection, session_id, now)
    if evidence is not None and evidence[1].works:
        return False
    beside = _elsewhere(connection, task_id, session_id, now)
    full = _full(connection, task_id, session_id, now)
    planned = prompts.move_plan(connection, session_id, now)
    brief_audit_lock(connection)
    locked = _locked(connection, task_id, session_id, now)
    if locked is None:
        return False
    task, found = locked
    if evidence is not None:
        weighed = _weighed(found, *evidence, now)
        if weighed is None:
            return False
        found = weighed
    if _again(connection, task, found, now, effects, room_beside=beside, full=full, move=planned):
        return True
    if not _due(connection, task, found, now):
        return False
    row = SessionRow(found.id, task.id, found.device_id, found.state)
    if found.state == STOPPING:
        record(connection, task, row, STOPPED, STALLED, at=now, received_at=now, actor=HUB, effects=effects)
        # a session a move released (ADR-631): its end creates the next session on the device with room, unless a
        # person asked to stop it (then none follows)
        prompts.carry_over(connection, task, found.id, now, effects, by_device=False, plan=planned)
    else:
        plan = None
        if found.depth == 0:
            plan = recovery.planned(connection, task, found.id, STALLED, was=found.state, now=now)
        record(
            connection, task, row, FAILED, STALLED, at=now, received_at=now, actor=HUB, effects=effects, derive=not plan
        )
        if plan is not None:
            # a person waits for the answer to an undelivered prompt: the attempt starts at once
            waiting = found.state in WAITING
            recovery.start(connection, task, found.id, plan, now=now, effects=effects, wait=not waiting)
        prompts.carry_over(connection, task, found.id, now, effects, by_device=False, create=plan is None, plan=planned)
    effects.hint(found.device_id, RECONCILE_HINT, {})
    LOG.warning("session_stalled session_id=%s state=%s since=%s", found.id, found.state, found.since.isoformat())
    return True


def run(context: Any) -> int:
    """One pass (module docstring); the number of sessions ended."""
    with transaction(context.pool) as connection:
        now = context.clock()
        found = connection.execute(
            _WATCHED,
            (
                list(MAX_SECONDS),
                list(WAITING),
                list(HOLDING_REASONS),
                now - timedelta(seconds=PROMPT_SECONDS),  # only sessions waiting that long need their prompts read
                load.online_after(now, context.config.device_online_seconds),
            ),
        ).fetchall()
        waits = {
            session_id: undelivered_since(connection, task_id, session_id)
            for session_id, task_id, state, _since, depth, _device in found
            if state in WAITING or (state == PROMPT_DELIVERING and depth == 0)
        }
    ended = 0
    lags: dict[UUID, timedelta] = {}  # read once per device and pass
    for session_id, task_id, state, since, depth, device_id in found:
        if state in WAITING:
            due = lost_prompt(waits[session_id], since, now)
        elif state == RESUMING and depth == 0 and overdue(state, since, now):
            with transaction(context.pool) as connection:
                due = not monitor_runs(connection, task_id, session_id, since, now)
        else:
            waited = waits.get(session_id)
            late = overdue(state, delivering_since(since, waited), now) and not at_terminal(state, depth, waited)
            due = late or unplaced(state, since, now)
        if due:
            # before any lock: a session its device names at work or that requested an operation works, and a device
            # whose reports run behind is judged only as far as they reach
            with transaction(context.pool) as connection:
                judgment = judged(connection, session_id, device_id, state, since, depth=depth, now=now, lags=lags)
            waited = waits.get(session_id)
            if judgment.works:
                due = False
            elif state in WAITING:
                due = lost_prompt(waited, since, now, judgment.prompt_behind(waited))
            elif judgment.since != since:
                counted = judgment.delivering(judgment.since, waited)
                late = overdue(state, counted, now) and not at_terminal(state, depth, waited)
                due = late or unplaced(state, judgment.since, now)  # `handle` judges it again under its locks
        if not due:
            continue
        effects = Effects()
        try:
            with transaction(context.pool) as connection:
                ended += handle(connection, task_id, session_id, context.clock(), effects)
        except AuditHeld:
            LOG.info("watchdog.held session=%s lock=audit", session_id)  # rolled back; the next pass begins again
            return ended
        except psycopg.errors.LockNotAvailable:
            LOG.info("watchdog.held session=%s lock=row", session_id)  # rolled back; the next pass takes it again
            continue
        effects.flush()
    return ended
