"""The platform starts a session again that failed for a reason of its own (HOT-51 point 1, ADR-371).

The owner's rule (2026-12-01): "wenn es irgendwo zu überlastungen kommt dann ist es ein bug" - and a person who has to
restart stuck agents one by one is the same bug. A main session that ends `failed` with a reason the platform is
responsible for (`CAUSES`: its VM, sandbox, agent or guest did not come up or went away, the runner restarted, the
prompt did not reach it, the hub's watchdog ended it in a transitional state, `agent_hub.failover.watchdog`) is
started again by the hub, with the instruction it had not finished, without anybody writing again. Only when that does
not help either does the task count as stuck (it stays `failed` with the reason, attention `blocked`, "Retry").

`planned(connection, task, session_id, cause, was=..., now=...)` runs in the transaction that stores the failure
(`agent_hub.sessions.transitions.apply`, before the failure is stored; the watchdog after it ended the session) and
decides; `start(...)` creates the attempt after the failure is stored:

- **When.** The failed session is the newest main session of an open task, and no user stopped it (audit
  `session.control` `stop`) and it was not `stopping`. `model_access_unavailable`, and `combination_unavailable` with
  the detail `credential`, count only when the owner holds a model credential that serves the session, of the agent
  program and kind its task runs on (`agent_hub.sessions.model_kinds`; then the platform could not use it: a lost or
  unreadable model sign-in); without one the owner
  must connect one first and the existing attempt after the owner's credential write applies
  (`agent_hub.sessions.model_retry`, ADR-079). A start that got no model access because of its device
  (`model_access_unavailable` or `combination_unavailable` whose access decision excluded a subscription for a reason
  of the device, `agent_hub.scheduler.health.device_access`; task 01a29cae, 2026-12-22) counts whatever the owner
  holds: the attempt avoids the device while another one is eligible (`health.avoided`), so the task does not end
  `failed` because one device cannot open the organization's subscriptions.
- **What it takes** (like the successor after a device failure, `agent_hub.sessions.failover`): the failed session's
  undelivered prompts in event order and, when its turn was running (`working`, not interrupted by a user), its last
  accepted prompt again first - also when that turn was broken off before the failure (`cut_by_platform`: the runner
  found the session's VM stopped or gone and paused it, reason `device_restart` or `vm_lost`, 2026-12-04; or the
  session left `working` for `resuming` or `suspended` without an `idle` - on 2026-12-11 its device resumed a working
  session again, the resume never ended, the watchdog ended it `stalled` and, with nothing taken, no attempt followed
  until a person wrote again; the failure then comes from its resume, the guest's report of its ended agent or the
  watchdog; or a turn that ended to wait for a subagent or an operation at work below it, after which the session's
  resume stalled and the watchdog ended it - on 2026-12-22 (task 01a29cae) the subagent's end woke nobody and the task
  stood `failed`, `repeats_open` - or after which its agent exited while it rested, task 01a29fc0 of 2026-12-22, or
  the platform lost the resting session for any other cause of `CAUSES`, ADR-4685),
  unless a prompt reached the hub after the break, which replaces it - stored once as
  `redeliver_event_id` of the failed session, and the attempt is marked `failover_of` that session with the newest
  checkpoint of the task pinned (`restore_object`), so the runner hands that prompt over once more and does not wait
  for a final checkpoint of a session whose VM may be gone. Nothing to take (no instruction is unanswered): no
  attempt - a session without an instruction would only wait; the next follow-up starts a session that restores the
  context, as before. The one instruction that is no prompt is the hub's order to repair an entry of a list (ADR-5456):
  while it is unanswered (`prompts.order_unanswered`), an attempt follows and gets it again.
- **A chain of attempts.** When the failed session itself continued an earlier one (`failover_of` set: an earlier
  attempt, or the successor after a device failure) and delivered nothing before it failed, the instruction to repeat
  can still be accepted by that earlier session on the device: the runner hands an accepted row only to the session
  whose `failovers` entry names its holder (`agent_runner.prompts.queue.route`). The attempt therefore keeps the failed
  session's marks (`failover_of`, `restore_object`), like the hub's attempt after a capacity refusal
  (`agent_hub.sessions.retry`); before, the instruction stayed with the earlier session and the attempt waited in
  `prompt_delivering` until the watchdog ended it (2026-12-04). The restore of the attempt is unchanged by it: it skips
  the wait for a final checkpoint only when `from_session` is the session it continues
  (`agent_runner.contexts.restore`).
- **Limit against loops** (count and spacing). The attempts in a row since the last session a person caused (a
  session whose first transition `requested` has no reason) or the last session that finished a turn and went on
  with the next (`TURN_DONE_SQL`: an attempt that got on with the work ends the row, so a long task that meets a
  fault now and then never runs out of attempts) are counted; the hub's other attempts in
  between (capacity, model access, device failure, the successor of a start ended for the task's model
  `model_outdated`, the conflict watch's start `platform_branch` of ADR-608) do not
  count but do not break the row either. Attempt `n` (1-based) waits
  `BACKOFF_SECONDS[n - 1]` (`session.not_before`, honoured by `agent_hub.scheduler.reschedule`, which places an
  attempt after a failed start, or after a resume the watchdog ended, on another device while one is eligible,
  `agent_hub.scheduler.health.avoided`; its job runs when that time comes, `agent_hub.scheduler.jobs`); the task
  meanwhile is `scheduling` with the reason `recovering`; a person who writes meanwhile ends the wait (`hurry`, the
  prompt goes to the attempt). After `MAX_ATTEMPTS` the hub gives up: audit
  `session.recovery_exhausted {cause, attempts}` on the failed session, the task stays `failed` - now it is stuck.
  A session that only never got a VM (`placing`, the watchdog's `PLACE_SECONDS`, ADR-2928) is placed again
  at once, also without a prompt (KONZEPT E-56), and never gives the task up: like a refusal for capacity
  (`agent_hub.sessions.retry`) it waits
  `AGENT_HUB_REFUSAL_HOLD_SECONDS` once the attempts are used up (`Plan.held`), its number stays `MAX_ATTEMPTS`.
- **Visible note.** The attempt's first transition `requested` carries the reason `platform_recovery` (it takes over
  the prompts of the failed session like the hub's other attempts, `agent_hub.sessions.prompts.RETRY_REASONS`), the
  session row names `recovery_of`, `recovery_cause` and `recovery_attempt` (the web shows one line: why the platform
  started the session again, attempt n of `MAX_ATTEMPTS`) and, while the attempt waits for its time unplaced,
  `recovery_not_before` (the line then says when the task continues by itself), and the audit row
  `session.recovered {from_session, cause, attempt, attempts, not_before}` by the hub. The attempt is attributed to
  the author of the first prompt it takes (its `triggered_by`; the runner makes the author of each delivered prompt
  the acting user of its turn), so the audit names that person after the restart too (HOT-51 point 7); its access
  follows the task (KONZEPT E-72).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.contexts import store as contexts
from agent_hub.contexts.start_failures import CONTEXT_OVERFLOW
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.scheduler import health, settings
from agent_hub.scheduler.core import NoPlacement, after_answer
from agent_hub.sessions import failover, model_kinds, prompts, rechoice, rows
from agent_hub.sessions.derive import CUT_REASONS, OPEN_OPERATIONS, RESTS, STOPPING, WORKING, moded_sql
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.lifecycle import Continues, create_main_session
from agent_hub.sessions.taskstate import HUB, TaskRow, audit

Connection = psycopg.Connection[Any]
REASON = prompts.RECOVERY_REASON
"""The reason of the attempt's first transition `requested`."""
WAITING = "recovering"
"""The task's scheduling reason while the attempt waits for its time (`task-states.json`, category `interrupted`)."""
STALLED = "stalled"
"""The failure reason of a session the hub's watchdog ended in a transitional state (`agent_hub.failover.watchdog`)."""
CAUSES = frozenset(
    {
        "vm_start_failed",
        "guest_unreachable",
        "sandbox_failed",
        "agent_start_failed",
        "agent_exited",
        "delivery_failed",
        "device_offline",
        "device_shutdown",
        "hook_unavailable",
        "vm_set_aside",
        *model_kinds.REASONS,
        STALLED,
        CONTEXT_OVERFLOW,
    }
)
"""Session failure reasons the platform is responsible for (`contracts/enums/session-failure-reasons.json`;
`context_overflow`: the session's conversation no longer fit the model's context window, so the attempt starts with a
new conversation, `agent_hub.contexts.start_failures.overflowed`, ADR-064 section 1a). Not
here: what a person or the organization decides or must change (`prompt_refused`, `runtime_exceeded`,
`budget_exceeded`, `credit_exhausted`, `unassigned`, `model_quota_exhausted`, `skills_unavailable` - an admin must fix
the organization's skill source, ADR-433 section 5; `model_not_allowed`: a new session is needed for another model,
ADR-791), what has its own next attempt
(`capacity_exhausted`, `device_failed`) and `oom` (the work of the session itself)."""
MAX_ATTEMPTS = 3
"""Automatic attempts in a row before the task counts as stuck (module docstring)."""
BACKOFF_SECONDS = (30, 120, 600)
"""The wait before attempt n (index n - 1): a short outage of the runner is over, a lasting one is not hammered."""
RECOVERED = "session.recovered"
EXHAUSTED = "session.recovery_exhausted"


