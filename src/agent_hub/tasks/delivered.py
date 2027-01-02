"""Tasks the hub closes because their result is delivered (ADR-4681 section 2).

`agent_hub.tasks.completion` books a task whose pull requests ended, and one whose agent requested `task.complete`. It
leaves two kinds of finished tasks open for ever: a task that never opened a pull request (an analysis, a review), and
one somebody reopened after its last pull request ended. The job `contexts.pulls_done` applies this rule to them after
that one, in the same pass.

The rule (`held`, None when it holds) reads the hub's own rows only. The task is closed when all of this is true:

1. nothing of it works or waits (KONZEPT E-106: a wait is no end), read from what is pending beside the stored state:
   no prompt waits for its delivery, no operation is under way, no session waits for the model provider or for quota,
   and no device of a live session is silent, since what runs there is unknown (`completion.waits`, the check every
   rule that closes a task shares); no session of it, subagents included, runs or starts (`completion.RUNNING`); it is
   `idle`, and its attention record derived now is `done/idle`
   (`agent_hub.attention.derive`: no question, approval, refused operation, model stop, wait or open pull request);
2. the newest main session rests (`idle`, `suspended`) after a turn that ended normally: the first `idle` after its
   newest `working` has no reason (a credit, a quota, a cut of the device and a stop of the model provider name one);
3. that turn answered: the session sent an output in it, after the newest prompt of the task, no input of a person came
   after the turn, and no person stopped the session or interrupted the turn;
4. `QUIET` passed since the turn ended and since the task became idle, so a person in a conversation can answer;
5. nobody reopened the task since the turn began: a task reopened by its status alone waits for the turn that follows;
6. every pull request it opened ended and owes nothing (`obligations.holds`), none lacks its link, and none it created,
   adopted, pushed, rebased, resolved the conflicts of or gave its title is still open (`open_pull`);
7. no to-do of it is open, whatever the switch `task_todos` says: work kept on its list while the switch was on is not
   lost to a close after it was turned off, and without a to-do the count is 0;
8. the early-stop check (`agent_hub.earlystop`) does not say the work was broken off: that turn end has no case, or one
   decided `legitimate`; an undecided or continued case and every other decision keep the task open, and so do an early
   stop of an earlier turn nothing settled since (`agent_hub.tasks.pending.ended_early_sql`: the answer to a mere
   question settles none) and a turn whose end nobody checked (`agent_hub.tasks.pending.end_unchecked_sql`), since no
   case proves nothing then.
   The attention record names the reason (section 7 of the decision);
9. no wake for what that turn left at work may still come (`agent_hub.tasks.pending.unread_sql`): the agent has not
   read the result of an operation or a subagent that ended since. Once the wake is lost (`pending.WAKE_BOUND`) this
   point holds the task no more;
10. the close loses nothing (`agent_hub.tasks.pending.unsaved_sql`, section 8): no change of a repository waits for a
   pull request, the device reported for this rest that git holds every file and that no terminal is attached, and no
   subagent with files of its own is left. The attention record names what is missing;
11. nobody else leads it: no working mode is on but `auto_merge`, which only decides about pull requests and gives the
   task no work, it is no hosted orchestrator's task and no process analysis, and no urgency hold of the session is
   open.

What cannot be read keeps the task open. The close is that of `completion` - the sessions stop, `completed_by` is
`system` - audited `task.close {by: "system", reason: "result_delivered", at[, pulls]}` with the end of the turn. A
prompt reopens the task as every closed one.

The rule is read without a lock first, and again under the task's lock before anything is written, so a double pass, a
second hub process and a restart close a task once, and a prompt that came in between keeps it open. The time decides
here and no event, so the job is what closes the task, up to a minute after the quiet time.

A pass costs one statement and nothing for a task that did not change (`candidates`): it looks at a task only during
`RECENT` after its quiet time passed or after its attention record or one of its to-dos changed (`CHANGED`), once the
bound of a lost wake passed (`LAPSED`), at once
when an event elsewhere names it (`agent_hub.tasks.looks`: a decision of the early-stop check, the end of a pull request
it took part in, the return of its device, the report of its rest, the end of a working mode), and otherwise once an
hour, in the minute its ID names (`SLOT`). That hourly look is the safety net: what it alone finds is an event the hub
lost, and the job logs it as a defect, except in the first hour of a process, which makes up for the time none ran.
No position decides that a task is looked at. A pass looks at `LIMIT` tasks at most and the next one goes on after the
last of them (`contexts.jobs`), so tasks the rule holds open never keep the others from their turn.

The rule needs neither the setting `hub_leads` of a workgroup nor the working mode `coordinator`, and changes nothing
for a task a person put into that mode (point 11).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents.hosted_rows import ROWS as HOSTED_ROWS
from agent_hub.attention import store as attention
from agent_hub.attention.derive import ENDED_EARLY, RESTS, UNPROVEN
from agent_hub.crypto.encoding import format_time
from agent_hub.sessions import rows
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, audit, close_task, lock_task
from agent_hub.tasks import completion, obligations, pending

Connection = psycopg.Connection[Any]
REASON = "result_delivered"
QUIET = pending.REST
"""How long a task rests before it is closed: the bound the hub gives a wake to reach its session
(`agent_hub.supervision.rules.DELIVERY_BOUND`), so nothing the platform still hands over is overtaken by the close."""
LIMIT = 200
"""The candidates of one pass (`completion.RECONCILE_MAX`)."""
FIRST = UUID(int=0)
OWN_ROLES = ("created", "adopted", "pushed", "rebased", "resolved_conflicts")
"""The roles by which a task's own work is in a pull request (`agent_hub.contexts.watch.WORKING_ROLES` without `asked`:
a person who asks for a review names the pull request of another task)."""
RECENT = timedelta(minutes=5)
"""How long after a change a pass still looks at the task (module docstring): several passes, so one that failed, met a
held row or fell into a restart of the hub is made up by the next."""
SLOT = "mod(get_byte(uuid_send(t.id), 15), 60) = %(slot)s"
"""The one minute of the hour in which a pass looks at the task `t` whatever changed: the last byte of a task ID is
random, so the resting tasks spread over the hour."""
CHANGED = (
    "((SELECT c.updated_at FROM hub.task_attention c WHERE c.task_id = t.id) > %(recent)s"
    " OR (SELECT max(i.state_at) FROM hub.task_todo_item i WHERE i.task_id = t.id) > %(recent)s)"
)
"""The attention record of the task `t` (also the end of its linked pull request) or a to-do of it changed within
`RECENT` (`updated_at`: the `since` of a record that names an earlier turn end lies before its change); both read by
the task (`task_attention_pkey`, `task_todo_item_position`). A subquery that answers one value is run per task: an
`EXISTS` the planner may answer from one scan of the whole table, closed tasks included."""
LAPSED = (
    f"(SELECT CASE WHEN u.reason = '{completion.UNREAD}' THEN NOT"
    f" {pending.unread_sql('t.id', '%(now)s::timestamptz')} ELSE false END"
    " FROM hub.task_attention u WHERE u.task_id = t.id)"
)
"""The record of the task `t` still says that a wake may come, and its bound passed (`pending.WAKE_BOUND`): only time
ends that wait, so no event names the task. True until the pass wrote what holds then."""
_CANDIDATES = (
    f"SELECT f.id, f.moved FROM (SELECT t.id, COALESCE(t.state_at > %(since)s OR {CHANGED} OR {LAPSED}, false)"
    " AS moved FROM hub.task t WHERE t.state <> 'closed' AND t.state = 'idle' AND t.open_todos = 0"
    " AND t.analysis IS NULL AND t.state_at <= %(quiet)s"
    f" AND (t.state_at > %(since)s OR {SLOT} OR {CHANGED} OR {LAPSED})"
    f" AND (SELECT a.reason IN ({', '.join(repr(reason) for reason in RESTS)}) FROM hub.task_attention a"
    " WHERE a.task_id = t.id)"
    # an ended one too: a task whose close may lose its files names that reason (`_show`)
    " AND (SELECT bool_or(s.state IN ('idle', 'suspended', 'stopped', 'failed')) FROM hub.session s"
    " WHERE s.task_id = t.id AND s.depth = 0) OFFSET 0) f WHERE f.id > %(after)s ORDER BY f.id LIMIT %(limit)s"
)
"""The tasks a pass looks at (module docstring). The inner query is planned by itself (`OFFSET 0`), so it reads the
tasks that are not closed by one of their partial indexes and never walks every task there was in the order of the
IDs; what it asks of a task it looks up by the task (`CHANGED`)."""
NO_JIT = "SET LOCAL jit = off"
"""Run before `_CANDIDATES`, for the caller's transaction: the planner estimates every lookup for every open task, though
most run for few or none, so at a few thousand open tasks the server compiled the statement's 238 expressions on every
pass: 736 of 770 ms at 3,000 open tasks, and the search itself took 28 ms."""
_OPEN_PULL = (
    "SELECT EXISTS (SELECT 1 FROM hub.core_pull_task ct JOIN hub.core_pull p ON p.repo_id = ct.repo_id"
    " AND p.number = ct.number WHERE ct.task_id = %(task)s AND p.state = 'open'"
    " AND (ct.source = 'title' OR ct.role = ANY(%(roles)s)))"
    " OR EXISTS (SELECT 1 FROM hub.pr_involvement i WHERE i.task_id = %(task)s AND i.role = ANY(%(roles)s)"
    " AND NOT EXISTS (SELECT 1 FROM hub.pr_link l WHERE l.wg_id = i.wg_id AND l.epoch = i.epoch AND l.tag = i.tag"
    " AND l.outcome IS NOT NULL)"
    " AND NOT EXISTS (SELECT 1 FROM hub.core_pull_task ct JOIN hub.core_pull p ON p.repo_id = ct.repo_id"
    " AND p.number = ct.number WHERE ct.task_id = %(task)s AND ct.operation_id = i.id AND p.state <> 'open'))"
)
"""A pull request the task's own work is in is open (`OWN_ROLES`, or a core pull request with the task's title): one of
the hub's state that is open, or one of any other repository without a known end - no outcome of its link and no ended
core pull request of the same operation. Read by the task (`core_pull_task_task`, `pr_involvement_task`)."""
_TURN = (
    "SELECT s.id, t.state = 'idle' AND t.state_at <= %(quiet)s AND t.open_todos = 0 AND t.analysis IS NULL"
    " AND NOT EXISTS (SELECT 1 FROM hub.session r WHERE r.task_id = t.id AND r.state = ANY(%(running)s)),"
    " EXISTS (SELECT 1 FROM hub.task_mode m WHERE m.task_id = t.id AND m.state = 'on' AND m.mode <> 'auto_merge')"
    f" OR EXISTS (SELECT 1 FROM {HOSTED_ROWS} h WHERE h.task_id = t.id)"
    " OR EXISTS (SELECT 1 FROM hub.urgency_hold u WHERE u.session_id = s.id AND u.released_at IS NULL),"
    " w.received_at, i.received_at, i.reason,"
    " (SELECT o.received_at FROM hub.event o WHERE o.session_id = s.id AND o.kind = 'session.output'"
    " ORDER BY o.scope_seq DESC LIMIT 1),"
    " (SELECT max(e.received_at) FROM hub.event e WHERE e.task_id = t.id AND e.scope_id = t.wg_id"
    " AND e.kind = 'prompt'),"
    " EXISTS (SELECT 1 FROM hub.early_stop_event f WHERE f.session_id = s.id AND f.turn_seq = i.seq"
    " AND f.event = 'found' AND NOT EXISTS (SELECT 1 FROM hub.early_stop_event d WHERE d.case_id = f.id"
    " AND d.event = 'final' AND d.reason = 'legitimate'))"
    " FROM hub.task t CROSS JOIN LATERAL (SELECT id FROM hub.session WHERE task_id = t.id AND depth = 0"
    " ORDER BY created_at DESC, id DESC LIMIT 1) s"
    " CROSS JOIN LATERAL (SELECT seq, received_at FROM hub.session_transition WHERE session_id = s.id"
    " AND state = 'working' ORDER BY seq DESC LIMIT 1) w"
    " CROSS JOIN LATERAL (SELECT seq, received_at, reason FROM hub.session_transition WHERE session_id = s.id"
    " AND state = 'idle' AND seq > w.seq ORDER BY seq LIMIT 1) i"
    " WHERE t.id = %(task)s"
)
"""The last turn of the newest main session with what the module docstring asks of it: no row without a session, a turn
or its end."""


@dataclass(frozen=True)
class Held:
    """Why a task stays open (`why`, a word of the module docstring's points for the tests and the log), or, with None,
    the session whose turn delivered the result, when that turn ended and how many pull requests the task opened."""

    why: str | None
    session_id: UUID | None = None
    ended_at: datetime | None = None
    pulls: int = 0


def candidates(connection: Connection, now: datetime, after: UUID = FIRST, limit: int = LIMIT) -> dict[UUID, bool]:
    """The tasks one pass looks at, by task ID from the one after `after` on (`_CANDIDATES`), each with whether a time
    or a row of it changed: False for one only the hourly look names (`SLOT`). The caller holds a transaction
    (`NO_JIT`)."""
    connection.execute(NO_JIT)
    times = {"now": now, "quiet": now - QUIET, "since": now - QUIET - RECENT, **due(now)}
    params = {"after": after, "limit": limit, **times}
    return {cast(UUID, row[0]): bool(row[1]) for row in connection.execute(_CANDIDATES, params).fetchall()}


def due(now: datetime) -> dict[str, Any]:
    """The parameters of `SLOT` and `CHANGED` for a pass at `now`."""
    return {"slot": int(now.timestamp() // 60) % 60, "recent": now - RECENT}


def open_pull(connection: Connection, task_id: UUID) -> bool:
    """Whether a pull request the task's own work is in is open (`_OPEN_PULL`)."""
    row = connection.execute(_OPEN_PULL, {"task": task_id, "roles": list(OWN_ROLES)}).fetchone()
    return bool(cast(tuple[bool], row)[0])


def held(connection: Connection, task_id: UUID, now: datetime) -> Held:  # noqa: PLR0911, PLR0912 - one per reason
    """What keeps the task open now (module docstring), None in `why` when its result is delivered."""
    from agent_hub.supervision import facts as supervision  # noqa: PLC0415 - it imports the areas that import this one

    turn = {"task": task_id, "quiet": now - QUIET, "running": list(completion.RUNNING)}
    row = connection.execute(_TURN, turn).fetchone()
    if row is None:
        return Held("no_turn")
    session, rests, led, began, ended, reason, output, prompt, broken_off = row
    waits = completion.waits(connection, task_id)
    if waits is not None:
        return Held(waits)
    if not rests or now - ended < QUIET:
        return Held("not_quiet")
    if led:
        return Held("led")
    if reason is not None:
        return Held("turn_cut")
    if output is None or output < began or (prompt is not None and output <= prompt):
        return Held("no_answer")
    if broken_off:
        return Held(completion.EARLY)
    found = supervision.read(connection, task_id, now)
    if found is None or found.session_state not in ("idle", "suspended") or found.running:
        return Held("works")
    if found.stopped or found.interrupted:
        return Held("stopped")
    if found.attention == ENDED_EARLY:  # an earlier turn: the last one has no case
        return Held(completion.EARLY)
    if found.attention != ("done", completion.IDLE):
        # points 8 to 10: the record derived now names what is not proven
        return Held(found.attention[1] if found.attention[1] in UNPROVEN else "attention")
    if found.person_at is None or found.person_at >= ended:
        return Held(completion.PROMPT)
    reopened = completion.reopened_at(connection, task_id)
    if reopened is not None and began < reopened:
        return Held(completion.REOPENED)
    pulls = completion.outcomes_of(connection, task_id)
    if any(outcome not in completion.FINAL_OUTCOMES for outcome in pulls):
        return Held(completion.PULLS_OPEN)
    if completion.link_pending(connection, task_id) or open_pull(connection, task_id):
        return Held(completion.PULLS_OPEN)
    owed = obligations.holds(connection, task_id)
    return Held(owed) if owed is not None else Held(None, session, ended, len(pulls))


CLOSED, SHOWN = "closed", "shown"


def _show(connection: Connection, task_id: UUID, now: datetime, effects: Effects) -> bool:
    """Derive the attention record of a task the rule holds open again when it does not say yet why (`RESTS`): time
    makes these records, no write of the task does; whether it changed. A record that is right costs reads and no
    lock."""
    return bool(attention.moved(connection, [task_id], now)) and attention.refresh(connection, task_id, now, effects)


def close_if_delivered(connection: Connection, task_id: UUID, now: datetime, effects: Effects) -> str | None:
    """Close the task when its result is delivered (module docstring; `CLOSED`), or show why its end is none (`_show`;
    `SHOWN` when its record changed); None when nothing was written."""
    if held(connection, task_id, now).why is not None:
        # most candidates: neither the audit lock nor the row is taken
        return SHOWN if _show(connection, task_id, now, effects) else None
    task = lock_task(connection, task_id)
    found = held(connection, task_id, now)
    if task is None or found.why is not None:
        return None
    from agent_hub.tasks.service import stop_sessions  # noqa: PLC0415 - the service is the tasks area's writer

    closed = close_task(connection, task, now, HUB, effects)
    stop_sessions(connection, closed, now, HUB, effects)
    detail: dict[str, Any] = {"by": "system", "reason": REASON, "at": format_time(cast(datetime, found.ended_at))}
    if found.pulls:
        detail["pulls"] = found.pulls
    audit(connection, HUB, "task.close", closed, now, detail=detail, session_id=found.session_id)
    effects.org_frame(closed.org_id, "task", rows.task_json(connection, task_id) or {})
    return CLOSED
