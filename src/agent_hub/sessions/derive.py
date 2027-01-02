"""The session state machine and the derived task state (02-data-model.md section 2.4.1).

**Session states.** The allowed transitions are one table for hub and runner (`TRANSITIONS`, a copy of
`contracts/enums/session-states.json` `transitions`, which equals `agent_runner.sessions.records.allowed`; HOT-44,
`tests/platform/contracts/test_session_transitions.py` keeps the three equal):

- start-up runs `requested` → `vm_assigning` → `vm_ready` → `sandbox_ready` → `agent_starting` → `prompt_delivering`;
  a runner may skip start-up steps forward (e.g. no `vm_assigning` when the VM of the workgroup is already running),
  never go back into the chain;
- every state that is not final and not `stopping` may move to `working`, `idle`, `suspended`, `resuming`,
  `stopping`, `stopped` or `failed`: the runner reports what happened on its device, also a credit or quota pause of
  a running turn (`working` → `suspended`), a resumed agent that comes back without a prompt (`resuming` → `idle`) or
  a pause while a start was on its way;
- `stopping` only ends (`stopped`, `failed`); `stopped` and `failed` are final: a report after them is a refused
  transition. Reporting the current state again is no transition (`SAME`).

A refused transition leaves the runner's state unknown to the hub; the runner then reports its full current state
(`session_transition` with `resync`, HOT-44), which `resync_step` takes from every state that has not begun to end.

**Task state** (`task_state`, ADR-4759). A `closed` task stays closed (only a user leaves it, by a follow-up prompt).
Otherwise the parts of the task decide (`agent_hub.sessions.work`), in this order:

1. a part works - a turn runs, or a machine is busy with an operation - ⇒ `working`;
2. the main session (the newest session of depth 0) has no place: none exists, it is `requested` without a device, or
   it is live and interrupted because its device failed (ADR-087 section 2) ⇒ `scheduling` with the scheduler's reason
   or `device_failed`;
3. the main session starts or resumes ⇒ `starting`;
4. the hub cannot know about a part ⇒ `unknown`: the device that carries it does not answer (`device_silent`, since the
   device went away), or the runner of a test does not report whether it runs (`test_unreported`, since the request);
5. a part waits ⇒ `pending` with the cause of the oldest wait as its reason, since that wait began; the wait for the
   continuation of a refused turn (`model_retry`) is that reason only when nothing else waits (below);
6. the main session `failed` ⇒ `failed` with the session's reason (a follow-up prompt creates a new main session, so
   a failed main session is never "retry pending");
7. else ⇒ `idle`: the turn ended and the task waits for a person.

So a wait is never `working` (E-106), and a task whose main session ended its turn while a subagent, a review, a test
run or a wait for checks goes on is never `idle`. Every part that waits or is unknown stands in `hub.task.waits`
beside the state, also while another part works. An instruction that waits behind a subagent that stands still
(`instruction_waits_sql`, ADR-4686) and a subagent whose access order names no access because none exists are no part:
nothing of them goes on by itself, so the task is `idle` and its attention record names what holds it.

A failed main session counts as `idle` in step 6 when it
only rests (`MainSession.rests`, addendum of 2026-12-14 to ADR-076): it failed `agent_exited` after its
turn had ended, or the hub's watchdog ended it `stalled` in a resume that began after its turn had ended
(`agent_hub.sessions.recovery.resume_stalled`, task 01a29cae of 2026-12-22), and nothing of it is open, so the task
is `idle` like after any ended turn and its next prompt, or a conflict notice of the pull request watch
(`agent_hub.contexts.watch`), starts the new main session.
A due run of the task's monitor starts one as well (`agent_hub.monitorops.placement`, ADR-940 section 3), unless a
person stopped the session or the monitor itself had started it; no other wake-up starts one yet (the addendum lists
the open kinds).

**A stop by the model provider.** An `idle` task whose live session ended its last turn because the model provider
refused the request carries that as its reason (`MODEL_STOP_REASONS`, `model_stop_sql`, ADR-4581): the runner
reports the `idle` transition of such a turn with the reason `model_<class>` (`MODEL_STOPS`), and the stop holds
until that session works again. The task's `state_at` is the time of the stop. While the platform continues the turn by
itself (ADR-4686) the task waits like any other: `pending` with the reason `model_retry`, since the stop, and the
attention record `blocked/model_retry` names the time. Once nothing continues it the task is `idle` with the class of
the stop, and the record asks a person (`needs_decision/model_refused`, `agent_hub.attention.derive`). The hub's own
continuation, its bounds and its notices take a task that stands still after a stop in both states (`stands_still`,
`agent_hub.sessions.model_wake`), and read the class of the stop from the session's transitions, never from the task.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from agent_hub.sessions import work
from agent_hub.sessions.work import Parts, parts_sql

STARTUP, RESUMING, MODEL_STOPS = work.STARTUP, work.RESUMING, work.MODEL_STOPS
RUNNING_OPERATIONS = work.RUNNING_OPERATIONS
"""The states of an operation that is not decided or not ended; its end wakes the session that requested it. Whether
one of them is work says `agent_hub.sessions.work` alone."""
WORKING, IDLE, SUSPENDED = "working", "idle", "suspended"
STOPPING, STOPPED, FAILED = "stopping", "stopped", "failed"
STATES = (*STARTUP, WORKING, IDLE, SUSPENDED, RESUMING, STOPPING, STOPPED, FAILED)
FINAL = frozenset({STOPPED, FAILED})
ENDING = frozenset({STOPPING, STOPPED, FAILED})
"""States after which a follow-up prompt needs a new main session."""
SAME, ALLOWED, REFUSED = "same", "allowed", "refused"


def _targets(current: str) -> tuple[str, ...]:
    """The states `current` may move to (module docstring), in the order of `STATES`."""
    if current in FINAL:
        return ()
    if current == STOPPING:
        return (STOPPED, FAILED)
    later = STARTUP[STARTUP.index(current) + 1 :] if current in STARTUP else ()
    return tuple(state for state in STATES if state in later or (state not in STARTUP and state != current))


TRANSITIONS: dict[str, tuple[str, ...]] = {state: _targets(state) for state in STATES}
"""The allowed transitions per state (a copy of `contracts/enums/session-states.json` `transitions`, HOT-44)."""

SCHEDULING, STARTING, CLOSED = "scheduling", "starting", "closed"
PENDING, UNKNOWN = "pending", "unknown"
"""The task waits for something other than a person, and the hub cannot know what the task does (ADR-4759)."""
INTERRUPTED_SQL = (
    "(interrupted_at IS NOT NULL AND (interruption_ended_at IS NULL OR interruption_ended_at < interrupted_at))"
)
"""SQL over a `hub.session` row: it is interrupted now (ADR-087 section 2)."""


CUT_REASONS = frozenset({"device_restart", "vm_lost"})
"""Reasons with which the runner ends a running turn because the session's VM stopped or vanished under it
(`working` -> `idle` -> `suspended`, `agent_runner.sessions.service.vms_stopped` and `vm_lost`): the turn did not end,
the platform cut it off."""
OPEN_OPERATIONS = ("received", "accepted", "executing")
"""Operation states that are not final (`hub.operation.state`)."""
MODEL_STOP_REASONS = frozenset(MODEL_STOPS.values())


def _quoted(values: tuple[str, ...] | frozenset[str]) -> str:
    return ", ".join(f"'{value}'" for value in sorted(values))


INSTRUCT = "subagent.instruct"
ACCESS_UNAVAILABLE = "model_access_unavailable"
"""The reason of an access order that names no access because none exists (`agent_hub.models.access.UNAVAILABLE`)."""


def instruction_waits_sql(operation: str) -> str:
    """SQL, a boolean over a running `hub.operation` row aliased `operation`: it is an instruction to a subagent that
    waits instead of running (ADR-4686), so it is no work (KONZEPT E-106). The parent's device hands an instruction over
    only once the subagent takes it: not while the turn before it waits for the provider (`continued_stop_sql`), and not
    to a suspended subagent whose access order names no access. Once it is handed over the subagent itself works or is
    on its way to work, which counts as before.

    The operation's row does not name its subagent (its parameters are sealed), so every subagent of the requesting
    session is looked at: while one of them stands still, an instruction to another one that rests counts from the
    moment that one starts to work, seconds later. The lookup asks for one row (`LIMIT 1`), so no plan hashes the
    sessions."""
    return (
        f"({operation}.type = '{INSTRUCT}' AND (SELECT true FROM hub.session c"
        f" WHERE c.parent_session_id = {operation}.session_id"
        f" AND ((c.state IN ('{IDLE}', '{SUSPENDED}') AND {continued_stop_sql('c.id')})"
        f" OR (c.state = '{SUSPENDED}' AND EXISTS (SELECT 1 FROM hub.session_access q WHERE q.session_id = c.id"
        " AND q.kind IS NULL AND q.wait IS NOT NULL))) LIMIT 1) IS TRUE)"
    )


def unserved_subagents_sql(task: str) -> str:
    """SQL, a subquery of exactly one row `(missing_since, instruction_until)` about the subagents of the task whose ID
    is the SQL expression `task` that stand still because their access order names no access and waits (ADR-4686):

    - `missing_since`: since when the first of them waits for an access that does not exist (`cause.since` of its
      order), NULL without one. Only a subagent with something left to do counts: its turn ended with a refusal the
      platform continues after at a time (a refused sign-in is `needs_decision/model_refused` with a notice of its own,
      `agent_hub.models.refused_login`), or it is suspended and an instruction of its parent waits for it.
    - `instruction_until`: until when the first suspended one with such an instruction waits for an access that is used
      up, NULL without one."""
    timed = _quoted(MODEL_STOP_REASONS - {MODEL_STOPS["billing_error"], MODEL_STOPS["authentication_failed"]})
    running = ", ".join(repr(state) for state in RUNNING_OPERATIONS)
    return (
        f"(SELECT min(y.since) FILTER (WHERE y.missing AND (y.stop IN ({timed}) OR (y.stop IS NULL AND y.instructed)))"
        " AS missing_since, min(y.until) FILTER (WHERE NOT y.missing AND y.instructed) AS instruction_until"
        " FROM (SELECT COALESCE((q.cause ->> 'since')::timestamptz, q.decided_at) AS since,"
        " (q.wait ->> 'until')::timestamptz AS until,"
        f" COALESCE(q.cause ->> 'reason' = '{ACCESS_UNAVAILABLE}', false) AS missing,"
        f" (SELECT CASE WHEN n.state = '{IDLE}' THEN n.reason END FROM hub.session_transition n"
        f" WHERE n.session_id = c.id AND (n.state = '{WORKING}' OR (n.state = '{IDLE}'"
        f" AND n.reason IN ({_quoted(MODEL_STOP_REASONS)}))) ORDER BY n.seq DESC LIMIT 1) AS stop,"
        f" c.state = '{SUSPENDED}' AND (SELECT true FROM hub.operation i WHERE i.task_id = c.task_id"
        f" AND i.state IN ({running}) AND i.type = '{INSTRUCT}' AND i.session_id = c.parent_session_id"
        " ORDER BY i.created_at DESC, i.id DESC LIMIT 1) IS TRUE AS instructed"
        " FROM hub.session c JOIN hub.session_access q ON q.session_id = c.id"
        f" WHERE c.task_id = {task} AND c.depth > 0 AND c.state IN ('{IDLE}', '{SUSPENDED}')"
        " AND q.kind IS NULL AND q.wait IS NOT NULL) y)"
    )


def derivation_sql(task: str) -> str:
    """SQL, the four JSON columns the state of the task whose ID is the SQL expression `task` is derived from: its main
    session (`[state, state_reason, placed, interrupted, id]`, NULL for none), its live sessions and its running
    operations (`agent_hub.sessions.work.parts_sql`), and the stop by the model provider that holds it
    (`[reason, received_at, session, subagent]`, NULL for none; `subagent`: for a refused login the newest subagent that
    rests with one, which the runner continues, `agent_hub.sessions.work.LOGIN_STOP`, else NULL). One read in the
    statement of the caller, by indexes, however many sessions and ended operations the task has."""
    return (
        f"(SELECT jsonb_build_array(m.state, m.state_reason, m.device_id IS NOT NULL, {INTERRUPTED_SQL}, m.id)"
        f" FROM hub.session m WHERE m.task_id = {task} AND m.depth = 0"
        " ORDER BY m.created_at DESC, m.id DESC LIMIT 1),"
        f" {parts_sql(task)},"
        f" (SELECT jsonb_build_array(z.reason, z.received_at, z.id, CASE WHEN z.reason = '{work.LOGIN_STOP}' THEN"
        # the row keeps the stop's reason through a pause (`agent_hub.sessions.transitions._STOP_KEPT`)
        f" (SELECT c.id FROM hub.session c WHERE c.task_id = {task} AND c.depth > 0"
        f" AND c.state IN ('{IDLE}', '{SUSPENDED}') AND c.state_reason = '{work.LOGIN_STOP}'"
        f" ORDER BY c.created_at DESC, c.id DESC LIMIT 1) END) FROM {model_stop_sql(task)} z)"
    )


def model_stop_sql(task: str) -> str:
    """SQL, a subquery of at most one row `(reason, received_at, id)`: the newest stop by the model provider that still
    holds a live session of the task whose ID is the SQL expression `task`, with the time the hub received it and that
    session (module docstring). A session's stop holds while the newest of its
    transitions that is `working` or an `idle` with a reason of `MODEL_STOP_REASONS` is such an `idle`: a pause or a
    resume after the stop does not end it, the next turn does. Only the task's sessions that rest are looked at, each by
    the newest entries of its own transitions (`session_transition_pkey`), in the caller's statement."""
    stops = _quoted(MODEL_STOP_REASONS)
    return (
        "(SELECT x.reason, x.received_at, q.id FROM hub.session q CROSS JOIN LATERAL"
        " (SELECT n.state, n.reason, n.received_at"
        f" FROM hub.session_transition n WHERE n.session_id = q.id AND (n.state = '{WORKING}'"
        f" OR (n.state = '{IDLE}' AND n.reason IN ({stops}))) ORDER BY n.seq DESC LIMIT 1) x"
        f" WHERE q.task_id = {task} AND q.state IN ('{IDLE}', '{SUSPENDED}') AND x.state = '{IDLE}'"
        " ORDER BY x.received_at DESC, q.id DESC LIMIT 1)"
    )


