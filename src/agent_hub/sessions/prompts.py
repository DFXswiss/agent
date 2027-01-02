"""Which prompt belongs to which main session and which ones were delivered (03-api.md sections 4.6.3, 6.1).

The hub keeps no prompt table: everything is derived from rows it already has (also the stored starts, "Starts").

- **Routing.** Prompts address the task (`prompt` events with the task's ID, ordered by `scope_seq`). A prompt belongs
  to the main session that was current when the hub received it: the newest session of depth 0 with `created_at <=
  received_at` (a new main session and the prompt that caused it are stored in one transaction with the same hub time;
  `agent_hub.tasks.service.add_prompt` serialises the follow-ups of a task and reads the hub time after that, later
  than the newest main session, so a prompt is never received before a session a concurrent follow-up created; a
  session created outside that lock can still come after a prompt's time was read, and the prompt then belongs to the
  session before it, "Starts").
  **Carry-over (KOR-11, NA-04).** A main session that ended `stopping`/`stopped` hands the prompts it did not deliver
  to the next main session of the task (before that session's own prompts, in event order), so a follow-up routed to a
  session that the device ends in the same instant is not lost. A `failed` session keeps them: the task shows the
  failure with "Retry" (06-web.md section 4.4), which sends the newest prompt again, and that must not be delivered
  twice - except for a session the device refused with `capacity_exhausted`: the hub's next attempt (a main session
  whose first transition `requested` carries that reason, `agent_hub.sessions.retry`) takes them over (KOR-14); the
  same holds for a session that failed `model_access_unavailable` and the attempt the hub creates once the owner
  connected model access (`agent_hub.sessions.model_retry`, ADR-079), for the successor after a device failure
  (first transition `requested` with `device_failed`, `agent_hub.sessions.failover`), for the successor of a start the
  hub ended on a device without the task's chosen model (first transition `requested` with `model_outdated`,
  `agent_hub.models.choice.replace_outdated`) and for the hub's attempt after a
  failure the platform is responsible for (`platform_recovery`, `agent_hub.sessions.recovery`, HOT-51) and for the
  session the conflict watch starts in its place (`platform_branch`, `agent_hub.contexts.watch`, ADR-608). **Device
  failure (ADR-087 section 3) and platform recovery:** a lost session whose turn was running hands on the prompt
  stored as its `redeliver_event_id` as well, first: the interrupted turn did not finish, so its successor gets that
  instruction again.
- **Next session.** When the device itself ends the newest main session of an open task (`stopped`, not after a
  user's "Stop", audit `session.control`) after it delivered a prompt, while prompts are pending there, `carry_over`
  creates the next main session at once, placed by the scheduler, which delivers them. A session the user ended
  starts nothing: its prompts wait for the next follow-up, whose new main session delivers them first. **A move**
  (ADR-631 section 3 step 4): `carry_over` also creates the next main session after every end of a session a move
  released - the device's `device_short`, the watchdog's and a device failure's end of such a session -, also without
  a delivered prompt, on the stored target with its room checked again, and after a cut with the cut turn's prompt
  first - unless a person asked to stop that session (`session.control` `stop`): then none follows, as after every
  user's "Stop".
- **Delivery.** A session enters `working` exactly when Claude Code accepted a prompt (the UserPromptSubmit hook,
  05-runner.md section 6.1 step 7 and 6.2 step 4), and prompts of one session are delivered strictly in event order. A
  prompt the guest refused (outbox audit item `session.prompt_refused`, 05-runner.md section 6.2 step 3) is consumed as
  well (it must never be delivered again, and the next one must not be taken for it). A step - a transition into
  `working` or a refusal - can only deliver a prompt the hub received before it, so each step, in the order the hub
  received them, takes the session's next prompt only when that prompt is older than the step (`delivered_count`); a
  step before the next prompt delivers nothing. Counting the steps alone (the first n prompts done after n steps) took
  a prompt sent to an idle session as delivered when an earlier turn had been counted without a prompt of a person
  (2026-12-03: the prompt was never handed to the session, the watchdog saw nothing pending and `task queue` showed
  nothing, until the same prompt was sent again 25 minutes later). Steps the hub received before the time-matching
  began (`hub.prompt_steps_by_time`, migration `0083_prompt_steps_by_time`) are still counted by number, only against
  the prompts received before it, so the routing recorded under the counting rule stays as it was and nothing already
  delivered becomes pending again. A transition into `working` with the reason `platform_prompt` was started by a
  prompt the platform wrote itself (a conflict notice of the watch, a continuation; the device reports it so) and is
  not counted: before, such a notice made the hub take the next instruction of a person as delivered, and the device
  dropped it. Neither is a transition with the reason `typed_prompt` (a turn of
  text typed into the pane, KONZEPT E-52 and the window of E-56): it consumes no prompt of the queue.
- **Withdrawal (KOR-46, ADR-083 section 3).** A prompt whose withdrawal is confirmed (`hub.prompt_withdrawal`
  `withdrawn_at`: at once for a session without a device, else when the device reported `session.prompt_withdrawn`)
  leaves the routing by its event ID: it never counts as delivered and the rest keep their order. The device reports
  a withdrawal through the same ordered outbox as the transitions, so the hub learns of it before the acceptance of a
  later prompt; the failure of a start goes ahead of the outbox only while no such report waits before it (ADR-048). A
  prompt that is pending in several sessions (the ended session and the one it was carried to) is **held** by the last
  of them (`holders`).

- **Starts (ADR-1191, KONZEPT E-87).** The routing of a main session depends on the ones before it only through what
  its predecessor hands on. A main session whose predecessor ended (`stopped`/`failed`) and hands it nothing is a
  **start**: it and every later main session are routed alike from it on, with the prompts the hub received since its
  creation, without the sessions and prompts before it. A start `F` recorded from a committed state stays one exactly
  while nothing is added before it - this is the condition a reader checks, not an assumption about the writers:
  1. No prompt event of the task with a receive time before `F.created_at` appears after the record. The writers do
     not exclude it: `add_prompt` reads its time under the task's prompt lock (`tasks.service._prompt_time`) but a main
     session may be created outside that lock while the prompt's transaction is still open (a device failure's
     successor, a carry-over, an attempt: they hold only the task lock), and `POST /v1/events` stores a prompt with the
     hub clock and no lock of the task at all. So each start keeps `seq_mark`, the highest `scope_seq` of the task's
     prompts in its workgroup's scope it saw (the only prompts the routing reads; `scope_seq` is counted per scope);
     events of one scope commit in the order of their `scope_seq` (the scope head row is held from the number to the
     commit, `agent_hub.events.store`), so every such prompt it did not see has a higher one, and a start is used only
     while no prompt event of the task in that scope above its mark was received before it.
  2. No main session ordered before `F` appears after the record: each start keeps `sessions_before`, the number of
     main sessions before it, and is used only while that number holds.
  3. Every main session from the start before on up to `F`'s predecessor has ended (`stopped`/`failed`) when the start
     is recorded (`record_starts`): such a session takes no further transition (`derive.TRANSITIONS`), its
     `redeliver_event_id` is final (it is written only in the transaction that ends that session: `carry_over`,
     `failover.successor`, `recovery.start` after the end their caller records), and what can still reach it - a late
     refusal, a confirmed withdrawal - only removes prompts from its lists, which never makes a fully delivered list
     pending again (a step more never delivers less; a prompt less never leaves a later one undelivered).
  The starts read before the routing (`_marks`), so a row's fingerprint is never newer than what the routing saw.
  `record_starts` stores them (`hub.prompt_route_start`) in the transaction that creates the next main session
  (`agent_hub.sessions.lifecycle`) or that ends the predecessor while the next one exists
  (`agent_hub.sessions.transitions`), and the job `prompts.route_starts` (`agent_hub.sessions.jobs`) those of the
  history; each first tries the task's prompt lock and skips the task while a follow-up holds it (its prompt would fail
  check 1 at once). `routing_of` routes asked main sessions from the newest start before them that passes checks 1 and
  2 (`STARTS_OF_SESSIONS_SQL`): `GET /v1/device/state` read and routed every prompt of the device's tasks on every
  request before (about 48,000 for 30 tasks, 300 ms warm and seconds cold, 2026-12-15).

`pending_prompts` lists the undelivered prompts of live, not stopping sessions; `delivered_prompt_event_ids` the last
100 delivered prompt IDs of every listed session (a runner after a store wipe never delivers them again).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents.store import acting_user
from agent_hub.capacity import room
from agent_hub.crypto.ids import uuid7
from agent_hub.db import kept
from agent_hub.db.arrays import uuid_array
from agent_hub.scheduler import load
from agent_hub.scheduler.core import Decision, Placement
from agent_hub.sessions.derive import DEVICE_FAILED, FAILED, MODEL_OUTDATED, RUNNER_NOT_UPDATED, STOPPED, STOPPING
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.lifecycle import NOTHING, Continues, create_main_session
from agent_hub.sessions.taskstate import HUB, TaskRow, audit
from agent_hub.usage import binding

Connection = psycopg.Connection[Any]
DELIVERED_KEEP = 100
TICK = timedelta(microseconds=1)
STEP_SKEW = timedelta(seconds=1)
"""How much earlier than a prompt the hub may record the step that delivered it (receive times written by different
hub processes); a real delivery takes longer than this (hint, pull, registration, typing, hook, journal, outbox). A
stray step received in this second before a prompt takes it as well (03-api.md section 4.6.4, "Delivered", Limit)."""
CARRIED = frozenset({STOPPING, STOPPED})
"""End states whose undelivered prompts go to the next main session."""
RETRY_REASON = "capacity_exhausted"
"""The reason of the first transition (`requested`) of the hub's attempt after a refusal for lack of capacity."""
MODEL_RETRY_REASON = "model_access_unavailable"
"""The reason of the first transition of the hub's attempt after the owner connected model access (ADR-079)."""
RECOVERY_REASON = "platform_recovery"
"""The reason of the first transition of the hub's attempt after a failure the platform is responsible for
(`agent_hub.sessions.recovery`, HOT-51)."""
PLATFORM_TURN = "platform_prompt"
"""The reason of a `working` transition a prompt of the platform started (a conflict notice of the watch or a
continuation, `agent_runner.sessions.journal`): no prompt of a person was delivered with it, so it is not counted
(module docstring, "Delivery")."""
TYPED_TURN = "typed_prompt"
"""The reason of a `working` transition that text typed straight into the session's pane started (KONZEPT E-52, the
person's window of E-56, `agent_runner.sessions.journal`): no prompt of the queue was delivered with it."""
UNCOUNTED_TURNS = (PLATFORM_TURN, TYPED_TURN)
BRANCH_REASON = "platform_branch"
"""The reason of the first transition of the session the conflict watch starts for a failed or stopped main session
(`agent_hub.contexts.watch`, ADR-608): after a failure it starts only where HOT-51 would start an attempt, after a stop
only when no person stopped the session and the closing of the task did not end it; it takes over like HOT-51's
attempt."""
MOVE_REASON = "device_short"
"""The reason with which a device ends a session it released so that its task moves (ADR-631 section 3)."""
CONFLICT_FIX_REASON = "platform_conflict_fix"
"""The reason of the first transition of the session auto-fix starts for an order of a task whose newest main session
ended (`agent_hub.autofix.store.wake`, ADR-1088 section 6a): like a person's prompt, also after a person's stop or a
failure HOT-51 would not retry, at most once per pull request and head; it takes over like HOT-51's attempt."""
OPEN_PULL_REASON = "platform_open_pull"
"""The reason of the first transition of the session the hub starts for an open pull request no session works on
(`agent_hub.openpulls`, ADR-1517): like a person's prompt, also after a failure or the close of the task, not after a
person's stop of an open one; again after `REPEAT_AFTER` while nothing changes, up to the limit of ADR-1517 section 10;
it takes over like HOT-51's attempt."""
REPAIR_REASON = "platform_branch_repair"
"""The reason of the first transition of the session the hub starts for the repair of a red branch
(`agent_hub.redrepair`, ADR-4983): the first one of a task it created, or the next one of a task whose session ended; it
takes over like HOT-51's attempt."""
ROW_REPAIR_REASON = "platform_row_repair"
"""The reason of the first transition of the session the hub starts for a task that repairs an entry of a repository's
lists (`agent_hub.tasks.repair_starts`, ADR-5456). It is the task's first main session, so it takes over nothing and is
none of `RETRY_REASONS`."""
ROW_REPAIR_SQL = (
    "EXISTS (SELECT 1 FROM hub.session f JOIN hub.session_transition x ON x.session_id = f.id AND x.seq = 1"
    f" AND x.reason = '{ROW_REPAIR_REASON}' WHERE f.task_id = s.task_id AND f.depth = 0)"
)
"""SQL over `hub.session s`: the hub started the task of the session to repair an entry of a list (ADR-5456)."""
ROW_ORDER_SQL = (
    f"{ROW_REPAIR_SQL} AND NOT EXISTS (SELECT 1 FROM hub.event e WHERE e.task_id = s.task_id AND e.kind = 'prompt')"
)
"""SQL over `hub.session s`: as `ROW_REPAIR_SQL`, and the order of the hub, a notice, is still the only instruction of
the task."""
NO_TURN_SQL = "NOT EXISTS (SELECT 1 FROM hub.session_transition w WHERE w.session_id = s.id AND w.state = 'working')"
"""SQL over `hub.session s`: the session never had a turn."""
HELD_FOR_MOVE = "(release_requested_at IS NOT NULL AND release_closed_at IS NULL)"
"""SQL over a `hub.session` row that has not begun to end: its mark `release_requested` is open, so the hub holds its
prompts back (`agent_hub.capacity.marks`, ADR-631 section 3 step 1)."""
RELEASED_SQL = (
    "((s.release_requested_at IS NOT NULL AND s.release_closed_at IS NULL)"
    " OR s.release_outcome IN ('releasing', 'cutting') OR EXISTS (SELECT 1 FROM hub.session_transition x"
    f" WHERE x.session_id = s.id AND x.state IN ('{STOPPING}', '{STOPPED}') AND x.reason = '{MOVE_REASON}'))"
)
"""SQL over `hub.session s`: a move released the session - only the release itself: its mark is open, its device
answered `releasing` or `cutting` (also late, after the mark was cleared), or the device ended it for the move (a
`stopping` or `stopped` transition with `device_short`). Never the first transition of a next session a move created
(`requested` with `device_short`, `carry_over`) nor its `state_reason`: a later end of a moved session, a failed start
of it or a follow-up after its normal end is no release."""
MOVE_COOLDOWN = timedelta(minutes=30)
"""ADR-631 section 2: the job's cooldown between turns after a move (`agent_hub.capacity.marks.MOVE_COOLDOWN`), and
how long the end of a released session that created no next session stays a pending move for the next follow-up
(`pending_move`): a follow-up later than this after that end is placed by the scheduler as today and writes no
`task.moved`."""
MOVED = "task.moved"
"""The audit row of a next session a move placed on another device (ADR-631 section 9)."""
RETRY_REASONS = (
    RETRY_REASON,
    MODEL_RETRY_REASON,
    DEVICE_FAILED,
    RUNNER_NOT_UPDATED,
    MODEL_OUTDATED,
    RECOVERY_REASON,
    BRANCH_REASON,
    MOVE_REASON,
    CONFLICT_FIX_REASON,
    OPEN_PULL_REASON,
    REPAIR_REASON,
)
"""First-transition reasons of a main session that takes over the undelivered prompts of the one before it, also when
that one `failed`: the hub's attempts, the successor after a device failure (ADR-087 section 3), the successor of a
resting session moved off a device whose runner stayed below the minimum (`runner_not_updated`,
`agent_hub.failover.outdated`) and the successor of a
start the hub ended on a device without the task's chosen model (`model_outdated`, ADR-641 section 2 as amended,
`agent_hub.models.choice.replace_outdated`), the conflict watch's
start (ADR-608; `agent_hub.sessions.recovery.attempt_number` counts on across it), the next session of a task that
moved off a device short of room (ADR-631 section 3 step 4), auto-fix's start for an order (ADR-1088 section 6a), the
start for an open pull request no session works on (ADR-1517) and the one for the repair of a red branch (ADR-4983)."""