@dataclass(frozen=True)
class Plan:
    """The next attempt: why, which one, what it takes."""

    cause: str
    attempt: int
    again: tuple[prompts.Prompt, ...]
    """The interrupted instruction delivered once more (at most one)."""
    pending: tuple[prompts.Prompt, ...]
    """The undelivered prompts; with `again` both empty only for a session that never got a VM and for one that was to
    work on the hub's order to repair an entry of a list (`prompts.order_unanswered`)."""
    carried: failover.Marks = (None, None)
    """`(failover_of, restore_object)` of the failed session when it continued an earlier one and delivered nothing
    (module docstring, "A chain of attempts"); taken over when `again` is empty."""
    held: bool = False
    """An attempt after a session that never got a VM, beyond `MAX_ATTEMPTS`: it waits the hold of a refusal."""


def carried_marks(connection: Connection, session_id: UUID, routed: prompts.Routed) -> failover.Marks:
    """`(failover_of, restore_object)` of the session when it continued an earlier one (`failover_of` set) and
    delivered no prompt (`routed.delivered` empty): the earlier session still holds the instruction on the device.
    `(None, None)` otherwise."""
    if routed.delivered:
        return None, None
    found = failover.marks(connection, session_id)
    return found if found[0] is not None else (None, None)


def _eligible(connection: Connection, session_id: UUID) -> bool:
    """The session is the newest main session of its task."""
    row = cast(
        tuple[bool],
        connection.execute(
            "SELECT s.depth = 0 AND s.id = (SELECT n.id FROM hub.session n"
            " WHERE n.task_id = s.task_id AND n.depth = 0 ORDER BY n.created_at DESC, n.id DESC LIMIT 1)"
            " FROM hub.session s WHERE s.id = %s",
            (session_id,),
        ).fetchone(),
    )
    return bool(row[0])