def held_stop_sql(session: str) -> str:
    """SQL, a scalar subquery: the stop by the model provider that still holds the session whose ID is the SQL
    expression `session`, NULL without one. The rule of `model_stop_sql` for one session: the newest of its transitions
    that is `working` or an `idle` with a reason of `MODEL_STOP_REASONS` decides, read from the newest entries of its
    own transitions (`session_transition_pkey`) over its whole history. The same text as
    `agent_hub.sessions.transitions._STOP_HELD`, which writes the session row by it (a test holds the two together)."""
    return (
        "(SELECT x.reason FROM (SELECT n.state, n.reason FROM hub.session_transition n"
        f" WHERE n.session_id = {session}"
        f" AND (n.state = '{WORKING}' OR (n.state = '{IDLE}' AND n.reason IN"
        f" ({_quoted(MODEL_STOP_REASONS)}))) ORDER BY n.seq DESC LIMIT 1) x"
        f" WHERE x.state = '{IDLE}')"
    )


MAIN_STOP_STATES = (IDLE, SUSPENDED, RESUMING)
"""The states in which a main session rests or comes back between a turn the model provider refused and its next turn
(`agent_hub.sessions.transitions._STOP_KEPT`): only there `main_stop_sql` names a stop. A session that works runs its
next turn, a start-up state begins a start, and an ended session has no last turn anybody waits for."""