@dataclass(frozen=True)
class Prompt:
    """One prompt event of a task."""

    event_id: str
    scope_id: str
    scope_seq: int
    received_at: datetime
    author_id: str | None = None
    """The verified author of the prompt event (ADR-083 section 2: the person a new main session is created for)."""


@dataclass(frozen=True)
class Routed:
    """The prompts of one main session."""

    task_id: str
    session_id: str
    delivered: tuple[Prompt, ...]
    pending: tuple[Prompt, ...]
    steps: tuple[datetime | None, ...] = ()
    """When the hub received the step that delivered each prompt of `delivered` (`delivery_steps`)."""


def task_prompts(connection: Connection, task_ids: Sequence[UUID | str]) -> dict[str, list[Prompt]]:
    """The prompt events of the tasks in event order, without the withdrawn ones (module docstring)."""
    return _prompts_since(connection, {str(task): None for task in task_ids})


PROMPTS_SINCE_SQL = (
    "SELECT e.task_id::text, e.id::text, e.scope_id::text, e.scope_seq, e.received_at, e.author_id::text"
    " FROM unnest(%s::uuid[], %s::timestamptz[]) AS b(task_id, since) JOIN hub.event e ON e.task_id = b.task_id"
    " AND e.kind = 'prompt' AND e.received_at >= COALESCE(b.since, '-infinity'::timestamptz)"
    " JOIN hub.task t ON t.id = e.task_id AND t.wg_id = e.scope_id"
    " WHERE NOT EXISTS (SELECT 1 FROM hub.prompt_withdrawal w WHERE w.event_id = e.id AND w.withdrawn_at IS NOT NULL)"
    " ORDER BY e.task_id, e.scope_seq"
)
"""The prompts of each task received since its time (all of them for NULL), in event order, without the withdrawn ones.
Read from the index `event_task_prompt_route` alone (migration `20261215234413_prompt_route_start_index`): the rows of
hub.event hold the sealed prompt, and the prompts of a task lie spread over the table in the order the hub received
them, so reading them from the table took seconds when its pages were not cached (ADR-1191, KONZEPT E-87). The time is
a condition of the index as well, so only the pages from it on are read: as `b.since IS NULL OR ...` it was a filter of
the join, and every read went through all prompts of the task, one page after the other. The IDs come as text, as
`Prompt` holds them (no conversion per row in the hub)."""


