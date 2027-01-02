"""Session transitions (02-data-model.md sections 2.4, 2.4.1; 03-api.md section 6.1 `session_transition`).

`apply(connection, session_id, state, reason, at, received_at=..., reported_by=...)` is the public entry for the
outbox (HUB-10): it runs inside the caller's transaction, after the caller's `append_events` and before any of the
caller's audit rows (lock order of `agent_hub.sessions.taskstate`). It

1. finds the session (`404 not_found`) and checks that it runs on the reporting device (`403 forbidden`);
2. checks the reason: `failed` needs a session failure reason, every other state none or an error code
   (`400 request_invalid`);
3. checks the state machine (`agent_hub.sessions.derive.step`; for the runner's full current state after a refused
   transition, `resync`, `derive.resync_step`, HOT-44): the current state again is no change (`Applied.changed`
   False), a refused step raises `TransitionRefused` with the hub's and the reported state (`400 request_invalid`: the
   outbox acknowledges such an item as `rejected` and names the hub's state in its result) - except the step of a start
   the hub took before, ahead of the device's outbox, which changes nothing here (`taken`, ADR-048; the VM it names is
   the outbox handler's, `agent_hub.outbox.handlers_session`);
4. appends `session_transition` (`at` = device clock, `received_at` = hub clock, `reported_by`), updates the session
   (`state`, `state_reason` - the reported reason, except that an `idle`, a `suspended` or a `resuming` reported
   without one keeps the stop by the model provider that still holds the session, `_STOP_HELD`, ADR-4581: through a
   pause and a resume without a turn the row names the refusal of its last turn however long its history is, until
   the session works again or ends -, `ready_at` = receive time of the first
   `prompt_delivering`, `first_working_at` = receive time of the first `working`, `ended_at` for `stopped`/`failed`,
   reported `agent_version`/`model_access`/`model_id`, each kept while the report leaves it out and `agent_version`
   and `model_id` cleared by one that names null (`resets`); the first transition that reports a model access binds
   the session to that access's provider family (`FAMILIES`) and to the model it reports,
   `bound_family`/`bound_model_id`, which never change afterwards, ADR-791 - also not when the session's model is
   cleared: they say what its conversation began on, and the device state names the model the hub decides now,
   `agent_hub.sessions.device_state`;
   a session that ends lists its children on other devices `stopping`, ADR-631 section 7,
   `agent_hub.operations.remote.stopping_children`; the model-quota wait, KOR-50, ADR-081 section 4: a `suspended`
   transition with
   `model_quota_exhausted` stores the reported `wait_until` and `dfx_choice`, leaving such a pause or ending the
   session clears them, every other transition keeps a wait the item `session_wait` set; `wait_at` is the device
   time of the change), writes the audit row `session.<state>` and derives the task (`refresh_task`); the same
   quota pause reported again with another wait updates only the wait and derives the task again (the attention
   record carries the wait), unless the stored wait changed after the report's `at`;
5. records the `session` frame (row + transition), the `task` frame and the signal `task.state` in `Applied.effects`;
   a session that ends (`stopped`, `failed`) or is suspended revokes its main orchestrator (`session_ended`) in the
   same transaction - a suspend of a hosted orchestrator's main session does not (ADR-320 section 4) -
   and ends the streams of its key after the commit (`agent_hub.agents.orchestrator.end_session`, ADR-082 section
   6.6); a session that comes back into `working` or `idle` from another state restarts the bound of the restore of
   its orchestrator's missing claim (`agent_hub.agents.orchestrator.resumed`, ADR-320 section 4);
6. after a `stopped`: lets `agent_hub.sessions.prompts.carry_over` start the next main session for the prompts the
   ended one did not deliver (KOR-11); after a `stopped` or `failed` of a session a move released (ADR-631) the same
   `carry_over` clears its mark and creates the next main session on the device with room, unless one of the attempts
   below was created or a person asked to stop the session (`session.control` `stop`); after an `idle` of a task
   whose turn could not be cut: `agent_hub.capacity.rebalance.after_turn` asks for its release at once; for a
   `failed` with `capacity_exhausted` (the device had no RAM, CPU or disk left):
   `agent_hub.sessions.retry` decides before step 4 whether the hub re-schedules, and then step 4 stores the refusal
   without deriving the task and the next attempt is created and placed, which derives it (KOR-14) - for a child
   session that never worked `agent_hub.sessions.child_retry` decides and creates its next attempt on another device
   the same way (the owner's order of 2026-12-15); a `failed`
   for want of a model access (`agent_hub.sessions.model_kinds.REASONS`) gets the same attempt when a credential of the
   owner that serves the session arrived while the start ran (`agent_hub.sessions.model_retry`, ADR-079; otherwise the
   owner's next write of such a credential creates it); a
   `failed` with `device_shutdown` or `guest_unreachable` of a main session interrupted by a device failure (a device
   back after a restart) gets its successor on any device (`agent_hub.sessions.failover`, ADR-087 section 3); every
   other `failed` with a reason the platform is responsible for gets the hub's automatic next attempt, within its
   limit (`agent_hub.sessions.recovery`, HOT-51), decided before step 4 like the capacity attempt.

The caller sends the effects with `Applied.effects.flush()` **after its commit**. `hub_transition` is the same step for
changes the hub makes itself (closing a task, stopping a session without device). `record_all` stores the transitions
of several sessions with each statement once for all of them (ADR-1191; `agent_hub.tasks.service.stop_sessions_all`,
the sessions of the tasks one report of their pull requests completes); `record` is `record_all` of one.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents import hosted, orchestrator
from agent_hub.agents.keys import key_id_of
from agent_hub.attention import store as attention
from agent_hub.audit.chain import AuditRow, append_audits, hold
from agent_hub.capacity import rebalance, room
from agent_hub.clock import Clock
from agent_hub.contexts import start_failures
from agent_hub.errors import HubError
from agent_hub.models.families import FAMILIES
from agent_hub.scheduler import delivery, load
from agent_hub.sessions import (
    child_retry,
    child_wait,
    failover,
    model_kinds,
    model_retry,
    prompts,
    recovery,
    retry,
    rows,
)
from agent_hub.sessions.derive import (
    ALLOWED,
    CLOSED,
    CUT_REASONS,
    FAILED,
    FINAL,
    IDLE,
    MODEL_STOP_REASONS,
    MODEL_STOPS,
    REFUSED,
    RESUMING,
    SAME,
    STARTUP,
    STATES,
    STOPPED,
    SUSPENDED,
    WORKING,
    resync_step,
    step,
)
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, TaskRow, audit_row, lock_task, lock_tasks_sent, refresh_task
from agent_hub.usage import binding

Connection = psycopg.Connection[Any]
SESSION_FAILURE_REASONS = frozenset(
    {
        "model_access_unavailable",
        "vm_start_failed",
        "guest_unreachable",
        "sandbox_failed",
        "agent_start_failed",
        "agent_exited",
        "prompt_refused",
        "delivery_failed",
        "device_offline",
        "device_shutdown",
        "capacity_exhausted",
        "runtime_exceeded",
        "budget_exceeded",
        "credit_exhausted",
        "oom",
        "unassigned",
        "hook_unavailable",
        "model_quota_exhausted",
        "device_failed",
        "vm_set_aside",
        "stalled",
        "local_unreachable",
        "local_session_removed",
        "device_short",
        "skills_unavailable",
        "model_not_allowed",
        "access_order_missing",
        "context_overflow",
        "model_outdated",
        "combination_unavailable",
        "runner_not_updated",
    }
)
"""A copy of `contracts/enums/session-failure-reasons.json` (a test compares them)."""
MODEL_ACCESS = frozenset({"subscription", "api_key", "platform"})
MODEL_QUOTA = "model_quota_exhausted"
"""The reason of a session paused because no allowed model access is left (ADR-081 section 4)."""
RESTED_SIGNAL = "session.rested"
"""The signal (`agent_hub.signals`, after the commit) that the turn of a session of the task `task_id` ended, or the
session did; once per task of a call (`record_all`)."""
READY_SIGNAL = "session.ready"
"""The signal (after the commit) that a session of the task `task_id` waits for its first prompt; once per task of a
call (`record_all`)."""
READY = "prompt_delivering"
LOGIN_REFUSED_SIGNAL = "session.login_refused"
"""The signal that the model provider refused the sign-in of the session `session_id`, whose turn ended with it, and
when the hub received that, `stopped_at` in ISO 8601 (ADR-4686; `agent_hub.sessions.model_wake.on_refused`)."""
LOGIN_REFUSED = MODEL_STOPS["authentication_failed"]
NO_WAIT: tuple[datetime | None, bool] = (None, False)
Details = dict[str, str | None]
"""What a transition reports of the program, access and model of its session: a name left out is unchanged, None clears
it."""
_CLEARS = f"(k.ends OR (s.state = '{SUSPENDED}' AND s.state_reason = '{MODEL_QUOTA}'))"
"""SQL: the transition ends the session (`k.ends`) or leaves a quota pause (the row's old values)."""
_ERROR_CODE_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_FAMILY_OF = (
    "CASE k.model_access "
    + " ".join(f"WHEN '{access}' THEN '{family}'" for access, family in FAMILIES.items())
    + " END"
)
"""SQL: the family of the reported model access (`k.model_access`), NULL when none is reported."""
_STORE_ALL = (
    "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at, reported_by, ahead,"
    " ready_since)"
    " SELECT k.id, (SELECT COALESCE(MAX(t.seq), 0) + 1 FROM hub.session_transition t WHERE t.session_id = k.id),"
    " k.state, k.reason, k.at, k.received_at, k.reported_by, k.ahead, {ready} FROM unnest(%b::uuid[], %b::text[],"
    " %b::text[], %b::timestamptz[], %b::timestamptz[], %b::uuid[], %b::boolean[]) WITH ORDINALITY AS k(id, state,"
    " reason, at, received_at, reported_by, ahead, n) JOIN hub.session s ON s.id = k.id ORDER BY k.n"
)
"""The transitions of several sessions (each once) in one statement, each after the session's newest. Before the session
rows change (`_UPDATE_ALL`): `{ready}` reads them (`agent_hub.scheduler.delivery.READY_SINCE_SQL`)."""
_STOP_HELD = (
    "(SELECT x.reason FROM (SELECT n.state, n.reason FROM hub.session_transition n WHERE n.session_id = s.id"
    f" AND (n.state = '{WORKING}' OR (n.state = '{IDLE}' AND n.reason IN"
    f" ({', '.join(repr(reason) for reason in sorted(MODEL_STOP_REASONS))}))) ORDER BY n.seq DESC LIMIT 1) x"
    f" WHERE x.state = '{IDLE}')"
)
"""SQL over the session `s` of a transition: the stop by the model provider that still holds it, NULL without one - the
rule of `agent_hub.sessions.derive.model_stop_sql` for one session, read from the newest entries of its own
transitions (`session_transition_pkey`) and only for a state of `_STOP_KEPT` reported without a reason
(`_UPDATE_ALL`)."""
_STOP_KEPT = (IDLE, SUSPENDED, RESUMING)
"""The states in which a session rests or comes back between a turn the model provider refused and its next turn: a
row in one of them keeps the stop when the state is reported without a reason. `working` is the next turn and ends
the stop; a start-up state is reached from them only by a resync and begins a start; `stopping`, `stopped` and
`failed` end the session and name the reason of the end, or none."""
_UPDATE_ALL = (
    "UPDATE hub.session s SET state = k.state,"
    # a rest, a pause or a resume without a reason after a turn the model provider refused: the stop of the last turn
    # still holds, and the row keeps naming it (ADR-4581); a state reported with a reason of its own (a quota or credit
    # pause, the wake of a resume) names that reason, and the transition itself stays as it was reported
    f" state_reason = CASE WHEN k.state IN ({', '.join(repr(state) for state in _STOP_KEPT)}) AND k.reason IS NULL"
    f" THEN {_STOP_HELD} ELSE k.reason END,"
    " active_at = k.received_at,"
    " ready_at = CASE WHEN k.state = 'prompt_delivering' THEN COALESCE(s.ready_at, k.received_at) ELSE s.ready_at END,"
    " first_working_at = CASE WHEN k.state = 'working' THEN COALESCE(s.first_working_at, k.received_at)"
    " ELSE s.first_working_at END,"
    " ended_at = CASE WHEN k.state IN ('stopped', 'failed') THEN k.received_at ELSE s.ended_at END,"
    " agent_version = CASE WHEN k.no_version THEN NULL ELSE COALESCE(k.agent_version, s.agent_version) END,"
    " model_access = COALESCE(k.model_access, s.model_access),"
    " model_id = CASE WHEN k.no_model THEN NULL ELSE COALESCE(k.model_id, s.model_id) END,"
    f" bound_family = COALESCE(s.bound_family, {_FAMILY_OF}),"
    " bound_model_id = CASE WHEN s.bound_family IS NULL AND k.model_access IS NOT NULL THEN k.model_id"
    " ELSE s.bound_model_id END,"
    f" wait_until = CASE WHEN k.sets THEN k.wait_until WHEN {_CLEARS} THEN NULL ELSE s.wait_until END,"
    f" dfx_choice = CASE WHEN k.sets THEN k.dfx_choice WHEN {_CLEARS} THEN false ELSE s.dfx_choice END,"
    f" wait_at = CASE WHEN k.sets OR {_CLEARS} THEN k.at ELSE s.wait_at END,"
    # a turn that began ends the announced continuation of the refused one, the runner's and the hub's (ADR-4686)
    " retry_wait_until = CASE WHEN k.state = 'working' THEN NULL ELSE s.retry_wait_until END"
    " FROM unnest(%b::uuid[], %b::text[], %b::text[], %b::timestamptz[], %b::text[], %b::text[], %b::text[],"
    " %b::boolean[], %b::timestamptz[], %b::boolean[], %b::boolean[], %b::timestamptz[], %b::boolean[],"
    " %b::boolean[]) AS k(id, state, reason, received_at, agent_version, model_access, model_id, sets, wait_until,"
    " dfx_choice, ends, at, no_version, no_model)"
    " WHERE s.id = k.id RETURNING s.id, s.model_access, s.model_id"
)
"""The session rows of several transitions in one statement (module docstring, step 4; the row's old values in every
`s.` of a `SET` expression, as in an update of one row). `active_at` takes the new transition's `received_at` in the
same row version (the order key of the overview, migration `20261222182519_session_active_order`), so the deferred
trigger `session_transition_active_at` finds nothing left to write at the commit."""


@dataclass(frozen=True)
class Step:
    """One allowed transition of a locked session of a locked task (`record_all`)."""

    task: TaskRow
    session: SessionRow
    state: str
    reason: str | None
    at: datetime
    received_at: datetime
    details: Details | None = None
    wait: tuple[datetime | None, bool] = NO_WAIT
    ahead: bool = False
    """The step of a start that came before older reports of its device (`agent_hub.outbox.ahead`)."""


class TransitionRefused(HubError):
    """A transition the state machine does not allow (`400 request_invalid`); `current` is the session's state at the
    hub and `new` the reported one (HOT-44: the push names `current` in the item's result and both are logged)."""

    def __init__(self, current: str | None = None, new: str | None = None) -> None:
        super().__init__("request_invalid")
        self.current = current
        self.new = new


@dataclass(frozen=True)
class SessionRow:
    """The fields of a session the transitions need."""

    id: UUID
    task_id: UUID
    device_id: UUID | None
    state: str


@dataclass
class Applied:
    """The outcome of `apply`: whether the state changed and the effects to send after the commit. `taken`: it did not,
    because the hub took this very step before (`taken`) and the session has gone on since. `repeated`: the same while
    the session is still in the state of the step. `owes`: the task the caller has to derive (`apply`, `later`), None
    when it is derived. `turn`: the session, when its turn ended with the step (`_turn_ends`), for the caller's
    derivation (`taskstate.settle_all`, `turns_ended`)."""

    changed: bool
    state: str
    effects: Effects = field(default_factory=Effects)
    taken: bool = False
    repeated: bool = False
    owes: UUID | None = None
    turn: UUID | None = None


TAKEN = (
    "SELECT 1 FROM hub.session_transition t WHERE t.session_id = %s AND t.state = %s AND t.at = %s"
    " AND t.reported_by = %s LIMIT 1"
)


def taken(connection: Connection, session: SessionRow, state: str, at: datetime, reported_by: UUID | str) -> bool:
    """Whether the hub stored this very step of the start of a locked session before: the steps of a start come ahead
    of the device's outbox and once more with it (`agent_hub.outbox.ahead`), and the session may have gone on since.
    The same step is one of the same device with the same state and the same device time; the session's transitions are
    read by their primary key, and only for a step that changes no state: one the state machine refuses, or the current
    state again. A `failed` needs no such look: nothing follows it, so its second copy names the state the session is
    in."""
    return (
        state in STARTUP and connection.execute(TAKEN, (session.id, state, at, str(reported_by))).fetchone() is not None
    )


def lock_session(connection: Connection, session_id: UUID | str) -> SessionRow | None:
    """The session held `FOR NO KEY UPDATE` (`taskstate.ROW_LOCK`; lock its task first), None for an unknown session."""
    return lock_session_sent(connection, session_id)()


def lock_session_sent(connection: Connection, session_id: UUID | str) -> Callable[[], SessionRow | None]:
    """`lock_session` with its statement sent now and its answer read by the returned call
    (`taskstate.lock_tasks_sent`)."""
    sent = connection.execute(
        "SELECT id, task_id, device_id, state FROM hub.session WHERE id = %s FOR NO KEY UPDATE", (session_id,)
    )

    def read() -> SessionRow | None:
        row = sent.fetchone()
        return None if row is None else SessionRow(*row)

    return read


def try_lock_session(connection: Connection, session_id: UUID | str) -> SessionRow | None:
    """`lock_session` without waiting (`NOWAIT`; lock its task first, `taskstate.try_lock_task`), for a job that waits
    for no row another transaction holds (ADR-1191): None for an unknown session; `psycopg.errors.LockNotAvailable`
    while another transaction holds the row, which aborts the caller's transaction."""
    row = connection.execute(
        "SELECT id, task_id, device_id, state FROM hub.session WHERE id = %s FOR NO KEY UPDATE NOWAIT", (session_id,)
    ).fetchone()
    return None if row is None else SessionRow(*row)


def check_reason(state: str, reason: object) -> str | None:
    """The reason of a reported state (`request_invalid` when it does not fit the state)."""
    if state == FAILED:
        if reason not in SESSION_FAILURE_REASONS:
            raise HubError("request_invalid")
        return str(reason)
    if reason is None:
        return None
    if not isinstance(reason, str) or _ERROR_CODE_RE.fullmatch(reason) is None:
        raise HubError("request_invalid")
    return reason


def record(
    connection: Connection,
    task: TaskRow,
    session: SessionRow,
    state: str,
    reason: str | None,
    *,
    at: datetime,
    received_at: datetime,
    actor: Actor,
    effects: Effects,
    details: Details | None = None,
    derive: bool = True,
    wait: tuple[datetime | None, bool] = NO_WAIT,
    audits: list[AuditRow] | None = None,
    ahead: bool = False,
    keeps: bool = False,
) -> None:
    """Store one allowed transition of a locked session of a locked task (module docstring, step 4-5); `derive` False
    leaves the task derivation to the caller, `audits` takes its audit row instead of appending it (`record_all` of
    the one step), `keeps` keeps it for the next append (`record_all`); `ahead`: `Step.ahead`."""
    record_all(
        connection,
        [Step(task, session, state, reason, at, received_at, details, wait, ahead)],
        actor=actor,
        effects=effects,
        derive=derive,
        audits=audits,
        keeps=keeps,
    )


def record_all(
    connection: Connection,
    steps: Sequence[Step],
    *,
    actor: Actor,
    effects: Effects,
    derive: bool = True,
    audits: list[AuditRow] | None = None,
    keeps: bool = False,
) -> None:
    """Store allowed transitions of locked sessions of locked tasks (module docstring, step 4-5), each session once,
    with the work every one needs done once for all of them (ADR-1191: a request that ends the sessions of many tasks,
    `agent_hub.tasks.completion.complete_all`): the transitions and the session rows written in one statement each, the
    audit rows appended together in the order of the steps (with `audits` handed to the caller, which appends them in
    its own order, with `keeps` kept for the next append of a `chain.held` block), the `session` frames read together.
    What only some transitions need - an orchestrator that ends, a restore ordered again, the children on other
    devices - runs per step in their order. With `derive` each task is derived once after all of its steps: a closed
    task only refreshes its attention record (`refresh_task`), so the records of every closed task are refreshed
    together (`attention.refresh_all`); `derive` False leaves the derivation to the caller."""
    if not steps:
        return
    sessions = [each.session.id for each in steps]
    if len(set(sessions)) != len(sessions):
        raise ValueError("a session may take one transition per call")
    reported = [each.details or {} for each in steps]
    sets = [each.state == SUSPENDED and each.reason == MODEL_QUOTA for each in steps]
    ends = [each.state in FINAL for each in steps]
    # the whole hub waits for the audit lock this transaction holds, so what needs no answer of another statement goes
    # out with it (ADR-5802): the writes and the frames' rows cost one wait, the head of the chain the second, the audit
    # rows and the profiles of the frames the third
    with connection.pipeline():
        connection.execute(
            _STORE_ALL.format(ready=delivery.ready_since_sql()),
            (
                sessions,
                [each.state for each in steps],
                [each.reason for each in steps],
                [each.at for each in steps],
                [each.received_at for each in steps],
                [actor.id if actor.kind == "device" else None for _each in steps],
                [each.ahead for each in steps],
            ),
        )
        updating = connection.execute(
            _UPDATE_ALL,
            (
                sessions,
                [each.state for each in steps],
                [each.reason for each in steps],
                [each.received_at for each in steps],
                [found.get("agent_version") for found in reported],
                [found.get("model_access") for found in reported],
                [found.get("model_id") for found in reported],
                sets,
                [each.wait[0] for each in steps],
                [each.wait[1] for each in steps],
                ends,
                [each.at for each in steps],
                *(
                    [name in found and found[name] is None for found in reported]
                    for name in ("agent_version", "model_id")
                ),
            ),
        )
        read_frames = rows.session_frames_sent(connection, sessions)
        models = {
            cast(UUID, row[0]): (cast(str | None, row[1]), cast(str | None, row[2])) for row in updating.fetchall()
        }
        written = [_audit_of(each, actor, *models[each.session.id]) for each in steps]
        if audits is not None:
            audits.extend(written)
        elif keeps:
            for row in written:
                hold(connection, row)
        else:
            append_audits(connection, written)
        frames = read_frames()
    for each in steps:
        effects.org_frame(each.task.org_id, "session", frames[each.session.id])
    for each, ending in zip(steps, ends, strict=True):
        _after(connection, each, ending=ending, effects=effects)
    # ADR-1106: a session that ends holds no booked Mac any more; the booking goes on without a holder (no statement
    # while none of the steps ends a session)
    from agent_hub.macbooking import store as mac_store  # noqa: PLC0415 - the booking modules read session rows

    ended = [each.session.id for each, ending in zip(steps, ends, strict=True) if ending]
    mac_store.end_holds(connection, sessions=ended, reason=mac_store.SESSION_ENDED, at=steps[-1].received_at)
    _rested(steps, effects)
    if derive:
        _derive(connection, steps, actor, effects)


def _audit_of(entry: Step, actor: Actor, model_access: str | None, model_id: str | None) -> AuditRow:
    """The audit row of one transition, with the model the session has after it."""
    detail: dict[str, Any] = {"reason": entry.reason, "model_access": model_access}
    if entry.state != FAILED:
        detail["model_id"] = model_id
    return audit_row(
        actor,
        f"session.{entry.state}",
        entry.task,
        entry.received_at,
        detail=detail,
        session_id=entry.session.id,
        device_id=entry.session.device_id,
        target=("session", entry.session.id),
    )


def _derive(connection: Connection, steps: Sequence[Step], actor: Actor, effects: Effects) -> None:
    """Derive each task of the steps once (`record_all`)."""
    last = {each.task.id: each for each in steps}  # each task with its last step, in the order of their first
    closed = [found.task.id for found in last.values() if found.task.state == CLOSED]
    turns = frozenset(each.session.id for each in steps if _turn_ends(each.session, each.state, each.reason))
    for found in last.values():
        if found.task.state != CLOSED:
            refresh_task(connection, found.task, found.received_at, actor, effects, turns_ended=turns)
    if closed:
        attention.refresh_all(connection, closed, steps[-1].received_at, effects)


def _turn_ends(session: SessionRow, state: str, reason: str | None) -> bool:
    """Whether the step of `session`, its row before, is the end of a turn itself: the session worked and is idle now.
    A turn the platform cut off (`CUT_REASONS`) did not end, and a later step of a resting session, such as its
    suspension, ends none."""
    return session.state == WORKING and state == IDLE and reason not in CUT_REASONS


def _rested(steps: Sequence[Step], effects: Effects) -> None:
    """Signal each task once of whose sessions a turn or the session itself ended (`RESTED_SIGNAL`), and each once of
    whose sessions one waits for its first prompt (`READY_SIGNAL`)."""
    for task_id in dict.fromkeys(each.task.id for each in steps if each.state in (IDLE, SUSPENDED, *FINAL)):
        effects.signal(RESTED_SIGNAL, task_id=task_id)
    for task_id in dict.fromkeys(each.task.id for each in steps if each.state == READY):
        effects.signal(READY_SIGNAL, task_id=task_id)
    for each in steps:
        if each.state == IDLE and each.reason == LOGIN_REFUSED:
            # the exact time, in the characters a signal allows: the order in effect then is the refused one
            # (`refused_login._AT_STOP`)
            stopped_at = each.received_at.astimezone(UTC).isoformat().replace("+00:00", "Z")
            effects.signal(LOGIN_REFUSED_SIGNAL, session_id=each.session.id, stopped_at=stopped_at)


def _after(connection: Connection, entry: Step, *, ending: bool, effects: Effects) -> None:
    """What one stored transition needs beyond its rows (`record_all`): the orchestrator of a session that ends or is
    suspended, the restore of a session back from a pause, the children of a session that ends on other devices, the
    parent's device of a child whose turn the model provider refused."""
    session, received_at = entry.session, entry.received_at
    if entry.state == IDLE and entry.reason in MODEL_STOP_REASONS:
        child_wait.tell_parent(connection, session.id, effects)  # ADR-4686: its parent reads what it waits for
    if ending or (entry.state == SUSPENDED and not hosted.keeps_on_suspend(connection, session.id)):
        # a suspended VM holds no orchestrator keys either: the place is never held by a dead agent (ADR-082 §9.9);
        # the hosted orchestrator keeps its keys across a pause (ADR-320 section 4), and its main session that ended by
        # itself parks them for the next main session of its task (the owner's decision of 2026-12-22)
        park = ending and hosted.parks(connection, session.id, entry.state, entry.task.state)
        for user, agent in orchestrator.end_session(connection, session.id, received_at, park=park):
            effects.close_keys(user, [key_id_of(agent)])
            # the guest ends the orchestrator and deletes its keys (`orchestrators` step `revoked`); a session with an
            # orchestrator has run on its device
            effects.hint(cast(UUID, session.device_id), orchestrator.HINT, {"session_id": str(session.id)})
    if entry.state in orchestrator.RUNNING and session.state not in orchestrator.RUNNING:
        # back from a pause: the restore of a missing claim is ordered again and its bound starts anew (ADR-320 §4)
        orchestrator.resumed(connection, session.id, received_at)
        if hosted.is_hosted_session(connection, session.id):
            # a new main session of the hosted orchestrator takes over the parked orchestrator of its task (step 7)
            taken, dropped = orchestrator.take_over(connection, session.id, received_at)
            for user, agent in dropped:
                effects.close_keys(user, [key_id_of(agent)])
            if taken:  # the device restores the kept state into the new VM at once (`orchestrators` step `restore`)
                effects.hint(cast(UUID, session.device_id), orchestrator.HINT, {"session_id": str(session.id)})
    if ending:
        # the end may make the next main session a start of the routing, when one exists already (ADR-1191)
        prompts.record_starts_after_end(connection, entry.task.id, session.id, received_at)
        # ADR-631 section 7: a child on another device ends with its parent; its parent's device ends only local ones
        from agent_hub.operations import remote  # noqa: PLC0415 - the remote children use this module's transitions

        remote.stopping_children(connection, entry.task, session.id, received_at, effects=effects)


def _rewait(
    connection: Connection,
    task: TaskRow,
    session: SessionRow,
    reason: str | None,
    *,
    wait: tuple[datetime | None, bool],
    at: datetime,
    received_at: datetime,
    actor: Actor,
) -> Applied:
    """The current state again: a changed wait of the same quota pause is stored and the task derived again. A report
    older than the stored change of the wait (`wait_at`) changes nothing, as in `agent_hub.models.outbox.session_wait`:
    a repeated report never brings back a wait the hub changed or cleared since (`agent_hub.models.moves.wait`). The
    one exception: with a device clock that runs ahead by more than the time between the pause and the hub's change, a
    repeated report can still bring the old wait back."""
    applied = Applied(changed=False, state=session.state)
    if session.state != SUSPENDED or reason != MODEL_QUOTA:
        return applied
    wait_until, dfx_choice = wait
    changed = connection.execute(
        "UPDATE hub.session SET wait_until = %s, dfx_choice = %s, wait_at = %s WHERE id = %s AND state_reason = %s"
        " AND (wait_at IS NULL OR wait_at <= %s)"
        " AND (wait_until, dfx_choice) IS DISTINCT FROM (%s::timestamptz, %s::boolean) RETURNING id",
        (wait_until, dfx_choice, at, session.id, reason, at, wait_until, dfx_choice),
    ).fetchone()
    if changed is not None:
        applied.effects.org_frame(task.org_id, "session", rows.session_frame(connection, session.id))
        refresh_task(connection, task, received_at, actor, applied.effects)
    return applied


def _details(
    agent_version: str | None, model_access: str | None, model_id: str | None, resets: Collection[str]
) -> Details:
    if model_access is not None and model_access not in MODEL_ACCESS:
        raise HubError("request_invalid")
    found = {"agent_version": agent_version, "model_access": model_access, "model_id": model_id}
    return {key: value for key, value in found.items() if value is not None or key in resets}


def _refused(session: SessionRow, state: str, result: str, *, ahead: bool) -> bool:
    """Whether the state machine refused the step, or it is the failure, ahead of the outbox, of a session that is past
    its start: the end of a session that worked follows its older items."""
    return result == REFUSED or (ahead and state == FAILED and result == ALLOWED and session.state not in STARTUP)


def _task_of(connection: Connection, session_id: UUID | str, *, owner: bool) -> UUID:
    """The task of a session (`not_found` without one); with `owner` the task's owner is locked as well, in the order
    of the login's write: audit lock, owner, then the task."""
    found = connection.execute(
        "SELECT s.task_id, t.owner_id FROM hub.session s JOIN hub.task t ON t.id = s.task_id WHERE s.id = %s",
        (session_id,),
    ).fetchone()
    if found is None:
        raise HubError("not_found")
    if owner:
        model_retry.lock_owner(connection, found[1])
    return cast(UUID, found[0])


def apply(
    connection: Connection,
    session_id: UUID | str,
    state: str,
    reason: str | None,
    at: datetime,
    *,
    received_at: datetime,
    reported_by: UUID | str | None,
    agent_version: str | None = None,
    model_access: str | None = None,
    model_id: str | None = None,
    resets: Collection[str] = (),
    wait: tuple[datetime | None, bool] = NO_WAIT,
    resync: bool = False,
    restored_object: str | None = None,
    cut_prompt: str | None = None,
    after_turn: rebalance.AfterTurn | None = None,
    move_plan: room.Plan | None = None,
    clock: Clock | None = None,
    ahead: bool = False,
    later: bool = False,
    task_id: UUID | None = None,
) -> Applied:
    """Apply a reported transition in the caller's transaction (module docstring).

    `reported_by` is the reporting device (None only for a hub-internal caller); refusals raise `HubError`. `resets`:
    those of `agent_version` and `model_id` the session has none of any more (reported as null). `wait` is the reported
    `(wait_until, dfx_choice)` (KOR-50). `resync` marks the runner's full current state after a refused transition
    (HOT-44): it is taken from every state that has not begun to end (`derive.resync_step`).
    `restored_object`: the checkpoint a failed start had restored (`agent_hub.contexts.start_failures`).
    `cut_prompt`: the `stopping` and the `stopped` with `device_short` of a session whose waiting turn the device cut
    name the turn's prompt (ADR-631 section 6 step 3); it is recorded before the transition is handled
    (`prompts.record_cut`), so the next session repeats the cut turn also when the device's answer `cutting` came after
    the hub's timeout, or when the device failed after only the `stopping` reached the hub. `after_turn`: the room of
    a task with `move_after_turn`, computed by the outbox handler before this transition takes its locks
    (`agent_hub.capacity.rebalance.prepare_after_turn`); an `idle` then asks for the release at once. `move_plan`: the
    room of the task of a session a move released, computed by the outbox handler before the locks
    (`prompts.move_plan`), with which the end's carry-over places the next session (`prompts.moved_to`). `clock`: the
    hub's, read under the locks for what follows a failure for want of a model access: which devices are online then
    decides which access serves the next attempt. Without it that is judged at `received_at`. `ahead`: `Step.ahead`.
    `later`: the caller derives the task in this transaction, with those of its other transitions
    (`taskstate.settle_all`, `touched`), when `Applied.owes` names it. Nothing that follows a transition may read the
    derived task before: one that ends the session (its next one starts here), one with a room for a move after the turn
    and one of a closed task derive it here all the same. `task_id`: the session's task, which never changes, when the
    caller read it before its locks; without it, and for a `failed`, it is read here.
    """
    if state not in STATES:
        raise HubError("request_invalid")
    checked = check_reason(state, reason)
    if task_id is None or state == FAILED:
        task_id = _task_of(connection, session_id, owner=state == FAILED and checked in model_kinds.REASONS)
    with connection.pipeline():  # in this order: the audit lock, the task, the session
        locking, holding = lock_tasks_sent(connection, [task_id]), lock_session_sent(connection, session_id)
    task, session = locking()[task_id], cast(SessionRow, holding())
    if reported_by is not None and str(session.device_id) != str(reported_by):
        raise HubError("forbidden")
    details = _details(agent_version, model_access, model_id, resets)
    result = (resync_step if resync else step)(session.state, state)
    refused = _refused(session, state, result, ahead=ahead)
    again = refused or (result == SAME and not resync)  # a resync reports the whole current state
    if again and reported_by is not None and taken(connection, session, state, at, reported_by):
        return Applied(changed=False, state=session.state, taken=refused, repeated=result == SAME)
    if refused:
        raise TransitionRefused(session.state, state)
    actor = Actor("device", UUID(str(reported_by))) if reported_by is not None else Actor("hub")
    if result == SAME:
        return _rewait(connection, task, session, checked, wait=wait, at=at, received_at=received_at, actor=actor)
    owed = later and state not in FINAL and after_turn is None and task.state != CLOSED
    turn = session.id if _turn_ends(session, state, checked) else None
    applied = Applied(changed=True, state=state, owes=task.id if owed else None, turn=turn)
    if cut_prompt is not None:
        prompts.record_cut(connection, session.id, cut_prompt, received_at)
    if state == FAILED:
        # before the failure is stored and the next attempt exists: the checkpoint this failed start had restored
        start_failures.record(connection, session.id, checked, restored_object, received_at)
    now = received_at if clock is None or checked not in model_kinds.REASONS else max(received_at, clock())
    attempt, attempt_reason, (lost, author), plan = (
        _next(connection, task, session, checked, now) if state == FAILED else (None, "", (False, None), None)
    )
    # a child a device refused for capacity: its next attempt on another device (`agent_hub.sessions.child_retry`)
    child = (
        child_retry.planned(connection, task, session.id, received_at)
        if state == FAILED and checked == retry.REASON and attempt is None and plan is None
        else None
    )
    record(
        connection,
        task,
        session,
        state,
        checked,
        at=at,
        received_at=received_at,
        actor=actor,
        effects=applied.effects,
        details=details,
        derive=not owed and attempt is None and not lost and plan is None and child is None,
        wait=wait,
        ahead=ahead,
        keeps=owed,  # nothing that follows such a step reads the chain
    )
    if attempt is not None:
        retry.start(connection, task, attempt, applied.effects, attempt_reason)
    if child is not None:
        child_retry.start(connection, task, child, received_at, applied.effects)
    continued = lost and _continue(connection, task, session, author, now=received_at, effects=applied.effects)
    if plan is not None:
        recovery.start(connection, task, session.id, plan, now=now, effects=applied.effects)
    _follow(
        connection,
        task,
        session,
        state,
        received_at,
        effects=applied.effects,
        created=attempt or plan or continued or child,
        after_turn=after_turn,
        move_plan=move_plan,
    )
    return applied


def _follow(
    connection: Connection,
    task: TaskRow,
    session: SessionRow,
    state: str,
    now: datetime,
    *,
    effects: Effects,
    created: object,
    after_turn: rebalance.AfterTurn | None,
    move_plan: room.Plan | None,
) -> None:
    """What follows a stored transition besides the attempts of `_next` (module docstring, step 6): the carry-over
    after an end - a `stopped`, and also a `failed` of a session a move released (ADR-631); `created`: an attempt of
    `_next` was created, so it creates none -, and the release a task with `move_after_turn` asks for when its turn
    ended."""
    if state in FINAL:
        prompts.carry_over(
            connection,
            cast(TaskRow, lock_task(connection, task.id)),
            session.id,
            now,
            effects,
            by_device=state == STOPPED,
            create=not created,
            plan=move_plan,
        )
    if state == IDLE:
        rebalance.after_turn(connection, task, session, after_turn, effects)


def _next(
    connection: Connection, task: TaskRow, session: SessionRow, reason: str | None, now: datetime
) -> tuple[retry.Attempt | None, str, tuple[bool, UUID | None], recovery.Plan | None]:
    """What follows a `failed` of the locked session, decided before the failure is stored (module docstring, step 6):
    the hub's attempt after a capacity refusal or after the owner connected model access (with the reason of its
    first transition), the successor after a device failure (`(lost, triggered_by)`), or the platform's automatic next
    attempt after a failure of its own (`agent_hub.sessions.recovery`) - at most one of them."""
    attempt, attempt_reason = None, retry.REASON
    if reason == retry.REASON:
        attempt = retry.planned(connection, task, session.id, now)
    elif reason in model_kinds.REASONS:
        attempt, attempt_reason = model_retry.planned(connection, task, session.id, reason, now), model_retry.REASON
    lost: tuple[bool, UUID | None] = (False, None)
    if reason in failover.REBOOT_REASONS:
        lost = failover.interrupted_main(connection, task, session.id)
    plan = None
    if attempt is None and not lost[0]:
        plan = recovery.planned(connection, task, session.id, reason, was=session.state, now=now)
    return attempt, attempt_reason, lost, plan


def _continue(
    connection: Connection, task: TaskRow, session: SessionRow, author: UUID | None, *, now: datetime, effects: Effects
) -> bool:
    """A device back after a restart reported an interrupted main session failed: its successor continues on any
    device, this one included (`agent_hub.sessions.failover`, ADR-087 section 3); the task is derived either way.
    Whether a successor was created: none for a session that was `stopping` (a session a move released, ADR-631), whose
    next session the carry-over of `_follow` creates."""
    decision = load.decide(
        connection,
        task.wg_id,
        now,
        binding.online_window(),
        pin=load.task_pin(connection, task.id),
        owner=task.owner_id,
        task=task.id,
        model=load.task_model(connection, task.id),
    )
    found = failover.successor(
        connection,
        task,
        session.id,
        was=session.state,
        triggered_by=author,
        decision=decision,
        now=now,
        effects=effects,
    )
    if found is None:
        refresh_task(connection, task, now, Actor("device", session.device_id), effects)
    return found is not None


def allowed(session: SessionRow, state: str) -> bool:
    """Whether the state machine lets the session go to `state` (`derive.step`)."""
    return step(session.state, state) == ALLOWED


def hub_transition(
    connection: Connection,
    task: TaskRow,
    session: SessionRow,
    state: str,
    now: datetime,
    *,
    actor: Actor,
    effects: Effects,
    audits: list[AuditRow] | None = None,
) -> bool:
    """A transition the hub makes itself on a locked session of a locked task (`stopping` when a task closes,
    `stopped` for a session that never reached a device); False when the session already ended or is there.
    `audits` takes its audit row instead of appending it (`record`)."""
    if not allowed(session, state):
        return False
    record(connection, task, session, state, None, at=now, received_at=now, actor=actor, effects=effects, audits=audits)
    return True