def main_stop_sql(task: str) -> str:
    """SQL, a scalar subquery: the class of the refusal (`MODEL_STOP_REASONS`) when the last turn of the main session of
    the task whose ID is the SQL expression `task` was refused by the model provider, NULL otherwise - no main session,
    one in a state outside `MAIN_STOP_STATES`, or one whose last turn was not refused. The main session is the newest
    session of depth 0 (`agent_hub.sessions.rows`, `main_session_id`), found in the order of the index `session_task`;
    its stop is `held_stop_sql`, whatever reason its row names: a pause for model quota, credit or the cost bound and
    the wake of a resume name their own reason on the row while the refusal of the last turn still holds. `main_stop`
    of `GET /v1/tasks/{task}` (`agent_hub.tasks.read`, ADR-4581 section 2)."""
    return (
        f"(SELECT {held_stop_sql('m.id')} FROM (SELECT s.id, s.state FROM hub.session s"
        f" WHERE s.task_id = {task} AND s.depth = 0 ORDER BY s.created_at DESC, s.id DESC LIMIT 1) m"
        f" WHERE m.state IN ({_quoted(MAIN_STOP_STATES)}))"
    )


def moded_sql(task: str) -> str:
    """SQL, a boolean: a person put the task whose ID is the SQL expression `task` into the working mode whose own
    driver wakes its main session. The wakes, bounds and repeated instructions of ADR-4685 leave such a task as it was
    (one lookup by the primary key of `hub.task_mode`); they need neither the mode nor any setting."""
    return (
        f"EXISTS (SELECT 1 FROM hub.task_mode moded WHERE moded.task_id = {task} AND moded.mode = 'coordinator'"
        " AND moded.state = 'on')"
    )