def _prompts_since(connection: Connection, since: Mapping[str, datetime | None]) -> dict[str, list[Prompt]]:
    return kept.alone(connection, _prompting(since))


def _prompting(since: Mapping[str, datetime | None]) -> kept.Asking[dict[str, list[Prompt]]]:
    """`_prompts_since` in rounds (`agent_hub.db.kept.rounds`): one."""
    found: dict[str, list[Prompt]] = {task: [] for task in since}
    tasks = list(since)
    (rows,) = yield [kept.Read(PROMPTS_SINCE_SQL, ([UUID(task) for task in tasks], [since[t] for t in tasks]))]
    for row in rows:
        found[row[0]].append(Prompt(row[1], row[2], row[3], row[4], row[5]))
    return found


@dataclass(frozen=True)
class Main:
    """What the routing needs of one main session."""

    session_id: str
    created_at: datetime
    done: int
    """Steps counted by number (transitions into `working` plus refusals): all of them without `done_at`, else those
    the hub received before `since`."""
    state: str
    retry: bool = False
    """The hub's next attempt after a refusal for lack of capacity (`agent_hub.sessions.retry`) or after the owner
    connected model access (`agent_hub.sessions.model_retry`, ADR-079)."""
    redeliver: str | None = None
    """The prompt the hub hands to its successor again (`session.redeliver_event_id`): the turn a device failure
    interrupted (ADR-087 section 3) or the turn the device cut to free room for a move (`record_cut`, ADR-631 section
    3); before the undelivered ones."""
    done_at: tuple[datetime, ...] | None = None
    """When the hub received each step from `since` on, oldest first (`delivered_count`); None: every step is counted
    by number (`done`)."""
    since: datetime | None = None
    """Since when steps deliver only a prompt received before them (`hub.prompt_steps_by_time`)."""


def delivered_count(
    prompts: Sequence[Prompt], steps: Sequence[datetime], *, counted: int = 0, since: datetime | None = None
) -> int:
    """How many of the session's prompts (in event order) its steps delivered (module docstring, "Delivery").

    `counted` steps the hub received before `since` take a prompt each, as the counting rule did, but only of the
    prompts received before `since`: what that rule counted stays delivered, and a turn it counted without a prompt
    takes no later prompt. Then each step of `steps` (from `since` on, in the order the hub received them) takes the
    next prompt only when the hub had received that prompt before the step (`STEP_SKEW` for the clocks of the hub's
    processes); a step before it delivers nothing, so the prompt stays pending."""
    return len(delivery_steps(prompts, steps, counted=counted, since=since))


def delivery_steps(
    prompts: Sequence[Prompt], steps: Sequence[datetime], *, counted: int = 0, since: datetime | None = None
) -> list[datetime | None]:
    """The step that delivered each delivered prompt, in event order (`delivered_count`); None for one delivered by
    number alone, whose step is not known."""
    before = len(prompts) if since is None else sum(1 for prompt in prompts if prompt.received_at < since)
    found: list[datetime | None] = [None] * min(counted, before)
    for at in steps:
        if len(found) < len(prompts) and prompts[len(found)].received_at <= at + STEP_SKEW:
            found.append(at)
    return found


_STEPS_BY_TIME = "SELECT since FROM hub.prompt_steps_by_time"


def steps_since(connection: Connection) -> datetime | None:
    """Since when steps are matched by time (`hub.prompt_steps_by_time`, the time its migration ran); None without the
    row: every step is counted by number."""
    return _steps_since(connection.execute(_STEPS_BY_TIME).fetchall())


def _steps_since(rows: Sequence[tuple[Any, ...]]) -> datetime | None:
    """`steps_since` from the rows of its statement."""
    return cast(datetime, rows[0][0]) if rows else None


_STEPS = (
    "ARRAY(SELECT x.at FROM (SELECT t.received_at AS at"
    " FROM hub.session_transition t WHERE t.session_id = s.id AND t.state = 'working'"
    " AND NOT COALESCE(t.reason = ANY(%s), false) UNION ALL SELECT a.at FROM hub.audit a"
    " WHERE a.session_id = s.id AND a.action = 'session.prompt_refused') x ORDER BY x.at)"
)
"""The steps of a main session `s` (`Main.done`, `Main.done_at`): its `working` transitions and refusals, by time."""
_MAIN_COLUMNS = (
    f"SELECT s.task_id, s.id, s.created_at, {_STEPS}, s.state,"
    " COALESCE((SELECT t.reason FROM hub.session_transition t WHERE t.session_id = s.id AND t.seq = 1) = ANY(%s),"
    " false), s.redeliver_event_id"
)
MAIN_SESSIONS_SQL = (
    _MAIN_COLUMNS
    + " FROM hub.session s WHERE s.task_id = ANY(%s) AND s.depth = 0 ORDER BY s.task_id, s.created_at, s.id"
)
"""The statement of `main_sessions`. Every read of it is an index probe (migration `20261214164819_routing_indexes`):
a session's refusals through `audit_session_action`, never through the session's other audit rows (`hub.audit` holds
millions of rows, and reading every audit row of every main session of a device's tasks took seconds per request,
2026-12-14, the hub's pool exhausted), its `working` transitions through `session_transition_working` and the reason
of its first transition through `session_transition_first`, both read from the index alone."""
_RETRY = (
    "COALESCE((SELECT t.reason FROM hub.session_transition t WHERE t.session_id = s.id AND t.seq = 1) = ANY(%s), false)"
)
"""The session is the hub's next attempt after a refusal (`Main.retry`): the reason of its first transition."""
MAIN_SESSIONS_FROM_SQL = (
    f"SELECT s.task_id::text, s.id::text, s.created_at, CASE WHEN b.steps THEN {_STEPS} ELSE '{{}}'::timestamptz[] END,"
    f" s.state, CASE WHEN b.steps THEN {_RETRY} ELSE false END, s.redeliver_event_id::text"
    " FROM unnest(%s::uuid[], %s::timestamptz[], %s::uuid[], %s::boolean[])"
    " AS b(task_id, created_at, id, steps)"
    " JOIN hub.session s ON s.task_id = b.task_id AND s.depth = 0"
    " AND (b.id IS NULL OR (s.created_at, s.id) >= (b.created_at, b.id)) ORDER BY s.task_id, s.created_at, s.id"
)
"""`MAIN_SESSIONS_SQL` for the main sessions of each task from its start (`routing_from`) on: from the given session
(`created_at`, `id`) on, every one for a NULL start, its IDs as text (as `PROMPTS_SINCE_SQL`, no conversion per row in
the hub); the same reads per session, the steps and the first transition (`Main.retry`) only of a task whose `steps` is
true (`CASE` evaluates the subquery of its branch only when it is taken): `_tails` asks for neither of a task without a
prompt since its start, which `route` routes no prompt to whatever they are (ADR-1191: they took 6 ms warm and 28 ms
cold of `GET /v1/device/state` for the main sessions of 664 tasks)."""
STOPPED_BY_PERSON_SQL = (
    "SELECT EXISTS (SELECT 1 FROM hub.audit WHERE session_id = %s AND action = 'session.control'"
    " AND detail->>'action' = 'stop')"
)
"""A person asked to stop the session (`session.control` `stop`): the session's control rows through
`audit_session_action`, not its other audit rows (`carry_over`, `agent_hub.sessions.retry`)."""
MOVED_ROW_SQL = (
    f"SELECT EXISTS (SELECT 1 FROM hub.audit WHERE session_id = %s AND action = '{MOVED}' AND task_id = %s"
    " AND detail->>'to_device' = %s)"
)
"""The `task.moved` row of the released session to that target exists (`moved_row`): through `audit_session_action`."""