def _model_credential(
    connection: Connection, task: TaskRow, session_id: UUID, cause: str | None, now: datetime
) -> bool:
    """A credential gives the session its access (`model_kinds.serving`: of the agent program and kind its task runs
    on), so the platform could not use it: the owner's own access the next attempt takes (`rechoice.takes`) or a
    subscription released to the task's organization, for a hosted orchestrator one of the organization that serves it
    (`model_kinds.pooled`) or an own access of a program that a device without such an organization runs
    (`model_kinds.own_kinds`)."""
    facts = model_kinds.facts_of(connection, session_id, cause)
    pool = model_kinds.pooled(connection, {session_id: facts}).get(session_id)
    if pool is not None and pool.counts:
        return True
    own = model_kinds.own_kinds(facts, pool)
    kinds = rechoice.takes(connection, {session_id: (task, facts, own)}, now)[session_id]
    if not kinds:
        return False
    found = connection.execute(
        f"SELECT 1 FROM hub.credential c WHERE c.owner_id = %s AND c.kind = ANY(%s) AND {model_kinds.SERVES} LIMIT 1",
        (task.owner_id, sorted(kinds)),
    ).fetchone()
    return found is not None or model_kinds.released_to(connection, task, session_id, kinds)


def _applies(connection: Connection, task: TaskRow, session_id: UUID, cause: str | None, now: datetime) -> bool:
    """The failure is one the platform answers with its own attempt (module docstring, "When"; without the checks of
    the session's stop and of what it takes)."""
    if task.state == "closed" or not _eligible(connection, session_id):
        return False
    return applies_on(
        cause,
        device=lambda: health.device_access(connection, session_id),
        credential=lambda: _model_credential(connection, task, session_id, cause, now),
    )


def applies_on(cause: str | None, *, device: Callable[[], bool], credential: Callable[[], bool]) -> bool:
    """`_applies` of an eligible session of an open task on its facts, each read only when the rule needs it: whether
    its start got no model access because of its device (`health.device_access`) and whether the owner holds a
    credential that serves it (`_model_credential`). The pr-watch decides it on facts it read for a whole report at once
    (`agent_hub.contexts.watch._startable`), by this same rule."""
    if cause in health.ACCESS_CAUSES and device():
        # no access because of the device (task 01a29cae): the attempt avoids it while another one is eligible
        # (`health.avoided`)
        return True
    if cause not in CAUSES:
        return False
    return cause not in model_kinds.REASONS or credential()


BROKEN_OFF = frozenset({"resuming", "suspended"})
"""States a session may leave `working` for without ending its turn (no `idle` between): its device resumed it again
while the turn ran (2026-12-11) or paused the running turn."""


def cut_by_platform(connection: Connection, session_id: UUID) -> datetime | None:
    """When the newest turn of the session was broken off, None when it was not: the transition right after its newest
    `working` is `idle` with a reason of `CUT_REASONS` (the runner found its VM stopped or gone and paused it,
    `agent_runner.sessions.service`), or leaves `working` for `resuming` or `suspended` without an `idle` that ends the
    turn (`BROKEN_OFF`; addendum of 2026-12-11); the time the hub received that transition. A newest `working` with no
    transition after it yet is a turn that runs: not cut (None; a session that fails in it repeats its instruction
    anyway, `planned`). Such a session fails later (its resume, the guest's report of its ended agent, the watchdog) in
    a state that is not `working`, and its interrupted instruction is still unanswered (module docstring)."""
    row = connection.execute(
        "SELECT n.state, n.reason, n.received_at FROM hub.session_transition w LEFT JOIN hub.session_transition n"
        " ON n.session_id = w.session_id AND n.seq = w.seq + 1"
        " WHERE w.session_id = %s AND w.state = 'working' ORDER BY w.seq DESC LIMIT 1",
        (session_id,),
    ).fetchone()
    if row is None or not (row[0] in BROKEN_OFF or (row[0] == "idle" and row[1] in CUT_REASONS)):
        return None
    return cast(datetime, row[2])