def continued_stop_sql(session: str) -> str:
    """SQL, a boolean: the newest turn of the session whose ID is the SQL expression `session` was ended by a refusal
    of the model provider the platform continues after (every class of `MODEL_STOPS` but the want of credit)."""
    billing = MODEL_STOPS["billing_error"]
    return (
        f"COALESCE((SELECT n.state = '{IDLE}' AND n.reason <> '{billing}' FROM hub.session_transition n"
        f" WHERE n.session_id = {session} AND (n.state = '{WORKING}' OR (n.state = '{IDLE}'"
        f" AND n.reason IN ({_quoted(MODEL_STOP_REASONS)}))) ORDER BY n.seq DESC LIMIT 1), false)"
    )


RETRY_STARTS_S = int(work.RETRY_STARTS.total_seconds())
"""How long after its named time a continuation still counts as due: the device hands it over, and the turn is reported,
within this time. After it the device was silent past its bound, and nothing says any more that the turn goes on. The
wait `model_retry` of a session follows the same bound (`agent_hub.sessions.work.RETRY_STARTS`)."""


def retry_until_sql(now: str) -> str:
    """SQL, an aggregate over rows of `hub.session`: the earliest continuation of a turn a model error ended that the
    runner scheduled for a live session (`retry_wait_until`, the item `session_wait` with the cause `model_retry`) or
    the hub planned (`agent_hub.sessions.model_wake`) and that has not passed at the SQL expression `now`, NULL without
    one. One whose time passed at most `RETRY_STARTS_S` ago starts at this moment: it is named with the end of that
    time, so the record does not turn into a wait for a person between the named time and the turn (KONZEPT E-106).
    A runner restarted during the wait never reports its end, so a time that passed longer ago is none. The rule of
    `retry_at` of `GET /v1/tasks/{task}` (`agent_hub.tasks.read.stop_facts`), which names it whatever record wins
    (ADR-4581); the wait `model_retry` of a session, and with it the record `blocked/model_retry`, follows the same rule
    (`agent_hub.sessions.work`)."""
    starts = f"interval '{RETRY_STARTS_S} seconds'"
    return (
        f"min(CASE WHEN retry_wait_until > {now} THEN retry_wait_until ELSE retry_wait_until + {starts} END)"
        f" FILTER (WHERE state NOT IN ('stopped', 'failed') AND retry_wait_until > {now}::timestamptz - {starts})"
    )