def main_sessions(connection: Connection, task_ids: Sequence[UUID | str]) -> dict[str, list[Main]]:
    """The main sessions of the tasks, oldest first, with their steps: counted before `steps_since`, by time after."""
    rows = connection.execute(
        MAIN_SESSIONS_SQL, (list(UNCOUNTED_TURNS), list(RETRY_REASONS), [UUID(str(task)) for task in task_ids])
    ).fetchall()
    return _mains(steps_since(connection), [str(task) for task in task_ids], rows)


def _mains(since: datetime | None, task_ids: Sequence[str], rows: Sequence[tuple[Any, ...]]) -> dict[str, list[Main]]:
    """The `Main` of each row of `_MAIN_COLUMNS`, by task (`main_sessions`); `since`: `steps_since`."""
    found: dict[str, list[Main]] = {task: [] for task in task_ids}
    for row in rows:
        again = None if row[6] is None else str(row[6])
        steps: list[datetime] = list(row[3])
        if since is None:
            found[str(row[0])].append(Main(str(row[1]), row[2], len(steps), row[4], bool(row[5]), again))
            continue
        later = tuple(at for at in steps if at >= since)
        main = Main(str(row[1]), row[2], len(steps) - len(later), row[4], bool(row[5]), again, later, since)
        found[str(row[0])].append(main)
    return found


def route(prompts: Sequence[Prompt], sessions: Sequence[Main], task_id: str) -> list[Routed]:
    """Split the prompts of one task among its main sessions (module docstring)."""
    if not prompts:
        # no prompt: every session delivers nothing, keeps nothing pending and hands nothing on (`carried` of an empty
        # routing is empty), whatever its steps - the loop below gives the same, at a cost per session (ADR-1191)
        return [Routed(task_id, main.session_id, (), ()) for main in sessions]
    routed: list[Routed] = []
    handed: tuple[Prompt, ...] = ()
    for index, main in enumerate(sessions):
        follower = sessions[index + 1] if index + 1 < len(sessions) else None
        until = None if follower is None else follower.created_at
        own = [p for p in prompts if p.received_at >= main.created_at and (until is None or p.received_at < until)]
        mine = [*handed, *own]
        steps = delivery_steps(mine, main.done_at or (), counted=main.done, since=main.since)
        done = len(steps)
        item = Routed(task_id, main.session_id, tuple(mine[:done]), tuple(mine[done:]), tuple(steps))
        routed.append(item)
        handed = hands_on(main, item, follower)
    return routed


def hands_on(main: Main, item: Routed, follower: Main | None) -> tuple[Prompt, ...]:
    """What `route` hands from the main session `main`, routed as `item`, to the next one, `follower` (module
    docstring, "Carry-over"): its `carried` list when it ended `stopping`/`stopped` or the next one is an attempt that
    takes over (`Main.retry`), else nothing."""
    return carried(item, main.redeliver) if main.state in CARRIED or (follower is not None and follower.retry) else ()


def carried(ended: Routed, redeliver: str | None) -> tuple[Prompt, ...]:
    """The list an ended main session hands to its next one (`route`, `carry_over`): the delivered prompt named by its
    `redeliver_event_id` first (a turn interrupted by a device failure, or cut on a device short of room), then its
    undelivered prompts in event order."""
    return (*(prompt for prompt in ended.delivered if prompt.event_id == redeliver), *ended.pending)


def routing(connection: Connection, task_ids: Sequence[UUID | str]) -> dict[str, Routed]:
    """The routed prompts of every main session of the tasks, by session ID."""
    prompts = task_prompts(connection, task_ids)
    sessions = main_sessions(connection, task_ids)
    found: dict[str, Routed] = {}
    for task in prompts:
        for item in route(prompts[task], sessions[task], task):
            found[item.session_id] = item
    return found


def undelivered_sent(connection: Connection, task_ids: Sequence[UUID]) -> Callable[[], set[UUID]]:
    """The tasks with a prompt that is not delivered yet, routed as `routing` routes them: an ended session hands its
    undelivered prompts on, so only the newest main session of a task holds what is still open. The three statements,
    the same number for one task and for many, are sent now and read by the returned function: in the pipeline of a
    report they add no wait of their own (`agent_hub.tasks.completion`, ADR-1191)."""
    ids = list(task_ids)
    prompts_sent = connection.execute(PROMPTS_SINCE_SQL, (ids, [None] * len(ids)))
    sessions_sent = connection.execute(MAIN_SESSIONS_SQL, (list(UNCOUNTED_TURNS), list(RETRY_REASONS), ids))
    since_sent = connection.execute(_STEPS_BY_TIME)

    def read() -> set[UUID]:
        given: dict[str, list[Prompt]] = {str(task): [] for task in ids}
        for row in prompts_sent.fetchall():
            given[row[0]].append(Prompt(row[1], row[2], row[3], row[4], row[5]))
        rows, since = sessions_sent.fetchall(), since_sent.fetchone()
        sessions = _mains(None if since is None else cast(datetime, since[0]), list(given), rows)
        routed = {task: route(given[str(task)], sessions[str(task)], str(task)) for task in ids}
        return {task for task, items in routed.items() if items and items[-1].pending}

    return read


ENDED = frozenset({STOPPED, FAILED})
"""End states after which a main session takes no transition (`record_starts`, module docstring "Starts" check 3)."""
STILL_A_START = (
    " AND NOT EXISTS (SELECT 1 FROM hub.event e WHERE e.task_id = r.task_id AND e.kind = 'prompt'"
    " AND e.scope_id = (SELECT t.wg_id FROM hub.task t WHERE t.id = r.task_id)"
    " AND e.scope_seq > r.seq_mark AND e.received_at < r.created_at)"
    " AND (SELECT count(*) FROM hub.session b WHERE b.task_id = r.task_id AND b.depth = 0"
    " AND (b.created_at, b.id) < (r.created_at, r.session_id)) = r.sessions_before"
)
"""SQL over a row `r` of `hub.prompt_route_start`: it is still a start (module docstring, "Starts", checks 1 and 2): no
prompt event of the task in its workgroup's scope (the scope of the mark, `MARKS_SQL`) numbered after its mark was
received before it (through `event_task_prompt_seq`: only those prompts, from the index alone), and as many main
sessions lie before it as when it was recorded (through `session_task`)."""
STARTS_OF_SESSIONS_SQL = (
    "SELECT w.task_id, r.created_at, r.session_id, w.asked FROM (SELECT DISTINCT ON (s.task_id) s.task_id,"
    " s.created_at, s.id, array_agg(s.id::text) OVER (PARTITION BY s.task_id) AS asked"
    " FROM hub.session s WHERE s.id = ANY(%s::uuid[]) AND s.depth = 0 ORDER BY s.task_id, s.created_at, s.id) w"
    " LEFT JOIN LATERAL (SELECT r.created_at, r.session_id FROM hub.prompt_route_start r WHERE r.task_id = w.task_id"
    f" AND (r.created_at, r.session_id) <= (w.created_at, w.id){STILL_A_START}"
    " ORDER BY r.created_at DESC, r.session_id DESC LIMIT 1) r ON true"
)
"""For the main sessions asked for: per task the newest start of the routing (`hub.prompt_route_start`) that is not
later than the oldest of them and is still a start (`STILL_A_START`), NULL without one, and the IDs of the task's main
sessions asked for, as text (`routing_of`)."""
STARTS_OF_TASKS_SQL = (
    "SELECT w.task_id, r.created_at, r.session_id FROM unnest(%s::uuid[]) AS w(task_id)"
    " LEFT JOIN LATERAL (SELECT r.created_at, r.session_id FROM hub.prompt_route_start r WHERE r.task_id = w.task_id"
    f"{STILL_A_START} ORDER BY r.created_at DESC, r.session_id DESC LIMIT 1) r ON true"
)
"""Per task its newest start of the routing that is still a start, NULL without one (`record_starts`)."""
MARKS_SQL = (
    "SELECT w.task_id::text, COALESCE((SELECT max(e.scope_seq) FROM hub.event e WHERE e.task_id = w.task_id"
    " AND e.kind = 'prompt' AND e.scope_id = (SELECT t.wg_id FROM hub.task t WHERE t.id = w.task_id)), 0),"
    " ARRAY(SELECT s.id::text FROM hub.session s WHERE s.task_id = w.task_id"
    " AND s.depth = 0 ORDER BY s.created_at, s.id) FROM unnest(%s::uuid[]) AS w(task_id)"
)
"""Per task what `record_starts` keeps with a start, read before the routing: the highest `scope_seq` of its prompt
events in its own workgroup's scope - the only prompts the routing reads (`PROMPTS_SINCE_SQL`), and the one numbering
the mark belongs to (`scope_seq` is counted per scope; a prompt event of another scope naming the task, stored before
#668, would lift the mark into another numbering) - and its main sessions in their order (module docstring, "Starts",
checks 1 and 2)."""
TRY_PROMPT_LOCK_SQL = "SELECT pg_try_advisory_xact_lock(%s, hashtext(%s))"
"""The task's prompt lock (`agent_hub.tasks.service.PROMPT_LOCK`), tried and never waited for: `record_starts` runs
under the task lock, which a follow-up takes after the prompt lock."""
START_SQL = (
    "INSERT INTO hub.prompt_route_start (session_id, task_id, created_at, seq_mark, sessions_before, recorded_at)"
    " SELECT * FROM unnest(%s::uuid[], %s::uuid[], %s::timestamptz[], %s::bigint[], %s::int[], %s::timestamptz[])"
    " ON CONFLICT DO NOTHING RETURNING session_id"
)
FOLLOWED_SQL = (
    "SELECT EXISTS (SELECT 1 FROM hub.session s JOIN hub.session n ON n.task_id = s.task_id AND n.depth = 0"
    " AND (n.created_at, n.id) > (s.created_at, s.id) WHERE s.id = %s AND s.depth = 0)"
)
"""The session is a main session and a later main session of its task exists (`record_starts_after_end`)."""