def _repeats_cut(connection: Connection, session_id: UUID, routed: prompts.Routed) -> bool:
    """Whether the instruction of a turn that was broken off is still the one to continue (`cut_by_platform`): no
    prompt reached the hub for the session after the break. A later prompt replaces it - a successful resume would have
    handed over only that one, so the attempt does too (an instruction like "forget that, do Y" is never undone)."""
    cut_at = cut_by_platform(connection, session_id)
    if cut_at is None:
        return False
    return not any(prompt.received_at > cut_at for prompt in (*routed.delivered, *routed.pending))


RESUMING = "resuming"
RESTING = frozenset({"idle", "suspended"})
"""States a main session rests in after its turn ended (`repeats_open`): `idle`, or `suspended` by the idle rule or
because its VM stopped or vanished; a pause for a reason after the turn is excluded by `paused_since`."""
TURN_ENDED_SQL = (
    "SELECT n.received_at FROM hub.session_transition w JOIN hub.session_transition n"
    " ON n.session_id = w.session_id AND n.seq = w.seq + 1"
    " WHERE w.session_id = %s AND w.state = 'working' AND n.state = 'idle' AND NOT COALESCE(n.reason, '') = ANY(%s)"
    " AND w.seq = (SELECT max(x.seq) FROM hub.session_transition x WHERE x.session_id = w.session_id"
    " AND x.state = 'working')"
)
"""SQL: the hub time of the `idle` that ended the session's newest turn - the transition right after its newest
`working` is an `idle` that is no cut (`CUT_REASONS`); no row when the newest turn did not end that way (primary key
of `hub.session_transition`, `session_transition_working`)."""


def turn_ended(connection: Connection, session_id: UUID) -> datetime | None:
    """When the session's newest turn ended with an `idle` that is no cut (`TURN_ENDED_SQL`), None otherwise: its rest
    began then. A session the platform cut, or one that left `working` for `resuming` or `suspended`, did not end its
    turn (`cut_by_platform`)."""
    row = connection.execute(TURN_ENDED_SQL, (session_id, sorted(CUT_REASONS))).fetchone()
    return None if row is None else cast(datetime, row[0])


_MODED = f"SELECT {moded_sql('s.task_id')} FROM hub.session s WHERE s.id = %s"
"""SQL: whether the task of the session is in the working mode that has a driver of its own."""


def _repeats_every_cause(connection: Connection, session_id: UUID) -> bool:
    """Whether the instruction is repeated for every cause the platform answers for (ADR-4685). A task whose working
    mode has a driver of its own stays as it was: only for the two cases `repeats_open` names."""
    row = cast(tuple[bool], connection.execute(_MODED, (session_id,)).fetchone())
    return not row[0]


def repeats_open(
    connection: Connection, session_id: UUID, was: str, routed: prompts.Routed, cause: str | None = None
) -> bool:
    """Whether the lost session rested (`RESTING`, or `resuming` from its rest) after a turn that ended to wait for work
    below it and no later prompt replaced its instruction, whatever ended it (ADR-4685; the caller decides whether the
    platform answers for the cause, `CAUSES`): the runner, the device or the watchdog took the session away, so the end
    of that work wakes nobody. The successor after a device failure asks the same without a `cause`
    (`agent_hub.sessions.failover`). A task whose working mode has a driver of its own stays as it was: only the two
    cases named below repeat its instruction (`_repeats_every_cause`).

    The first case: the hub's watchdog ended a resume of a resting session (`stalled` in `resuming`) whose turn ended to
    wait for work below it (`open_below`: a subagent or an operation at work when the rest began) and no prompt reached
    the hub after the rest began (task 01a29cae, 2026-12-22: the main session went idle for its subagent on another
    device, its device resumed it 2 minutes later and that resume never ended; the subagent's end woke nobody). Its
    instruction is unanswered like that of a cut turn: the attempt takes it again. A later prompt replaces it, as for a
    cut (`_repeats_cut`). A session paused for a reason after its turn (`paused_since`) is left as before: its device
    resumed it for a continuation the hub cannot see, so nothing is taken and the task stays `failed`.

    The same holds for a main session whose agent exited while it rested (`agent_exited` from `idle`, or from a
    `suspended` after its turn - by the idle rule, or because its VM stopped or vanished - `RESTING`) with work below
    it (task 01a29fc0, 2026-12-22: four main sessions waited `idle` for their subagents when their agent ended; the
    runner stopped the subagents with their parent, nothing woke the task, and it stood `failed` until a person
    wrote). Without work below it such a session only rests (`rests`), as before."""
    if was != RESUMING and was not in RESTING:
        return False
    named = cause == STALLED if was == RESUMING else cause == RESTS
    if not named and not _repeats_every_cause(connection, session_id):
        return False
    rested_at = turn_ended(connection, session_id)
    if rested_at is None or paused_since(connection, session_id, rested_at) or not open_below(connection, session_id):
        return False
    return not any(prompt.received_at > rested_at for prompt in (*routed.delivered, *routed.pending))