def failover_cut_sql(failover_of: str) -> str:
    """SQL: the session whose `failover_of` column is `failover_of` (qualified, e.g. `s.failover_of`) continues a turn
    cut on a device short of room (ADR-631 section 6 step 4): the session it continues answered the release request
    `cutting`. Read wherever `failover_of` is read; the hub's attempts after a refused or failed start keep
    `failover_of` (`agent_hub.sessions.retry`, `agent_hub.sessions.recovery`) and with it the cut."""
    return f"EXISTS (SELECT 1 FROM hub.session cut WHERE cut.id = {failover_of} AND cut.release_outcome = 'cutting')"


DEVICE_FAILED = "device_failed"
"""The task's reason while its main session is interrupted, and the end reason of a session the hub moved away from a
failed device (ADR-087)."""
CAPACITY_EXHAUSTED = "capacity_exhausted"
"""The end reason of a session a device refused for lack of capacity (KOR-14)."""
MODEL_OUTDATED = "model_outdated"
"""The end reason of a start the hub ended on a device without the task's chosen model (ADR-641 section 2 as amended,
`agent_hub.models.choice.replace_outdated`)."""
RUNNER_NOT_UPDATED = "runner_not_updated"
"""The end reason of a resting session the hub moved off an online device whose runner stayed below the minimum
runner version (`agent_hub.failover.outdated`), and the reason of its successor's first transition: no device
failed."""
NO_AGENT_REASONS = (CAPACITY_EXHAUSTED, MODEL_OUTDATED, DEVICE_FAILED, RUNNER_NOT_UPDATED)
"""End reasons of a session that ran no agent when it ended before it ever worked (`ran_no_agent_sql`): refused for
lack of capacity, ended for the task's model, or moved off a failed or outdated device while it still started."""