Start = tuple[datetime, str]
"""A start of the routing: the `created_at` and the ID of its main session."""
UNTAKEN_SCAN = 10
"""How many of a task's newest prompts `untaken_sql` looks at."""


def untaken_sql(before: str | None = None) -> str:
    """SQL, a boolean over a row `t` of `hub.task`: a prompt of the task waits that no step took yet and that was not
    withdrawn - with `before`, an SQL expression, one the hub received at or before that time (ADR-4783).

    The rule of `delivery_steps` without its loop: every step takes the next prompt received before it (`STEP_SKEW`), so
    the prompts still waiting are the most by which the prompts from any one on outnumber the steps since it, and they
    are the newest ones. Read are the `UNTAKEN_SCAN` newest prompts since the newest start of the routing (module
    docstring, "Starts"), so what a failed session kept is not counted again. Not seen is a prompt handed out a second
    time after a device failure (`Main.redeliver`): its successor starts by itself."""
    uncounted = ", ".join(f"'{reason}'" for reason in UNCOUNTED_TURNS)
    since = f"p.at - interval '{STEP_SKEW.total_seconds():.0f} seconds'"
    steps = (
        "(SELECT count(*) FROM hub.session s CROSS JOIN LATERAL (SELECT 1 FROM hub.session_transition x"
        f" WHERE x.session_id = s.id AND x.state = 'working' AND x.received_at >= {since}"
        f" AND NOT COALESCE(x.reason IN ({uncounted}), false) UNION ALL SELECT 1 FROM hub.audit f"
        f" WHERE f.session_id = s.id AND f.action = 'session.prompt_refused' AND f.at >= {since}) y"
        " WHERE s.task_id = t.id AND s.depth = 0)"
    )
    prompts = (
        "SELECT e.received_at AS at FROM hub.event e WHERE e.task_id = t.id AND e.kind = 'prompt'"
        " AND e.scope_id = t.wg_id AND e.received_at >= COALESCE((SELECT r.created_at FROM hub.prompt_route_start r"
        f" WHERE r.task_id = t.id{STILL_A_START} ORDER BY r.created_at DESC, r.session_id DESC LIMIT 1),"
        " '-infinity'::timestamptz) AND NOT EXISTS (SELECT 1 FROM hub.prompt_withdrawal w WHERE w.event_id = e.id"
        f" AND w.withdrawn_at IS NOT NULL) ORDER BY e.received_at DESC LIMIT {UNTAKEN_SCAN}"
    )
    old = "" if before is None else f" AND q.at <= {before}"
    return (
        f"(SELECT true FROM (SELECT p.at, p.n, max(p.n - {steps}) OVER () AS waiting"
        f" FROM (SELECT at, row_number() OVER (ORDER BY at DESC) AS n FROM ({prompts}) v) p) q"
        f" WHERE q.n <= q.waiting{old} LIMIT 1) IS NOT NULL"
    )


def _since(starts: Mapping[str, Start | None]) -> dict[str, datetime | None]:
    """Per task the time from which its prompts are read: that of its start, None (all of them) without one."""
    return {task: None if start is None else start[0] for task, start in starts.items()}


def _tails(
    connection: Connection,
    starts: Mapping[str, Start | None],
    *,
    steps_of_unprompted: bool = True,
    given: Mapping[str, list[Prompt]] | None = None,
) -> dict[str, tuple[list[Main], list[Routed]]]:
    """Per task its main sessions from its start on (every one without a start) and their routed prompts: `route`
    over these sessions and the prompts the hub received since the start (module docstring, "Starts"); `given` are
    those prompts when the caller read them already (`_prompts_since` of `_since(starts)`).

    Without `steps_of_unprompted` the sessions of a task without a prompt since its start carry no steps (`Main.done` 0,
    `done_at` empty) and `retry` false: `route` gives each of them nothing delivered, nothing pending and hands nothing
    on, whatever these are, so only their routing is exact, not their `Main` (`record_starts` reads them all)."""
    return kept.alone(connection, _tailing(starts, steps_of_unprompted=steps_of_unprompted, given=given))


def _tailing(
    starts: Mapping[str, Start | None], *, steps_of_unprompted: bool, given: Mapping[str, list[Prompt]] | None
) -> kept.Asking[dict[str, tuple[list[Main], list[Routed]]]]:
    """`_tails` in rounds (`agent_hub.db.kept.rounds`): the prompts unless `given`, then the main sessions."""
    tasks = list(starts)
    if given is None:
        given = yield from _prompting(_since(starts))
    rows, since = yield [
        kept.Read(
            MAIN_SESSIONS_FROM_SQL,
            (
                list(UNCOUNTED_TURNS),
                list(RETRY_REASONS),
                uuid_array(tasks),
                [None if starts[task] is None else cast(Start, starts[task])[0] for task in tasks],
                [None if starts[task] is None else UUID(cast(Start, starts[task])[1]) for task in tasks],
                [steps_of_unprompted or bool(given[task]) for task in tasks],
            ),
        ),
        kept.Read(_STEPS_BY_TIME, ()),
    ]
    sessions = _mains(_steps_since(since), tasks, rows)
    return {task: (sessions[task], route(given[task], sessions[task], task)) for task in tasks}


def _starts(rows: Sequence[tuple[Any, ...]]) -> dict[str, Start | None]:
    return {str(row[0]): None if row[2] is None else (row[1], str(row[2])) for row in rows}


def routing_of(connection: Connection, session_ids: Sequence[UUID | str]) -> dict[str, Routed]:
    """The routed prompts of the main sessions `session_ids` by session ID, exactly as `routing` routes them (module
    docstring, "Starts"): only the main sessions and prompts from the newest start of the routing before them on are
    read, not the whole history of the task. Of a task with a prompt since that start, also every main session between
    the start and them; a task without one routes nothing to any of its main sessions (`route`), so its main sessions
    are not read at all and only those asked for are answered, each with nothing delivered and nothing pending.
    `GET /v1/device/state` asks for the main sessions of hundreds of tasks, and reading every main session of each took
    one page of `hub.session` per session when the pages were not cached (V1, ADR-1191)."""
    return kept.alone(connection, routing_in_rounds(session_ids))