_RESUME_STALLED = (
    "SELECT s.depth = 0 AND s.state = 'failed' AND s.state_reason = %s AND s.retry_wait_until IS NULL,"
    " (SELECT p.state = %s FROM hub.session_transition p WHERE p.session_id = s.id ORDER BY p.seq DESC"
    " OFFSET 1 LIMIT 1)"
    " FROM hub.session s WHERE s.id = %s"
)
"""SQL: whether the session is a main session the hub's watchdog ended `stalled` with no continuation of a model error
due, and whether the transition before its failure was `resuming`."""
PAUSED_SINCE_SQL = (
    "SELECT EXISTS (SELECT 1 FROM hub.session_transition t WHERE t.session_id = %s AND t.state = 'suspended'"
    " AND t.received_at >= %s AND NOT COALESCE(t.reason, '') = ANY(%s))"
)
"""SQL: whether the session was `suspended` for a reason since its rest began - neither the idle timer (no reason)
nor a stopped or lost VM (`CUT_REASONS`): a credit, budget, model-quota or model-switch pause (primary key of
`hub.session_transition`)."""
REST_PAUSES = ("", *sorted(CUT_REASONS))
"""Reasons of a `suspended` after the turn ended that leave the session resting (`PAUSED_SINCE_SQL`)."""


def paused_since(connection: Connection, session_id: UUID, rested_at: datetime) -> bool:
    """Whether the session was paused for a reason since its rest began at `rested_at` (`PAUSED_SINCE_SQL`): a credit,
    budget, model-quota or model-switch pause, whose continuation its device keeps on the device only
    (`agent_runner.billing.pause`, `agent_runner.model.fallback`)."""
    row = cast(
        tuple[bool],
        connection.execute(PAUSED_SINCE_SQL, (session_id, rested_at, list(REST_PAUSES))).fetchone(),
    )
    return bool(row[0])


def resume_stalled(connection: Connection, session_id: UUID) -> bool:
    """Whether the main session failed `stalled` in a resume that began after its newest turn had ended (`turn_ended`):
    the watchdog ended a resume of a resting session (task 01a29cae, 2026-12-22). Such a session rests like one whose
    agent exited after its turn (`rests`), unless something of it is open. A session paused for a reason after its
    turn (`PAUSED_SINCE_SQL`: credit, budget, model quota, model switch) does not: the runner resumes it to hand over a
    continuation it keeps on the device only (`agent_runner.billing.pause`, `agent_runner.model.fallback`), which the
    hub cannot see, so the task stays `failed` as before (ADR-076, the rest rule of 2026-12-14)."""
    row = connection.execute(_RESUME_STALLED, (STALLED, RESUMING, session_id)).fetchone()
    if row is None or not (row[0] and row[1]):
        return False
    rested_at = turn_ended(connection, session_id)
    return rested_at is not None and not paused_since(connection, session_id, rested_at)


_BEFORE_FAILED = (
    "SELECT s.depth = 0 AND s.state = 'failed' AND s.state_reason = %s AND s.retry_wait_until IS NULL,"
    " (SELECT p.state = 'idle' OR (p.state = 'suspended' AND p.reason = ANY(%s)) FROM hub.session_transition p"
    " WHERE p.session_id = s.id ORDER BY p.seq DESC OFFSET 1 LIMIT 1)"
    " FROM hub.session s WHERE s.id = %s"
)
"""SQL: whether the session is a main session that failed `RESTS` with no continuation of a model error due, and
whether the transition before its failure was `idle` or a `suspended` of `CUT_REASONS` (`rests`)."""

