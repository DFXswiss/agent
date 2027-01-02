"""The hub ends and starts again a session whose conversation stays too long for the model (ADR-064 section 1a).

The incident of 2026-12-10: a session's conversation outgrew the model's context window, its agent program could not
compact it, and every later turn - and every new session of the task, which restored the same conversation - ended on
"Prompt is too long" until a person stepped in. The device decides nothing about it (KONZEPT E-71): its runner carries
the facts of its guest (audit `session.context_fact`, stored on the session row by `agent_hub.contexts.outbox` with the
time of the guest's record, so they are ordered as the guest saw them, also when one push carries several) - the
provider refused a request as too long (`overflow_at`), a compaction started (`compaction_started_at`) or finished
(`compaction_finished_at`), a turn failed (`turn_failed_at`) or finished without a failure (`turn_finished_at`), the
provider accepted a request of the agent's own loop again (`answered_at`: the first such answer after an overflow or a
restart of the guest's API process) - and the hub's receive time of the newest of them (`context_fact_received_at`).

`run(context)` (job `sessions.overflow`, every `INTERVAL_SECONDS` of `agent_hub.failover.jobs`) ends a session that

- is `idle`, or `suspended` only because it rests, on an online device and not marked interrupted. While sessions wait
  for room a device pauses a resting session after `agent_hub.device.decisions.PRESSURE_IDLE_SECONDS`, before the grace
  below has passed. One paused for a reason of its own (a credit, budget, model-quota or model-switch pause, not in
  `recovery.REST_PAUSES`) is left: its device continues it. A suspended one could be resumed, and the person may have
  begun a new conversation before the pause, so it is ended only with the proof that the hub knows of none
  (`_PROVEN_SQL`, read from the audit rows, whose order is the order of the device's outbox):
  * its newest overflow came with the fact `renewal_watched` of the same time: its guest marks a new conversation, its
    runner reports one, and this hub takes the report;
  * the session was not resumed since that overflow: a resume may go to another VM, and what the former one still
    held is never read;
  * the fact `suspension_read` came after the newest `suspended`: the runner has read the guest's journal up to this
    suspension, and the facts it found there came before. The `suspended` alone does not say so, because the runner
    reports its own pause before it has read what the guest wrote until then.

  Without one of them - an older guest, runner or hub at the time of the overflow or of the suspension, a journal still
  unread or lost with its VM, a VM or device that stopped before the guest suspended the session, a fact of an earlier
  suspension - it is left alone, for as long as the proof is missing. The next turn on that conversation brings a new
  overflow. The proof does not cover a hub or a runner that goes back to an older version and forward again between the
  overflow and the suspension: a new conversation reported in between is lost,
- had an overflow and its newest turn end is a failure (`turn_failed_at` set, `turn_finished_at` absent or older).
  The failed turn may be older than the newest overflow: the agent program compacts after the failed turn, and when
  the provider refuses its summary request as too long as well, the gateway reports a newer overflow without a new
  turn end and without `PostCompact` - that conversation cannot be compacted. That failed turn end is at most
  `TURN_SPAN_SECONDS` after the newest overflow: a turn that fails much later failed for another reason,
- has no compaction that finished and no new conversation a person began in the terminal after the newest overflow
  (`compaction_finished_at` absent or older; `agent_hub.contexts.outbox.FACT_COLUMNS`), no turn
  that finished without a failure after it (`turn_finished_at` absent or older) and no accepted request of the agent's
  own loop after it (`answered_at` absent or older): the agent program got past that overflow - a request refused as
  too long that the agent program retried smaller ("input length and max_tokens exceed context limit"), a too-long
  side request - so a later unrelated failure of that turn, or a rate limit days later, ends nothing, and
- got no fact for `GRACE_SECONDS` by the hub's clock (`context_fact_received_at`): the agent program compacts by itself
  right after such a turn ("Prompt is too long", then `PreCompact`, its summary request in the compaction window of the
  guest's gateway, `PostCompact`), and a compaction that finishes in time leaves the session alone - the next turn fits
  again; a compaction still running keeps reporting nothing, so its start restarts the grace,

`failed` with the reason `context_overflow` (actor the hub), sends its device the hint `reconcile` - the runner no
longer finds the session in its desired state and stops it in the VM - and, for a main session, lets
`agent_hub.sessions.recovery` start the next attempt with the instruction of that failed turn (`was` `working`: the
turn did not finish) within its limit. The attempt and every later start of the task are offered none of the failed
session's checkpoints (`agent_hub.contexts.start_failures.overflowed`): the runner starts a new conversation.

Each session is handled in a transaction of its own, under the lock order of the tasks area with `SKIP LOCKED` (the
audit lock first, then the task row and the session row, as `agent_hub.failover.watchdog`), and its facts are read
again under the lock. The function answers the number of sessions ended; each is logged (`session_overflowed`).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.contexts.outbox import CONTEXT_FACT, RENEWAL_WATCHED, SUSPENSION_READ
from agent_hub.contexts.start_failures import CONTEXT_OVERFLOW
from agent_hub.db.pool import transaction
from agent_hub.scheduler import load
from agent_hub.sessions import prompts, recovery
from agent_hub.sessions.derive import FAILED, INTERRUPTED_SQL, RESUMING, SUSPENDED, WORKING
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, TaskRow
from agent_hub.sessions.transitions import SessionRow, record

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.sessions.overflow")
GRACE_SECONDS = 600
"""How long the hub leaves a session after the newest fact of its conversation reached it (its failed too-long turn,
or a compaction it started since) before it ends it (module docstring): a compaction of a long conversation takes up
to a few minutes."""
INTERVAL_SECONDS = 30.0
"""How often `run` looks (`agent_hub.failover.jobs`)."""
RECONCILE_HINT = "reconcile"
TURN_SPAN_SECONDS = 600
"""The longest a failed turn end may come after the newest overflow and still count as its consequence (by the guest's
times): the turn the provider refused as too long ends within seconds (`StopFailure`); a turn that fails much later
failed for another reason (module docstring)."""
_RESTING = ", ".join(f"'{reason}'" for reason in recovery.REST_PAUSES)
DUE_SQL = (
    f"(s.state = 'idle' OR (s.state = 'suspended' AND COALESCE(s.state_reason, '') IN ({_RESTING})))"
    " AND s.overflow_at IS NOT NULL AND s.turn_failed_at IS NOT NULL"
    " AND (s.turn_finished_at IS NULL OR s.turn_finished_at < s.turn_failed_at)"
    f" AND s.turn_failed_at <= s.overflow_at + interval '{TURN_SPAN_SECONDS} seconds'"
    " AND (s.compaction_finished_at IS NULL OR s.compaction_finished_at < s.overflow_at)"
    " AND (s.turn_finished_at IS NULL OR s.turn_finished_at < s.overflow_at)"
    " AND (s.answered_at IS NULL OR s.answered_at < s.overflow_at)"
    " AND s.context_fact_received_at <= %s"
)
"""SQL over `hub.session s`: the session's conversation stays too long (module docstring); the parameter is
`now - GRACE_SECONDS`."""
_CANDIDATES = (
    f"SELECT s.id, s.task_id, s.state FROM hub.session s WHERE {DUE_SQL} AND s.device_id IS NOT NULL"
    f" AND NOT {INTERRUPTED_SQL}"
    " AND EXISTS (SELECT 1 FROM hub.device_presence p WHERE p.device_id = s.device_id AND p.disconnected_at IS NULL"
    " AND p.last_heartbeat_at > %s)"
    " ORDER BY s.created_at, s.id"
)
_SUSPENDED_ROW, _RESUMING_ROW = f"session.{SUSPENDED}", f"session.{RESUMING}"
_PROVEN_SQL = (
    "SELECT s.id FROM hub.session s JOIN hub.audit a ON a.session_id = s.id WHERE s.id = ANY(%s)"
    f" AND a.action IN ('{CONTEXT_FACT}', '{_SUSPENDED_ROW}', '{_RESUMING_ROW}') GROUP BY s.id"
    f" HAVING COALESCE(max(a.seq) FILTER (WHERE a.action = '{_RESUMING_ROW}'), 0)"
    f" < min(a.seq) FILTER (WHERE a.action = '{CONTEXT_FACT}' AND a.detail ->> 'fact' = '{RENEWAL_WATCHED}'"
    " AND a.detail ->> 'at' = to_char(s.overflow_at AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.MS\"Z\"'))"
    f" AND max(a.seq) FILTER (WHERE a.action = '{_SUSPENDED_ROW}')"
    f" < max(a.seq) FILTER (WHERE a.action = '{CONTEXT_FACT}' AND a.detail ->> 'fact' = '{SUSPENSION_READ}')"
)
"""Of the given suspended sessions those with the proof that the hub knows of every new conversation begun before this
suspension (module docstring): `renewal_watched` of the newest overflow, no resume behind it, and `suspension_read`
behind the newest `suspended`. A row that is missing compares as NULL, which is no proof."""


@dataclass(frozen=True)
class Overflowed:
    """A locked session whose conversation stays too long: its device, depth and state."""

    id: UUID
    device_id: UUID
    depth: int
    state: str


def _proven(connection: Connection, session_ids: list[UUID]) -> set[UUID]:
    """`_PROVEN_SQL` of the sessions."""
    if not session_ids:
        return set()
    return {found for (found,) in connection.execute(_PROVEN_SQL, (session_ids,)).fetchall()}


def _locked(
    connection: Connection, task_id: UUID, session_id: UUID, now: datetime
) -> tuple[TaskRow, Overflowed] | None:
    """The task and the session, both locked `SKIP LOCKED`, when the session is still due, a suspended one only with
    the proof of `_proven`; None otherwise."""
    task = connection.execute(
        "SELECT id, org_id, wg_id, owner_id, state, state_reason FROM hub.task WHERE id = %s"
        " FOR NO KEY UPDATE SKIP LOCKED",
        (task_id,),
    ).fetchone()
    if task is None:
        return None
    found = connection.execute(
        f"SELECT s.id, s.device_id, s.depth, s.state FROM hub.session s WHERE s.id = %s AND {DUE_SQL}"
        " FOR NO KEY UPDATE SKIP LOCKED",
        (session_id, now - timedelta(seconds=GRACE_SECONDS)),
    ).fetchone()
    if found is None:
        return None
    session = Overflowed(*cast(tuple[UUID, UUID, int, str], found))
    if session.state == SUSPENDED and not _proven(connection, [session.id]):
        return None
    return TaskRow(*task), session


def handle(connection: Connection, task_id: UUID, session_id: UUID, now: datetime, effects: Effects) -> bool:
    """End one session whose conversation stays too long (module docstring); whether it ended."""
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    locked = _locked(connection, task_id, session_id, now)
    if locked is None:
        return False
    task, found = locked
    row = SessionRow(found.id, task.id, found.device_id, found.state)
    plan = None
    if found.depth == 0:
        # the failed turn did not finish its instruction: the attempt repeats it (`recovery.planned`, `was`)
        plan = recovery.planned(connection, task, found.id, CONTEXT_OVERFLOW, was=WORKING, now=now)
    record(
        connection,
        task,
        row,
        FAILED,
        CONTEXT_OVERFLOW,
        at=now,
        received_at=now,
        actor=HUB,
        effects=effects,
        derive=not plan,
    )
    if plan is not None:
        recovery.start(connection, task, found.id, plan, now=now, effects=effects)
    prompts.carry_over(connection, task, found.id, now, effects, by_device=False, create=plan is None)
    effects.hint(found.device_id, RECONCILE_HINT, {})
    LOG.warning("session_overflowed session_id=%s", found.id)
    return True


def run(context: Any) -> int:
    """One pass (module docstring); the number of sessions ended."""
    with transaction(context.pool) as connection:
        now = context.clock()
        found = connection.execute(
            _CANDIDATES,
            (
                now - timedelta(seconds=GRACE_SECONDS),
                load.online_after(now, context.config.device_online_seconds),
            ),
        ).fetchall()
        # asked here too, so a session that is left alone takes no audit lock in every pass
        proven = _proven(connection, [session_id for session_id, _task, state in found if state == SUSPENDED])
    ended = 0
    for session_id, task_id, state in found:
        if state == SUSPENDED and session_id not in proven:
            continue
        effects = Effects()
        with transaction(context.pool) as connection:
            ended += handle(connection, task_id, session_id, context.clock(), effects)
        effects.flush()
    return ended