def routing_in_rounds(session_ids: Sequence[UUID | str]) -> kept.Asking[dict[str, Routed]]:
    """`routing_of` in rounds (`agent_hub.db.kept.rounds`): the starts, their prompts, then the main sessions of the
    tasks with a prompt."""
    if not session_ids:
        return {}
    (rows,) = yield [kept.Read(STARTS_OF_SESSIONS_SQL, (uuid_array(session_ids),))]
    starts = _starts(rows)
    given = yield from _prompting(_since(starts))
    found = {
        session: Routed(str(row[0]), session, (), ()) for row in rows if not given[str(row[0])] for session in row[3]
    }
    prompted = {task: start for task, start in starts.items() if given[task]}
    if prompted:
        tails = yield from _tailing(prompted, steps_of_unprompted=False, given=given)
        found.update({item.session_id: item for _mains, routed in tails.values() for item in routed})
    return found


def _free(connection: Connection, task_ids: Sequence[UUID]) -> list[UUID]:
    """The tasks whose prompt lock this transaction holds now or got (`TRY_PROMPT_LOCK_SQL`): no follow-up of theirs
    is between its receive time and its commit, except in this transaction."""
    from agent_hub.tasks.service import PROMPT_LOCK  # noqa: PLC0415 - the tasks area imports this module

    return [
        task
        for task in task_ids
        if cast(tuple[bool], connection.execute(TRY_PROMPT_LOCK_SQL, (PROMPT_LOCK, str(task))).fetchone())[0]
    ]


def record_starts(connection: Connection, task_ids: Sequence[UUID | str], now: datetime) -> int:
    """Store every new start of the routing of the tasks (module docstring, "Starts"); the number of rows really
    inserted (a row with the same start and fingerprint that exists already, `ON CONFLICT DO NOTHING`, counts not).

    A task whose prompt lock a follow-up holds is skipped (its prompt would make the start unusable at once; the job or
    the next end stores it later). For the others, first their fingerprint (`MARKS_SQL`), then the routing from their
    newest start that is still one: a main session is stored as a start when every main session from that start up to
    its predecessor has ended (`stopped`/`failed`, check 3), its predecessor hands it nothing (`hands_on`), and it was
    among the main sessions of the fingerprint, with that fingerprint (`seq_mark`, `sessions_before`: its position
    there). A start recorded again with the same fingerprint changes nothing and is not counted."""
    tasks = _free(connection, [UUID(str(task)) for task in task_ids])
    if not tasks:
        return 0
    marks = {
        str(row[0]): (int(row[1]), {session: position for position, session in enumerate(row[2])})
        for row in connection.execute(MARKS_SQL, (tasks,)).fetchall()
    }
    tails = _tails(connection, _starts(connection.execute(STARTS_OF_TASKS_SQL, (tasks,)).fetchall()))
    new: list[tuple[UUID, UUID, datetime, int, int]] = []
    for task, (mains, routed) in tails.items():
        mark, positions = marks[task]
        for index, (main, item) in enumerate(zip(mains[:-1], routed, strict=False)):
            if main.state not in ENDED:
                break  # check 3: every session before a start has ended, so none after this one is a start
            follower = mains[index + 1]
            if follower.session_id in positions and not hands_on(main, item, follower):
                before = positions[follower.session_id]
                new.append((UUID(follower.session_id), UUID(task), follower.created_at, mark, before))
    if not new:
        return 0
    columns = list(zip(*new, strict=True))
    inserted = connection.execute(START_SQL, (*[list(column) for column in columns], [now] * len(new))).fetchall()
    return len(inserted)


def record_starts_after_end(connection: Connection, task_id: UUID | str, session_id: UUID | str, now: datetime) -> None:
    """A main session ended while a later main session of its task exists already (a follow-up created it while the
    session was `stopping`): its end may make that one a start (`record_starts`). The end of the newest main session
    needs nothing here: the next main session's creation records it (`agent_hub.sessions.lifecycle`)."""
    if cast(tuple[bool], connection.execute(FOLLOWED_SQL, (session_id,)).fetchone())[0]:
        record_starts(connection, [task_id], now)


def holders(found: Mapping[str, Routed]) -> dict[str, tuple[Prompt, Routed]]:
    """Each pending prompt of `found` (a `routing` result) with the main session that holds it, by event ID: the last
    one in route order that lists it as pending (module docstring, "Withdrawal")."""
    held: dict[str, tuple[Prompt, Routed]] = {}
    for item in found.values():
        for prompt in item.pending:
            held[prompt.event_id] = (prompt, item)
    return held


def was_delivered(found: Mapping[str, Routed], event_id: str) -> bool:
    """The prompt was delivered by some main session of `found` (a `routing` result): one that is pending again after
    a device failure (ADR-087 section 3) can no longer be withdrawn."""
    return any(prompt.event_id == event_id for item in found.values() for prompt in item.delivered)


def via_agent(connection: Connection, event_ids: Sequence[str]) -> set[str]:
    """The prompts among `event_ids` the hub received from their author's agent: the audit row `event.append` of the
    event names the agent (`agent_id`, ADR-056; ADR-083 section 1). A queue asks for up to 10,000 of them at once, so
    the IDs go as one array literal and come back as text, without a conversion per ID in the hub (ADR-1191)."""
    return {row[0] for row in kept.rows(connection, via_agent_read(event_ids))}


def via_agent_read(event_ids: Sequence[str]) -> kept.Read:
    """The read of `via_agent`."""
    return kept.Read(
        "SELECT DISTINCT event_id::text FROM hub.audit WHERE event_id = ANY(%s::uuid[]) AND action = 'event.append'"
        " AND agent_id IS NOT NULL",
        (uuid_array(event_ids),),
    )


def withdrawing(connection: Connection, event_ids: Sequence[str]) -> set[str]:
    """The prompts among `event_ids` whose withdrawal is requested and not yet confirmed (`hub.prompt_withdrawal`)."""
    return {str(row[0]) for row in kept.rows(connection, withdrawing_read(event_ids))}


def withdrawing_read(event_ids: Sequence[str]) -> kept.Read:
    """The read of `withdrawing`."""
    return kept.Read(
        "SELECT event_id FROM hub.prompt_withdrawal WHERE event_id = ANY(%s::uuid[]) AND withdrawn_at IS NULL",
        (list(event_ids),),
    )


def withdrawing_of_task(connection: Connection, task_id: UUID | str) -> set[str]:
    """`withdrawing` of every prompt of the task: a withdrawal keeps the task of its prompt, so one range of
    `prompt_withdrawal_task` answers it, however many prompts wait."""
    found = connection.execute(
        "SELECT event_id::text FROM hub.prompt_withdrawal WHERE task_id = %s AND withdrawn_at IS NULL", (task_id,)
    ).fetchall()
    return {row[0] for row in found}


def first_author(connection: Connection, pending: Sequence[Prompt]) -> UUID:
    """The person of the first of the routed prompts (`task_prompts`) a new main session takes over: its
    `triggered_by` (ADR-083 section 2) - the author, or the user of an agent author (ADR-082: an agent's prompt is its
    user's; `triggered_by` always names a person)."""
    return acting_user(connection, UUID(str(pending[0].author_id)))


def order_unanswered(connection: Connection, session_id: UUID, *, broken_off: bool = False) -> bool:
    """The session was to work on the hub's order to repair an entry of a list, which is no prompt (`ROW_ORDER_SQL`),
    and never had a turn, or with `broken_off` its turn did not end: the hub's next attempt gets the order again
    (`agent_hub.notices.row_repair`), so it is due without a prompt to take over."""
    found = connection.execute(
        f"SELECT 1 FROM hub.session s WHERE s.id = %s AND (%s OR {NO_TURN_SQL}) AND {ROW_ORDER_SQL}",
        (session_id, broken_off),
    ).fetchone()
    return found is not None


NOT_HELD = f" AND NOT {HELD_FOR_MOVE}"
"""The condition that leaves out a session held back for a move among sessions that are not `stopping` (an open mark,
ADR-631); a session `stopping` for a move is left out by the callers' state condition already."""


def device_pending(connection: Connection, device_id: UUID | str) -> list[str]:
    """The event IDs of the prompts pending at a device: those of its main sessions that are neither `stopping` nor
    ended nor held back for a move (`HELD_FOR_MOVE`), in session and event order (as `pending_prompts` of
    `GET /v1/device/state` lists them)."""
    sessions = connection.execute(
        "SELECT id, task_id FROM hub.session WHERE device_id = %s AND depth = 0"
        f" AND state NOT IN ('stopping', 'stopped', 'failed'){NOT_HELD} ORDER BY created_at, id",
        (device_id,),
    ).fetchall()
    found = routing_of(connection, [row[0] for row in sessions])
    return [prompt.event_id for row in sessions for prompt in found[str(row[0])].pending]