def ran_no_agent_sql(session: str) -> str:
    """SQL over a `hub.session` row aliased `session`: it ended before it ever worked (`first_working_at` NULL) with a
    reason of `NO_AGENT_REASONS` - no agent ran in it, so it holds no conversation to resume or continue and no start
    from a checkpoint. The task's next main session passes over it as its previous one (`resume_from` of
    `agent_hub.sessions.device_state`, `agent_hub.contexts.start_failures.refused`)."""
    reasons = ", ".join(f"'{reason}'" for reason in NO_AGENT_REASONS)
    return (
        f"({session}.first_working_at IS NULL AND {session}.state IN ('stopped', 'failed')"
        f" AND COALESCE({session}.state_reason, '') IN ({reasons}))"
    )


def model_outdated_sql(failover_of: str) -> str:
    """SQL: the session whose `failover_of` column is `failover_of` (qualified) continues a start the hub ended
    `model_outdated` (ADR-641 section 2 as amended): no device failure and nothing to hand over - the session row says
    so (`model_outdated`) and the device state lists no failover for it (`agent_hub.failover.device_state`)."""
    return (
        f"EXISTS (SELECT 1 FROM hub.session outdated WHERE outdated.id = {failover_of}"
        f" AND outdated.state = 'failed' AND outdated.state_reason = '{MODEL_OUTDATED}')"
    )


def runner_not_updated_sql(failover_of: str) -> str:
    """SQL: the session whose `failover_of` column is `failover_of` (qualified) continues a resting session the hub
    ended `runner_not_updated` (`agent_hub.failover.outdated`): no device failure - the session row says so
    (`runner_not_updated`), and the device state lists a failover for it only when it repeats an instruction
    (`agent_hub.failover.device_state`)."""
    return (
        f"EXISTS (SELECT 1 FROM hub.session moved WHERE moved.id = {failover_of}"
        f" AND moved.state = 'stopped' AND moved.state_reason = '{RUNNER_NOT_UPDATED}')"
    )