_OPEN_BELOW = (
    "WITH RECURSIVE tree (id) AS (SELECT %(session)s::uuid UNION ALL"
    " SELECT c.id FROM hub.session c JOIN tree ON c.parent_session_id = tree.id),"
    " rest (at) AS (SELECT COALESCE((SELECT n.received_at FROM hub.session_transition w"
    " JOIN hub.session_transition n ON n.session_id = w.session_id AND n.seq = w.seq + 1"
    " WHERE w.session_id = %(session)s AND w.state = 'working' ORDER BY w.seq DESC LIMIT 1), '-infinity'::timestamptz))"
    " SELECT EXISTS (SELECT 1 FROM rest, tree JOIN hub.session c ON c.id = tree.id WHERE c.id <> %(session)s"
    " AND (c.ended_at IS NULL OR c.ended_at > rest.at) AND NOT EXISTS (SELECT 1 FROM hub.session_transition w"
    " JOIN hub.session_transition n ON n.session_id = w.session_id AND n.seq = w.seq + 1 WHERE w.session_id = c.id"
    " AND w.seq = (SELECT max(x.seq) FROM hub.session_transition x WHERE x.session_id = c.id AND x.state = 'working')"
    " AND n.state = 'idle' AND NOT COALESCE(n.reason, '') = ANY(%(cut)s) AND n.received_at <= rest.at)),"
    " EXISTS (SELECT 1 FROM rest, tree JOIN hub.operation o ON o.session_id = tree.id"
    " WHERE o.state = ANY(%(open)s) OR o.finished_at > rest.at),"
    " EXISTS (SELECT 1 FROM hub.session_ping p WHERE p.session_id = %(session)s AND p.delivered_at IS NULL"
    " AND p.next_at IS NOT NULL)"
)
"""SQL: whether work of the session or of a session below it was open when its rest began (`open_below`): a
descendant whose newest turn did not end, an operation that was not final, and an ended step the session was never told
of (the index `session_ping_undelivered`). Reads the descendants through the index
`session_parent`, their transitions through the primary key of `hub.session_transition` and the operations through
`operation_session`."""


def open_below(connection: Connection, session_id: UUID) -> bool:
    """Whether the main session left work open below it when it rested (`rests`); its rest began with the transition
    after its newest `working` (an `idle` that ended the turn, `rests` checked that it was no cut), hub time.

    - **A subagent at work**: a session of its tree below it whose newest turn had not ended when the rest began - no
      `working` yet (its first instruction is unanswered), the transition after its newest `working` is no `idle`
      that ended the turn (it still works, it failed or was stopped from `working`, or the platform cut it,
      `CUT_REASONS`), or that `idle` came after the rest began (its `subagent.finished` came too late to wake the main
      session) - and that had not ended before the rest began (one that ended earlier told the main session, which
      worked again after it). When the parent fails, the runner stops its children
      (`agent_runner.subagents.turns.Turns.parent_ended`) and a child's end pings only a parent that has not ended, so
      such a turn is lost; the answer stays the same after the child ended, because it reads the child's history, not
      its state.
    - **An operation at work**: an operation of the tree that is not final, or that became final after the rest began.
      The runner goes on executing it when its session failed, but its `operation.finished` wakes only an `idle` or
      `suspended` main session (`agent_runner.pings.wake`), so nobody reads its result; the answer stays the same after
      it became final (`finished_at` is later than the rest). One that became final before the rest was answered in
      the turn (or woke it for a later turn), so its result is in the conversation the next session restores.
    - **An ended step nobody told it** (ADR-4685): an operation that became final while the session still worked, and
      whose ping no tool call of that turn delivered. Only the device's acknowledgement counts as the delivery, no turn
      the hub heard of since (`agent_hub.notifications.steps`)."""
    row = connection.execute(
        _OPEN_BELOW, {"session": session_id, "cut": sorted(CUT_REASONS), "open": list(OPEN_OPERATIONS)}
    ).fetchone()
    return bool(row is not None and any(row))


def rests(connection: Connection, task_id: UUID, session_id: UUID) -> bool:
    """Whether the failed main session only rests (addendum of 2026-12-14 to ADR-076): it failed `agent_exited` after
    its turn had ended - it was `idle`, or `suspended` because its VM stopped or vanished (`CUT_REASONS`), in either
    order of the guest's report and the runner's pause - and nothing of it is open: its newest turn was not cut off
    (`cut_by_platform`), no prompt of it is undelivered, the runner owes it no continuation of a turn a model error
    ended (`session.retry_wait_until`, which the hub keeps as it was when the session ended,
    `agent_hub.models.outbox.LIVE_ONLY`), and no subagent or operation below it was at work (`open_below`). The task
    then waits like an idle task
    (`agent_hub.sessions.derive.task_state`), and its next prompt, a conflict notice of the pull request watch
    (`agent_hub.contexts.watch`) or a due run of its monitor (`agent_hub.monitorops.placement`, only while the mode
    `monitor` is on, never after a person's stop and never again after a session the monitor started has failed)
    starts a new main session restored from the newest checkpoint; the session row keeps `failed` and its reason.
    The same holds for a main session the hub's watchdog ended `stalled` in a resume that began after its turn had
    ended (`resume_stalled`, task 01a29cae of 2026-12-22): the resume did not come back, but nothing of the session was
    lost with it - unless a credit, budget, model-quota or model-switch pause came after its turn (`PAUSED_SINCE_SQL`).
    Every other failure keeps the task `failed`."""
    failed, ended = cast(
        tuple[bool, bool | None],
        connection.execute(_BEFORE_FAILED, (RESTS, sorted(CUT_REASONS), session_id)).fetchone(),
    )
    if not (failed and ended) and resume_stalled(connection, session_id):
        failed, ended = True, True
    # A session a person stopped needs no check of its own here: a stop moves a session that has a device to
    # `stopping` at once (`agent_hub.tasks.service.control`), so the transition before its failure is `stopping`,
    # never `idle` or `suspended`, and one without a device ends `stopped`. A stop sent to a session that had
    # already failed moves nothing and does not change this answer; only its audit row is written, which the pull
    # request watch reads as a person's stop (`failover.held`), so a conflict notice then waits for a person.
    if not (failed and ended) or cut_by_platform(connection, session_id) is not None:
        return False
    if prompts.routing(connection, [task_id])[str(session_id)].pending:
        return False
    return not open_below(connection, session_id)