def device_holder(connection: Connection, device_id: UUID | str, task_id: UUID | str, event_id: str) -> str | None:
    """The main session of the device that holds the prompt undelivered now (it is pending there and the session is
    neither `stopping` nor ended nor held back for a move: exactly when `GET /v1/device/state` lists it in that
    device's `pending_prompts`), None otherwise."""
    sessions = connection.execute(
        "SELECT id FROM hub.session WHERE device_id = %s AND task_id = %s AND depth = 0"
        f" AND state NOT IN ('stopping', 'stopped', 'failed'){NOT_HELD} ORDER BY created_at, id",
        (device_id, task_id),
    ).fetchall()
    found = routing_of(connection, [row[0] for row in sessions])
    for row in sessions:
        if any(prompt.event_id == event_id for prompt in found[str(row[0])].pending):
            return str(row[0])
    return None


def session_of(connection: Connection, task_id: UUID | str, received_at: datetime) -> str | None:
    """The main session a prompt received at `received_at` belongs to."""
    row = connection.execute(
        "SELECT id FROM hub.session WHERE task_id = %s AND depth = 0 AND created_at <= %s"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (task_id, received_at),
    ).fetchone()
    return None if row is None else str(row[0])


@dataclass(frozen=True)
class Released:
    """What a move left on an ended main session (ADR-631, `agent_hub.capacity.marks`): the device it ran on, the
    stored target while its mark was still open at the end, and the prompt of a cut turn the device answered
    `cutting` for."""

    device_id: str
    target: str | None
    cut_prompt: str | None


RELEASE_HISTORY_SQL = (
    "INSERT INTO hub.session_release (session_id, seq, kind, at, requested_at, target, cut, event_id, need_mib,"
    " outcome, closed_at) SELECT s.id, COALESCE((SELECT max(r.seq) FROM hub.session_release r"
    " WHERE r.session_id = s.id), 0) + 1, %s, %s, s.release_requested_at, s.release_target, s.release_cut,"
    " s.release_event_id, s.release_need_mib, s.release_outcome, s.release_closed_at FROM hub.session s"
    " WHERE s.id = %s AND s.release_requested_at IS NOT NULL"
)


def release_history(connection: Connection, session_id: UUID | str, kind: str, now: datetime) -> None:
    """Keep the session's release mark as it is after a change for good (KONZEPT E-66): one row of
    `hub.session_release` [AO] with the next `seq` of the session and the hub time `now`. `kind` names the change:
    `requested` (`agent_hub.capacity.marks.request`), `answered` (the device's `session_release`, `marks.settle`),
    `cut` (the device's cut, `record_cut`) or `closed` (the mark cleared: `marks.close`, `released`). The `release_*`
    columns of the session row hold only the newest request, which the next one replaces; the caller holds the session
    row."""
    connection.execute(RELEASE_HISTORY_SQL, (kind, now, session_id))


def record_cut(
    connection: Connection, session_id: UUID | str, prompt_event_id: str, now: datetime, *, kind: str = "cut"
) -> None:
    """The device cut the session's waiting turn (ADR-631 section 6 step 3): its answer `cutting`, its
    `stopping`/`device_short` transition and its `stopped`/`device_short` end name the turn's prompt. The hub takes
    `cut` and the prompt from there, not from its own mark (`release_outcome` `cutting`, `release_cut`,
    `release_event_id`), also after its timeout cleared the mark; `released` and `carry_over` read them at the end. A
    session the hub never asked to release keeps no mark. A change is kept in the history (`release_history`, `kind`
    `answered` for the answer `cutting`, else `cut`); a repetition that changes nothing writes no row."""
    changed = connection.execute(
        "UPDATE hub.session SET release_outcome = 'cutting', release_cut = true, release_event_id = %s"
        " WHERE id = %s AND release_requested_at IS NOT NULL AND (release_outcome IS DISTINCT FROM 'cutting'"
        " OR release_event_id IS DISTINCT FROM %s) RETURNING id",
        (prompt_event_id, session_id, prompt_event_id),
    ).fetchone()
    if changed is not None:
        release_history(connection, session_id, kind, now)


def released(connection: Connection, session_id: UUID | str, now: datetime) -> Released | None:
    """The move of an ended session, None when no move released it (`RELEASED_SQL`: an open release mark, the device's
    answer `releasing`/`cutting` - also late, after the mark was cleared -, or its `stopping`/`stopped` with
    `device_short`; never the `device_short` of a next session's first transition). An open mark is cleared now
    (ADR-631 section 3 step 4)."""
    row = cast(
        tuple[Any, ...],
        connection.execute(
            f"SELECT s.device_id, {HELD_FOR_MOVE}, s.release_target, s.release_outcome, s.release_event_id,"
            f" {RELEASED_SQL} FROM hub.session s WHERE s.id = %s",
            (session_id,),
        ).fetchone(),
    )
    device_id, marked, target, outcome, prompt, moved = row
    if not moved:
        return None
    if marked:
        connection.execute("UPDATE hub.session SET release_closed_at = %s WHERE id = %s", (now, session_id))
        release_history(connection, session_id, "closed", now)
    return Released(
        str(device_id),
        str(target) if marked and target is not None else None,
        str(prompt) if outcome == "cutting" and prompt is not None else None,
    )


def pending_move(connection: Connection, session_id: UUID | str, now: datetime) -> Released | None:
    """An ended main session a move released whose end created no next session (no prompt was waiting, ADR-631
    section 4, `RELEASED_SQL`) and that ended within `MOVE_COOLDOWN` before `now`: the device it left and its stored
    target (`release_target`, kept after the mark was cleared); None for every other session - also for a next session
    a move created that ended normally, whatever its first transition's reason -, and for one that ended earlier (its
    follow-up is placed by the scheduler as today and writes no `task.moved`). The next follow-up places its new main
    session like the end would have (`moved_to`), by the scheduler alone when the hub chose the program again for it."""
    row = connection.execute(
        "SELECT s.device_id, s.release_target FROM hub.session s WHERE s.id = %s AND s.state IN ('stopped', 'failed')"
        f" AND s.ended_at > %s AND {RELEASED_SQL}"
        " AND NOT EXISTS (SELECT 1 FROM hub.session n WHERE n.moved_from = s.id)",
        (session_id, now - MOVE_COOLDOWN),
    ).fetchone()
    if row is None:
        return None
    return Released(str(row[0]), None if row[1] is None else str(row[1]), None)


def move_plan(connection: Connection, session_id: UUID | str | None, now: datetime) -> room.Plan | None:
    """Before the locks (ADR-631 section 1): the room of the task of main session `session_id` when a move may have
    released it - the hub asked it to release (`release_requested_at`; the device's end in the same push may not be
    stored yet) or a release is recorded on it (`RELEASED_SQL`) - and it has not ended, or ended within
    `MOVE_COOLDOWN`, for `moved_to` under the locks, which then only re-reads the bookings (`room.pick`); None for every
    other session, also a next session a move created that was never asked itself (the `device_short` of its first
    transition is no release). Called by the device's end (`agent_hub.outbox.handlers_session`), the sweep, the
    watchdog and the follow-up (`agent_hub.tasks.service.add_prompt`, `task_move_plan`)."""
    if session_id is None:
        return None
    row = connection.execute(
        "SELECT t.id, t.org_id, t.wg_id, t.owner_id, t.state, t.state_reason, s.device_id FROM hub.session s"
        " JOIN hub.task t ON t.id = s.task_id WHERE s.id = %s AND s.depth = 0 AND s.device_id IS NOT NULL"
        f" AND (s.ended_at IS NULL OR s.ended_at > %s) AND (s.release_requested_at IS NOT NULL OR {RELEASED_SQL})",
        (session_id, now - MOVE_COOLDOWN),
    ).fetchone()
    if row is None:
        return None
    source = room.device(connection, row[6], now)
    return room.plan(connection, TaskRow(*row[:6]), source, now, binding.online_window())


def task_move_plan(connection: Connection, task_id: UUID | str, now: datetime) -> room.Plan | None:
    """`move_plan` of the task's newest main session, read without a lock."""
    row = connection.execute(
        "SELECT id FROM hub.session WHERE task_id = %s AND depth = 0 ORDER BY created_at DESC, id DESC LIMIT 1",
        (task_id,),
    ).fetchone()
    return move_plan(connection, None if row is None else row[0], now)