TASK_STATES = (SCHEDULING, STARTING, WORKING, PENDING, UNKNOWN, IDLE, FAILED, CLOSED)
ACTIVE_TASK_STATES = (SCHEDULING, STARTING, WORKING, PENDING, UNKNOWN)
"""The task states in which something of the task works, waits for something other than a person, or cannot be known:
such a task goes on by itself, so no reader takes it for finished or free (ADR-4759)."""
ACTIVE_TASK_SQL = "('scheduling', 'starting', 'working', 'pending', 'unknown')"
"""`ACTIVE_TASK_STATES` as the literal list of the partial index `task_active`."""
CONTINUED_TASK_SQL = (
    f"state = '{IDLE}' AND state_reason IN ({_quoted(MODEL_STOP_REASONS - {MODEL_STOPS['billing_error']})})"
)
"""SQL over a row of `hub.task`: it rests after a refusal of the model provider the platform continues after, and no
time of a continuation is known. The predicate of the partial index `task_model_stopped`; while a continuation is known
the task is `RETRYING_TASK_SQL` (`agent_hub.sessions.model_wake.STOPPED_SQL` reads both)."""
RETRYING_TASK_SQL = f"state = '{PENDING}' AND state_reason = '{work.MODEL_RETRY}'"
"""SQL over a row of `hub.task`: it waits for nothing but the continuation of a refused turn. Such a task is one of
`ACTIVE_TASK_SQL` and found by the partial index `task_active`."""
RESTS = "agent_exited"
"""The failure reason of a main session that may only rest (`MainSession.rests`): the guest found its agent gone. The
other one is `stalled` after a resume of a resting session (`agent_hub.sessions.taskstate.RESTING_FAILURES`)."""


def stands_still(state: str, reason: str | None) -> bool:
    """Whether a task in this state is one of which nothing but the continuation of a refused turn may be to come: it
    rests, or it waits for that continuation alone (module docstring, "A stop by the model provider")."""
    return state == IDLE or (state == PENDING and reason == work.MODEL_RETRY)


def step(current: str, new: str) -> str:
    """`SAME`, `ALLOWED` or `REFUSED` for a reported transition (module docstring)."""
    if new not in STATES:
        return REFUSED
    if new == current:
        return SAME
    return ALLOWED if new in TRANSITIONS.get(current, ()) else REFUSED


def resync_step(current: str, new: str) -> str:
    """`SAME`, `ALLOWED` or `REFUSED` for the runner's full current state (`resync`, HOT-44): taken like a transition,
    and also when the table refuses the step, as long as the session has not begun to end at the hub (`ENDING`: a
    `stopping` the hub set itself must reach the runner, and a final state stays final)."""
    found = step(current, new)
    if found == REFUSED and new in STATES and current in STATES and current not in ENDING:
        return ALLOWED
    return found


@dataclass(frozen=True)
class MainSession:
    """What the task derivation needs of the main session."""

    state: str
    state_reason: str | None
    placed: bool
    interrupted: bool = False
    """Its device failed while it was active (`session.interrupted_at`, ADR-087 section 2)."""
    rests: bool = False
    """It failed after its turn had ended and nothing of it is open (`agent_hub.sessions.recovery.rests`)."""


@dataclass(frozen=True)
class TaskState:
    """The derived state of a task: `since` only where the state began before the write that stores it - a wait, a
    silent device or a stop by the model provider."""

    state: str
    reason: str | None = None
    since: datetime | None = None


def task_state(  # noqa: PLR0911 - one answer per step of the order of ADR-4759 section 4
    *,
    closed: bool,
    parts: Parts,
    main: MainSession | None,
    scheduling_reason: str | None,
    model_stop: tuple[str, datetime] | None = None,
) -> TaskState:
    """The derived state of a task (module docstring). `parts`: what of it works and waits
    (`agent_hub.sessions.work.parts`); `model_stop`: the stop by the model provider that holds a live session of it
    with its time (`model_stop_sql`), the reason of a task that is `idle`."""
    if closed:
        return TaskState(CLOSED)
    if parts.works:
        return TaskState(WORKING)
    if (
        main is None
        or (main.state == "requested" and not main.placed)
        or (main.interrupted and main.state not in FINAL)
    ):
        interrupted = main is not None and main.interrupted
        return TaskState(SCHEDULING, DEVICE_FAILED if interrupted else scheduling_reason)
    if main.state in STARTUP or main.state == RESUMING:
        return TaskState(STARTING)
    if parts.silent is not None:
        return TaskState(UNKNOWN, parts.silent.cause, parts.silent.since)
    if parts.goes_on is not None:
        return TaskState(PENDING, parts.goes_on.cause, parts.goes_on.since)
    if main.state == FAILED and not main.rests:
        return TaskState(FAILED, main.state_reason)
    if model_stop is not None and model_stop[0] in MODEL_STOP_REASONS:
        return TaskState(IDLE, *model_stop)
    return TaskState(IDLE)