TURN_DONE_SQL = (
    "EXISTS (SELECT 1 FROM hub.session_transition w JOIN hub.session_transition n"
    " ON n.session_id = w.session_id AND n.seq = w.seq + 1 WHERE w.session_id = s.id AND w.state = 'working'"
    " AND n.state = 'idle' AND NOT COALESCE(n.reason, '') = ANY(%s) AND EXISTS (SELECT 1 FROM hub.session_transition"
    " l WHERE l.session_id = s.id AND l.seq > n.seq AND l.state = 'working'))"
)
"""SQL over `hub.session s`: the session finished a turn and went on with the next one (`working` followed by an
`idle` that is not the platform's cut, `CUT_REASONS`, and a later `working`). A turn that ended only to fail - the
failed turn of a conversation that no longer fits, which `agent_hub.sessions.overflow` ends - is no progress: a
session whose every new conversation overflows at once still runs out of attempts."""


ATTEMPT_NUMBER_SQL = (
    "COALESCE((SELECT CASE WHEN a.done THEN 1 WHEN a.reason = %(attempt_reason)s THEN COALESCE(a.attempt, 0) + 1"
    " ELSE 1 END FROM (SELECT (SELECT t.reason FROM hub.session_transition t WHERE t.session_id = s.id AND t.seq = 1)"
    f" AS reason, s.recovery_attempt AS attempt, {TURN_DONE_SQL.replace('%s', '%(attempt_cut)s')} AS done,"
    " s.created_at, s.id FROM hub.session s WHERE s.task_id = {task} AND s.depth = 0) a"
    " WHERE a.done OR a.reason = %(attempt_reason)s OR NOT COALESCE(a.reason = ANY(%(attempt_retry)s), false)"
    " ORDER BY a.created_at DESC, a.id DESC LIMIT 1), 1)"
)
"""`attempt_number` as one SQL expression over the task `{task}` (a parameter, or a column of an outer query: the
pr-watch reads it for every candidate of a report in its one statement, `agent_hub.contexts.watch._START_FACTS`), with
the parameters `ATTEMPT_PARAMS`: the task's main sessions newest first up to the first that ends the walk - one that
finished a turn (1), an attempt of this platform (its number + 1) or one that took over no prompts (1) - and 1 for a
task without such a session. The scan stops at that session (`LIMIT 1`) instead of reading every main session of the
task."""
ATTEMPT_PARAMS: dict[str, Any] = {
    "attempt_reason": REASON,
    "attempt_cut": sorted(CUT_REASONS),
    "attempt_retry": list(prompts.RETRY_REASONS),
}


def attempt_number(connection: Connection, task_id: UUID) -> int:
    """The number the next attempt of the task gets: 1 + the number of the last attempt in the current row (module
    docstring, "Limit against loops"). A session that finished a turn ends the row: what failed after it is a new
    fault, not the same one again. Read by `ATTEMPT_NUMBER_SQL`, the one place of this count."""
    row = cast(
        tuple[int],
        connection.execute(
            "SELECT " + ATTEMPT_NUMBER_SQL.format(task="%(attempt_task)s"), {**ATTEMPT_PARAMS, "attempt_task": task_id}
        ).fetchone(),
    )
    return int(row[0])


def planned(
    connection: Connection,
    task: TaskRow,
    session_id: UUID,
    cause: str | None,
    *,
    was: str,
    now: datetime,
    placing: bool = False,
) -> Plan | None:
    """The next attempt after `session_id` of the locked task failed with `cause` in state `was`, None when none is
    due; at the limit the hub gives up and records it (module docstring). `placing`: the session never got a VM, so
    the limit holds the attempt back instead (`Plan.held`), and it is placed again also without a prompt: a session
    that started without one (KONZEPT E-56) waits for its person on the next device as it would have here."""
    if not _applies(connection, task, session_id, cause, now):
        return None
    stopped, interrupted = failover.held(connection, session_id)
    if stopped or was == STOPPING:
        return None
    routed = prompts.routing(connection, [task.id])[str(session_id)]
    # a turn that runs, or whose failure the caller names as the turn's (`was`: the overflow job, whose session's
    # failed turn ended idle): always; a turn that was broken off, or that ended to wait for work below it and whose
    # resume then stalled: unless a later prompt replaced it
    cut = (
        was == WORKING
        or _repeats_cut(connection, session_id, routed)
        or repeats_open(connection, session_id, was, routed, cause)
    )
    broken_off = cut and not interrupted
    again = routed.delivered[-1:] if broken_off else ()
    # the order to repair an entry of a list is a notice and no prompt (ADR-5456): the attempt gets it again
    ordered = partial(prompts.order_unanswered, connection, session_id, broken_off=broken_off)
    if not (again or routed.pending or placing or ordered()):
        return None
    attempt = attempt_number(connection, task.id)
    held = placing and attempt > MAX_ATTEMPTS
    if attempt > MAX_ATTEMPTS and not held:
        audit(
            connection,
            HUB,
            EXHAUSTED,
            task,
            now,
            detail={"cause": cause, "attempts": MAX_ATTEMPTS},
            session_id=session_id,
            target=("session", session_id),
        )
        return None
    carried = (None, None) if again else carried_marks(connection, session_id, routed)
    number = min(attempt, MAX_ATTEMPTS)
    return Plan(str(cause), number, tuple(again), routed.pending, carried, held)  # one of `CAUSES` (`_applies`)