def moved_row(
    connection: Connection,
    task: TaskRow,
    move: Released,
    to_device: str,
    *,
    ended: UUID | str,
    now: datetime,
    cut: bool,
) -> None:
    """The audit row `task.moved {from_device, to_device, reason, cut}` of the released session `ended` (ADR-631
    section 9; the task page shows the newest row of the task) and the job's cooldown (`task.moved_at`): once per
    released session and target, none when the target is the device it left."""
    if to_device == move.device_id:
        return
    found = connection.execute(MOVED_ROW_SQL, (ended, task.id, to_device)).fetchone()
    if bool(cast(tuple[bool], found)[0]):
        return
    connection.execute("UPDATE hub.task SET moved_at = %s WHERE id = %s", (now, task.id))
    audit(
        connection,
        HUB,
        MOVED,
        task,
        now,
        detail={"from_device": move.device_id, "to_device": to_device, "reason": MOVE_REASON, "cut": cut},
        session_id=UUID(str(ended)),
        device_id=UUID(to_device),
    )


def moved_to(
    connection: Connection,
    task: TaskRow,
    move: Released,
    now: datetime,
    *,
    plan: room.Plan | None = None,
    chosen_again: bool = False,
) -> Decision:
    """Where the next session of a moved task goes: the stored target after checking its room again (as `sweep.move`
    places a successor on the device `target` chose), else the next device with room (`agent_hub.capacity.room`), else
    the scheduler as today. `plan` is the room computed before the locks (`move_plan`); under them only the bookings
    are read again (`room.pick`). Without a plan of this task and device (a caller with none, such as a test that
    applies a transition directly) the room is computed here. `chosen_again`: the hub chose the task's program again
    since the target and the room were found, so the scheduler alone decides."""
    online = binding.online_window()
    if not chosen_again:
        if plan is None or plan.task_id != str(task.id) or plan.source != move.device_id:
            plan = room.plan(connection, task, room.device(connection, move.device_id, now), now, online)
        found = room.pick(connection, plan, now, prefer=move.target)
        if found is not None:
            return found
    return load.decide(
        connection,
        task.wg_id,
        now,
        online,
        pin=load.task_pin(connection, task.id),
        owner=task.owner_id,
        task=task.id,
        model=load.task_model(connection, task.id),
    )


def carry_over(
    connection: Connection,
    task: TaskRow,
    session_id: UUID | str,
    now: datetime,
    effects: Effects,
    *,
    by_device: bool = True,
    create: bool = True,
    plan: room.Plan | None = None,
) -> UUID | None:
    """After main session `session_id` of the locked task ended: the next main session (module docstring, "Next
    session"); its ID, None when none is due. At most one per end: it runs once per end, under the task's lock.

    Guards: none for a closed task, after a user asked to stop the session (`session.control` `stop`), when the ended
    session is not the task's newest main session, or when the caller created a successor already (`create` False).

    - **An end by the device** (`by_device`, a `stopped` it reported): when the session delivered a prompt (it ran; a
      session the device ends during its start, e.g. after an unassignment, never restarts itself, so a device that
      keeps refusing a workgroup cannot cause a chain of sessions) and prompts are pending there; the scheduler places
      the session like a follow-up's.
    - **The end of a session a move released** (`released`; ADR-631 section 3 step 4) - also the watchdog's end and a
      device failure's end of such a session, which pass `by_device` False: its mark is cleared; for an end with `cut`
      the cut turn's prompt is set as the session's `redeliver_event_id` before routing; and the next session is
      created whenever the carried list (`carried`: that prompt, then the undelivered ones) is not empty - also when the
      session never delivered a prompt, and for a plain cut with nothing else pending. After a cut it continues the cut
      session (`failover_of`; read as `cut`, `derive.failover_cut_sql`). It is placed on the stored target with its
      room checked again, else on the next device with room, else by the scheduler (`moved_to`, with the room `plan`
      its caller computed before the locks, `move_plan`), with the first
      transition's reason `device_short` and `moved_from`. Every such end writes the audit row `task.moved` once
      (`moved_row`, with the job's cooldown `task.moved_at`), so the task page shows the move: to the device the next
      session is placed on; without a next session to the stored target, where the next follow-up places it first;
      without both, the next follow-up writes it with the device it placed the session on (`pending_move`,
      `follow_up`). A released session that failed for want of an access lets the hub choose the program again first
      (`agent_hub.sessions.rechoice.after_failure`); when that changed, the scheduler places the next session, since
      the stored target and the room were found for the program before.
    Every next session is created after the end and after the last carried prompt, with `triggered_by` the author of
    the first carried one, so `resume_from` names the ended session and its restore waits for the final checkpoint."""
    from agent_hub.sessions import rechoice  # noqa: PLC0415 - the choice reads modules that import this one

    move = released(connection, session_id, now)
    if task.state == "closed" or not create:
        return None
    newest = cast(
        tuple[UUID],
        connection.execute(
            "SELECT id FROM hub.session WHERE task_id = %s AND depth = 0 ORDER BY created_at DESC, id DESC LIMIT 1",
            (task.id,),
        ).fetchone(),
    )
    held = cast(tuple[bool], connection.execute(STOPPED_BY_PERSON_SQL, (session_id,)).fetchone())[0]
    if str(newest[0]) != str(session_id) or held or (move is None and not by_device):
        return None
    if move is not None and move.cut_prompt is not None:
        # an end with `cut`: the prompt to deliver again is set before routing (ADR-631 section 3 step 4)
        connection.execute(
            "UPDATE hub.session SET redeliver_event_id = %s WHERE id = %s", (move.cut_prompt, session_id)
        )
    ended = routing_of(connection, [session_id])[str(session_id)]
    takes = carried(ended, None if move is None else move.cut_prompt)
    if move is not None and not takes:
        # no next session (section 4): the move is shown now when the target is stored, else when the next follow-up
        # places the new main session (`pending_move`, `agent_hub.tasks.service.add_prompt`)
        if move.target is not None:
            moved_row(connection, task, move, move.target, ended=session_id, now=now, cut=False)
        return None
    if not takes or (move is None and not ended.delivered):
        return None
    again = takes[: len(takes) - len(ended.pending)]
    # after every carried prompt of the task (all of them belong to the ended session, the newest), so they stay
    # carried ones; `triggered_by` is the author of the first carried one
    created = max(now, *(prompt.received_at + TICK for prompt in takes))
    chosen_again = move is not None and rechoice.after_failure(connection, task, created)
    decision = (
        moved_to(connection, task, move, created, plan=plan)
        if move is not None and not chosen_again
        else load.decide(
            connection,
            task.wg_id,
            created,
            binding.online_window(),
            pin=load.task_pin(connection, task.id),
            owner=task.owner_id,
            task=task.id,
            model=load.task_model(connection, task.id),
        )
    )
    new_id = UUID(uuid7(int(created.timestamp() * 1000)))
    ended_id = UUID(str(session_id))
    create_main_session(
        connection,
        task,
        new_id,
        decision,
        created,
        actor=HUB,
        effects=effects,
        reason=None if move is None else MOVE_REASON,
        triggered_by=first_author(connection, takes),
        # the marks of a moved task's next session, with its row: after a cut it continues the cut session, and the
        # decision of its model access keeps it in that session's provider family (ADR-791 section 2)
        continues=NOTHING if move is None else Continues(ended_id if again else None, moved_from=ended_id),
    )
    if move is not None and isinstance(decision, Placement):
        moved_row(connection, task, move, decision.device_id, ended=session_id, now=created, cut=bool(again))
    return new_id


def follow_up(
    connection: Connection,
    task: TaskRow,
    move: Released,
    decision: Decision,
    *,
    now: datetime,
    ended: UUID | str,
    session_id: UUID,
) -> None:
    """The new main session `session_id` a follow-up created by `decision` (`moved_to`) after the end of `ended`,
    which a move released and whose end created no next session (`pending_move`): it continues the move
    (`moved_from`), and `task.moved` names the device it was placed on unless that row exists already (the end wrote it
    with the stored target, where `moved_to` places it first). It continues no turn: it is a new main session after
    the former ended, so it carries no `failover_of` and gets a binding of its own (ADR-791 section 2)."""
    connection.execute("UPDATE hub.session SET moved_from = %s WHERE id = %s", (ended, session_id))
    if isinstance(decision, Placement):
        moved_row(connection, task, move, decision.device_id, ended=ended, now=now, cut=False)