def hurry(connection: Connection, session_id: UUID, wg_id: UUID, effects: Effects) -> None:
    """A person wrote in the task while its automatic attempt waits for its time: it waits no longer, and the
    scheduler's worker places it right after the answer (`agent_hub.scheduler.core.after_answer`, #4724), not the job's
    next run. Any other waiting session is left as it is, and so is an attempt whose wait ended already."""
    ended = connection.execute(
        "UPDATE hub.session SET not_before = NULL WHERE id = %s AND recovery_of IS NOT NULL AND device_id IS NULL"
        " AND not_before IS NOT NULL",
        (session_id,),
    )
    if ended.rowcount:
        after_answer(effects, wg_id)


def _starter(connection: Connection, session_id: UUID) -> UUID | None:
    """Who started the session that ended: the attempt that takes over no prompt of it is attributed to that person."""
    row = connection.execute("SELECT triggered_by FROM hub.session WHERE id = %s", (session_id,)).fetchone()
    return None if row is None else cast("UUID | None", row[0])


def start(
    connection: Connection,
    task: TaskRow,
    failed: UUID,
    plan: Plan,
    *,
    now: datetime,
    effects: Effects,
    wait: bool = True,
) -> UUID:
    """Create the attempt after the failure of `failed` is stored (module docstring); its ID. It waits unplaced until
    its time; the scheduler places it then (`agent_hub.scheduler.reschedule`). `wait` False: its time is now (a prompt
    a person waits for was never delivered, `agent_hub.failover.watchdog`), and the scheduler's worker places it right
    after the caller's commit (`agent_hub.scheduler.core.after_answer`, #4724). After a start without a model access
    the hub chooses the program of a task that never worked again (`agent_hub.sessions.rechoice`), but not when only the
    device kept it from its access: another one is tried for the same program first."""
    takes = (*plan.again, *plan.pending)
    if plan.again:
        connection.execute(
            "UPDATE hub.session SET redeliver_event_id = %s WHERE id = %s", (plan.again[0].event_id, failed)
        )
    created = max([now + prompts.TICK, *(prompt.received_at + prompts.TICK for prompt in takes)])
    session_id = UUID(uuid7(int(created.timestamp() * 1000)))
    backoff = settings.refusal_hold_seconds() if plan.held else BACKOFF_SECONDS[plan.attempt - 1]
    not_before = created + timedelta(seconds=backoff if wait else 0)
    if plan.again:
        pinned = contexts.newest(connection, str(task.id))
        marks: failover.Marks = (failed, None if pinned is None else pinned["object_id"])
    else:
        # a chain of attempts: the instruction is still the earlier session's (module docstring); `failover_of` carries
        # the cut of ADR-631 along (`derive.failover_cut_sql` reads it from the session it names)
        marks = plan.carried
    if plan.cause in model_kinds.REASONS and not health.device_access(connection, failed):
        rechoice.choose_again(connection, task, created)
    create_main_session(
        connection,
        task,
        session_id,
        NoPlacement(WAITING),
        created,
        actor=HUB,
        effects=effects,
        reason=REASON,
        triggered_by=prompts.first_author(connection, takes) if takes else _starter(connection, failed),
        # with its row, as for every session that continues another one: the decision of its model access reads the
        # binding of that session (ADR-791 section 2) when the scheduler places the attempt
        continues=Continues(*marks),
    )
    connection.execute(
        "UPDATE hub.session SET not_before = %s, recovery_of = %s, recovery_cause = %s, recovery_attempt = %s"
        " WHERE id = %s",
        (not_before, failed, plan.cause, plan.attempt, session_id),
    )
    audit(
        connection,
        HUB,
        RECOVERED,
        task,
        created,
        detail={
            "from_session": str(failed),
            "cause": plan.cause,
            "attempt": plan.attempt,
            "attempts": MAX_ATTEMPTS,
            "not_before": format_time(not_before),
        },
        session_id=session_id,
        target=("session", session_id),
    )
    effects.org_frame(task.org_id, "session", rows.session_frame(connection, session_id))
    if not wait:
        after_answer(effects, task.wg_id)
    return session_id
