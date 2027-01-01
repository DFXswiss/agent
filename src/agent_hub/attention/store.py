"""Storing the attention record of a task (ADR-076 sections 1 and 4; 02-data-model.md section 2.4 `task_attention`).

`refresh(connection, task_id, now, effects)` is the writer of the record in `hub.task_attention`; the only other writer
is `announce`, which raises only `updated_at` and sends the record again after a change of the task's chosen device
(`PUT /v1/tasks/{task}/placement`), so a client that shows the task beside its record refreshes both; since rule E-78
nothing of the served record depends on the chosen device. Every writer that changes an input of the
derivation calls `refresh` at the end of its transaction (`agent_hub.sessions.taskstate.refresh_task` and
`close_task`, the writers of operation states). It

1. takes the global audit lock (`agent_hub.audit.chain.AUDIT_LOCK`, re-entrant: nearly every writer holds it already
   because `append_events` and `append_audit` take it), then locks the task's attention row (`FOR UPDATE`, inserting
   it from the task row when missing) - so two refreshes of one task serialize on the row and the later one derives
   from the earlier one's committed state (READ COMMITTED). The audit lock is taken before the attention row and held
   to the commit, so a transaction never waits for the audit lock while it holds an attention row: the attention row
   adds no cycle to the existing lock order (the order of the task, session and audit locks among the other writers is
   unchanged by this area). The placement of a waiting session takes no audit lock (`audit.chain.without_audit_lock`,
   ADR-2964): the attention row alone serializes it with the other refreshes of the task, and its waits are bounded
   (`agent_hub.scheduler.occupancy`, "Lock order");
2. reads the inputs (`read_inputs_all`; the open holds of the urgency rule, `agent_hub.urgency.store.held_sessions`,
   only while the switch `urgency_quota_pause` is on, ADR-1148) and derives the record (`agent_hub.attention.derive`);
3. writes only on a change; `updated_at` grows strictly per row (at least 1 µs past the stored value), so a client
   that keeps the newest record by `updated_at` never drops a later write as stale. `seq` counts the occasions: +1
   when the category changes, or the reason or ref inside `needs_decision` / `blocked`; `since` is the time the
   record's present reason began (ADR-4783): it begins again when the reason becomes another one (`question` to
   `approval`, `queued` to `starting`, `quota_wait` to `urgency_hold`) and stays while only the ref changes. Inside
   `working` a phase of the work changes neither, but a wait begins with itself and so does the work after it
   (`_waits`), and a silent device names the time it went silent. Inside `done` it is the time the task entered its
   reason, so a task closed after it lay idle counts as finished when it was closed, by a person, the system or its
   agent (HOT-53, "Finished today"), of `needs_decision/model_refused` the time of the stop (the task's `state_at`,
   ADR-4581) or `blocked/model_retry` (ADR-4686), of `blocked/model_access_missing` for a subagent the beginning
   of its wait (`Attention.since`),
   of `blocked/pulls_unheard` the beginning of the device's silence (ADR-1517 section 10), of
   `blocked/ended_early` and every reason of `derive.UNPROVEN` the end of the turn (ADR-4681), and of
   `blocked/wake_pending` and `blocked/wake_unknown` the end of the step the agent is being woken for
   (ADR-4685; `blocked/wake_undelivered` keeps it). A new row starts with `seq` 1 and `since` = the task's last state
   change. The `since` of an open step (rule 1a) is always the time the step was captured, so a record that is derived
   again and a step that was closed and opened again keep the step's age. `need` is what the agent on an open step
   waits for (rule 1a); it is never served, and its start counts as an occasion (`seq` +1, `since` stays).
   `stands_since` is the
   beginning of the whole standstill: since when nothing of the task has worked, whatever reasons its record named
   since; null while something works, while nobody can tell whether a test runs (`Inputs.run_untold`) and of a closed
   task. `cause_since` is the beginning of the part of it in which the reason has said why the task stands, or has not
   (`derive.UNNAMED_REASONS`); the job `attention.standstill` counts by it, and it is not served;
4. records, for a change, the stream frame `attention` (the `attention_row`, for the readers of the task's workgroup)
   and, when an occasion of `needs_decision` / `blocked` starts, the signal `task.attention` (`task_id`, `org_id`,
   `wg_id`, `owner_id`, `category`, `reason`, `seq`, `task_state`; sent after the commit, the notifications area
   subscribes) - not for a row created late for an older task (`since` before `now`), which describes a known state, and
   not for a wait that ends by itself within minutes (`derive.QUIET_WAITS`): nobody has to act on it.
   A record that begins to wait until a time sends the signal `attention.timed` (`TIMED`).
   A `need` that starts sends that signal with the need as its `reason`, and the person of the step, who was told when
   the step was recorded, gets no second one. A reason of `derive.UNPROVEN` sends none: the turn that ended was told
   already, and time alone or a device that reports nothing makes it (ADR-4681 section 8);
5. keeps the event of a task that went idle, asks, failed or stopped for the passes of the hosted orchestrators that
   watch it (`agent_hub.orchestration.events`), in the same transaction and after the attention rows; a `need` that
   starts is such an event as well. A task that went idle is told once, not again when a reason of `derive.UNPROVEN`
   comes or goes.

`refresh_all(connection, task_ids, now, effects)` does the same for several tasks with each step once for all of them
(ADR-1191: a request that ends the work of many tasks, `agent_hub.tasks.completion.report`): the audit lock once, the
attention rows locked in the order of their task IDs, the inputs read and the changed records written together, the
frames and signals in that order. `refresh` is `refresh_all` of one task.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.attention import pulls
from agent_hub.attention.derive import (
    BLOCKING_CODES,
    CLOSED,
    DONE,
    GITHUB_WAIT,
    HUB_CONTINUES,
    HUB_UNKNOWN,
    IDLE,
    LOGIN_STOP,
    MODEL_REFUSED,
    MODEL_RETRY,
    NO_AGENT_STEP,
    OCCASIONS,
    PULLS_UNHEARD,
    QUESTION_TYPES,
    QUIET_WAITS,
    QUOTA_CHOICE,
    QUOTA_WAIT,
    REFUSED_STATES,
    RESTING,
    RUNNING_OPERATION_STATES,
    SUCCEEDED,
    UNNAMED_REASONS,
    UNPROVEN,
    WAKE_UNDELIVERED,
    WAKES,
    WORKING,
    Attention,
    Inputs,
    Operation,
    continuation_expected,
    derive,
    hub_next,
    quota_paused,
    served,
    waits,
)
from agent_hub.audit.chain import wait_audit_lock
from agent_hub.billing import credit
from agent_hub.openpulls.wakes import LIMIT, limited, silent
from agent_hub.operations.types import PERSON_REQUEST
from agent_hub.orchestration import events
from agent_hub.sessions.derive import (
    INTERRUPTED_SQL,
    RESUMING,
    RETRY_STARTS_S,
    STARTUP,
    instruction_waits_sql,
    retry_until_sql,
    unserved_subagents_sql,
)
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.rows import as_json
from agent_hub.supervision.rules import OF_TODOS
from agent_hub.tasks.pending import REST, broken_off_sql, end_unchecked_sql, ended_early_sql, unread_sql, unsaved_sql

Connection = psycopg.Connection[Any]
FRAME = "attention"
SIGNAL = "task.attention"
TIMED = "attention.timed"
"""The signal of a record that waits until a time from now on (`github_wait`, `model_retry`), without identifiers: the
record is derived again when that time has passed (`agent_hub.attention.signals.follow_times`)."""
ROW_FIELDS = (
    "task_id",
    "category",
    "reason",
    "ref_kind",
    "ref_id",
    "since",
    "seq",
    "subagents_total",
    "subagents_active",
    "updated_at",
    "wait_until",
    "hub_next",
    "stands_since",
)
QUOTA_REASONS = frozenset({QUOTA_CHOICE[1], QUOTA_WAIT[1], GITHUB_WAIT[1], MODEL_RETRY[1]})
"""The reasons whose rows always carry `wait_until`, null when the time is unknown (ADR-081 section 5; `github_wait`,
HOT-52; `model_retry`, FIX-02 amendment 2026-12-11); every other row carries it only with a stored time."""
ROW_COLUMNS = ", ".join(f"a.{name}" for name in ROW_FIELDS) + ", a.owner_id"
"""The stored fields of the row (`ROW_FIELDS`), then what `attention_json` derives the rest from: the task's owner."""
ROW_WIDTH = len(ROW_FIELDS) + 1
"""The number of `ROW_COLUMNS`."""
SELF_ENDING = frozenset({HUB_CONTINUES, HUB_UNKNOWN})
"""The next steps of a wait nobody has to end (`_waits`)."""
UNSEEN_SILENCE = timedelta(minutes=2)
"""How old the silence of a device may be when a record first says that nothing works: two passes of the job
`attention.recheck`. An older one was seen while something else of the task still worked."""
_STORED = (
    "org_id, wg_id, owner_id, category, reason, ref_kind, ref_id, since, seq, subagents_total, subagents_active,"
    " wait_until, need, hub_next, stands_since, cause_since"
)


@dataclass(frozen=True)
class Stored:
    """The stored record of a task (the columns `refresh` compares)."""

    org_id: UUID
    wg_id: UUID
    owner_id: UUID
    category: str
    reason: str
    ref_kind: str | None
    ref_id: UUID | None
    since: datetime
    seq: int
    subagents_total: int
    subagents_active: int
    wait_until: datetime | None = None
    need: str | None = None
    hub_next: str | None = None
    stands_since: datetime | None = None
    cause_since: datetime | None = None


@dataclass(frozen=True)
class Read:
    """What `read_inputs_all` found for a task: the derivation inputs, the counters, the task's last state change and,
    of an open step (rule 1a), the time it was captured."""

    inputs: Inputs
    subagents_total: int
    subagents_active: int
    state_at: datetime
    captured_at: datetime | None = None


# The lookups of one task's or session's rows below are correlated subqueries: the planner estimates their rows from the
# column's distinct values, not from the task, so where a few tasks hold most rows it expects the first match at once
# and scans the whole table (ADR-1191: 120.2 ms beside 1,000,000 links of another task on develop 57db10d). Each
# yes-or-no lookup therefore asks for one row in the order of an index that leads with the key (`ORDER BY ... LIMIT 1`
# in a scalar subquery: an `EXISTS` drops both before planning): a scan of the table would have to sort every row it
# keeps, which no estimate makes cheaper, so the plan reads at most the key's first index entry
# (`_NEWEST_WORKING`, `_RUNNING`, `LINK_OPEN`; the partial indexes of migration 20261222232441_attention_inputs_open).
_NEWEST_WORKING = (
    "(SELECT w.seq FROM hub.session_transition w WHERE w.session_id = m.id AND w.state = 'working'"
    " ORDER BY w.seq DESC LIMIT 1)"
)
"""The main session's newest `working` transition (`session_transition_pkey`, newest first), NULL while it never
worked."""
RUNNING_LIST = ", ".join(f"'{state}'" for state in RUNNING_OPERATION_STATES)
_RUNNING = (
    "(SELECT true FROM hub.operation o WHERE o.task_id = t.id"
    f" AND o.state IN ({RUNNING_LIST}) AND NOT {instruction_waits_sql('o')}"
    " ORDER BY o.created_at DESC, o.id DESC LIMIT 1) IS NOT NULL"
)
"""The task has a running operation (`operation_task_running`, whose predicate names the same literal states); an
instruction that waits behind a subagent that stands still is none (ADR-4686)."""
LINK_OPEN = (
    "(SELECT true FROM hub.pr_link l WHERE l.task_id = t.id AND l.session_id IS NOT NULL AND l.outcome IS NULL"
    " ORDER BY l.created_at LIMIT 1) IS NOT NULL"
)
"""The task has a link of a session that is neither merged nor closed (`pr_link_task_open`)."""
ON_ITS_WAY = ", ".join(f"'{state}'" for state in (WORKING, *STARTUP, RESUMING))
"""The states of a session that works or is on its way to work (of a subagent: rule 5)."""
WAITING_TYPES = (
    "browser.open",
    "github.get_checks",
    "mac.request",
    "mail.find",
    "subagent.instruct",
    "subagent.request",
    "test.run",
    "workvm.request",
)
"""Operations whose `executing` is a wait - for a machine, an agent, a check or a mail -, never work of the task
(KONZEPT E-106); so is every `host.*` operation, which waits for the owner's own computer. A test works once a computer
runs it (`hub.run_placement`)."""
_WAITING_LIST = ", ".join(f"'{name}'" for name in WAITING_TYPES)
_RUNS = (
    "SELECT COALESCE(bool_or((p.id IS NOT NULL AND LEAST(g.offline_since, g.retired_at) IS NULL)"
    f" OR (n.state = 'executing' AND n.type NOT IN ({_WAITING_LIST}) AND NOT starts_with(n.type, 'host.')"
    " AND NOT COALESCE(starts_with(n.type, 'github.') AND y.github_wait_until > %(now)s, false)"
    " AND LEAST(h.offline_since, h.retired_at) IS NULL)), false) AS machine_runs,"
    " min(LEAST(g.offline_since, g.retired_at, h.offline_since, h.retired_at)) AS silent_since,"
    # every test the hub places has its ticket from the first moment it queues (`hub.work_start`)
    " COALESCE(bool_or(n.type = 'test.run' AND n.state = 'executing' AND LEAST(h.offline_since, h.retired_at) IS NULL"
    " AND (SELECT k.seq FROM hub.work_start k WHERE k.operation_id = n.id ORDER BY k.operation_id LIMIT 1) IS NULL),"
    " false) AS run_untold,"
    # a test no machine runs: its ticket waits, or nobody asked for its place yet because it is only accepted
    " COALESCE(bool_or(n.type = 'test.run' AND p.id IS NULL), false) AS test_waits"
    # the newest running operations in the order of `operation_task_running`, then only lookups by primary keys
    " FROM (SELECT o.id, o.type, o.state, o.session_id FROM hub.operation o WHERE o.task_id = t.id"
    f" AND o.state IN ({RUNNING_LIST}) ORDER BY o.created_at DESC, o.id DESC LIMIT 50) n"
    " JOIN hub.session y ON y.id = n.session_id AND y.state NOT IN ('stopped', 'failed')"
    " LEFT JOIN hub.device h ON h.id = y.device_id"
    " LEFT JOIN hub.run_placement p ON p.operation_id = n.id AND p.state = 'running'"
    " LEFT JOIN hub.device g ON g.id = p.target"
)
"""Of the task's running operations: whether one is machine work that runs (`Inputs.machine_runs`), since when a device
one of them depends on is silent, whether one is a test the hub was never asked to place (`Inputs.run_untold`), and
whether one is a test no machine runs (`Inputs.test_waits`)."""
_SESSIONS = (
    "SELECT depth, state, state_reason, wait_until, github_wait_until, retry_wait_until,"
    f" {INTERRUPTED_SQL} AS interrupted,"
    " (SELECT LEAST(v.offline_since, v.retired_at) FROM hub.device v WHERE v.id = device_id) AS silent_at"
    " FROM hub.session WHERE task_id = t.id"
)
"""The task's sessions, each with the time since which its device is offline or retired (NULL: it is neither)."""
_RESTED = (
    f"t.state = 'idle' AND t.state_at <= %(now)s::timestamptz - make_interval(secs => {int(REST.total_seconds())})"
)
"""The task is idle and rested for `REST`: only then the end of its last turn is judged (rule 6, ADR-4681)."""
_ESCALATED = (
    "COALESCE((SELECT v.event = 'escalated' AND v.person_at IS NOT DISTINCT FROM {person}"
    " FROM hub.task_supervision v WHERE v.task_id = t.id AND v.event <> 'delivered' AND {kind}"
    " ORDER BY v.at DESC, v.id DESC LIMIT 1), false)"
)
"""The newest row of one kind is an escalation (`{person}`: `person_input`). A delivery a device reports after the
escalation never takes its place, and neither does a row of the other kind."""
_INPUTS = (
    "SELECT t.state, t.state_reason, t.state_at, m.id, m.state, m.state_reason, m.wait_until, m.dfx_choice,"
    " t.model_consent, t.org_id,"
    # the end of the main session's previous turn: its newest `idle` before its newest `working` (the start of the
    # first turn when there is none); NULL while it never worked
    f" CASE WHEN {_NEWEST_WORKING} IS NOT NULL"
    " THEN COALESCE((SELECT max(i.at) FROM hub.session_transition i WHERE i.session_id = m.id AND i.state = 'idle'"
    f" AND i.seq < {_NEWEST_WORKING}), TIMESTAMPTZ '0001-01-01 00:00:00+00') END,"
    " (SELECT max(e.received_at) FROM hub.event e WHERE e.task_id = t.id AND e.scope_id = t.wg_id"
    " AND e.kind = 'prompt'),"
    " s.main_working, s.subagent_working, s.subagents_total, s.subagents_active,"
    f" {_RUNNING},"
    # an active device of the workgroup, or one given to the whole organization (KOR-41, `org_device`)
    " (EXISTS (SELECT 1 FROM hub.wg_device d JOIN hub.wg w ON w.id = d.wg_id"
    " JOIN hub.org_member p ON p.org_id = w.org_id AND p.principal_id = d.device_id AND p.removed_seq IS NULL"
    " JOIN hub.device v ON v.id = d.device_id AND v.state = 'active'"
    " WHERE d.wg_id = t.wg_id AND d.unassigned_seq IS NULL)"
    " OR EXISTS (SELECT 1 FROM hub.org_device o"
    " JOIN hub.org_member p ON p.org_id = o.org_id AND p.principal_id = o.device_id AND p.removed_seq IS NULL"
    " JOIN hub.device v ON v.id = o.device_id AND v.state = 'active'"
    " WHERE o.org_id = t.org_id AND o.unassigned_seq IS NULL)),"
    # the person a `todo` task waits for when it is not its owner (ADR-351)
    " CASE WHEN t.status = 'todo' AND t.assignee_id <> t.owner_id THEN t.assignee_id END,"
    # a pull request the task opened (a link of a session) that is neither merged nor closed (HOT-53, rule 6): what it
    # lacks is read by `agent_hub.attention.pulls` only for an idle task that has one
    f" {LINK_OPEN},"
    " s.github_wait_until, s.retry_until,"
    # rule 3a: the newest input of a person (`person_input`), the record's cut-off and the question it shows now
    " {person}, a.asked_since, a.ref_id,"
    # rule 6 (ADR-1490, ADR-4681): the task's newest row of the hub's supervision about its pull requests, or the one
    # about its to-dos, is an escalation under that newest input (`_ESCALATED`), or else the guard of open pull requests
    # used up its wakes for one of the task's (`LIMIT`, ADR-1517 section 10; its other part, the silent device, is a
    # column of its own below).
    # Both parts run in every statement built from `_INPUTS`, that is `_INPUTS_ALL`, in these calls:
    # - `refresh` / `refresh_all` of a task that is not closed: `sessions.taskstate` (`refresh_task`, `settle_all`,
    #   `close_tasks`, and so every writer of a session's or an operation's state), `sessions.transitions.record_all`,
    #   `tasks.completion` (`complete_all`; `_close_all` only for a task that was not closed after all), `tasks.fields`,
    #   `tasks.requests`, `tasks.service.create_task`, `contexts.store` and `contexts.jobs`, `models.routes.consent`,
    #   `supervision.store.step`, `openpulls.store`, `attention.jobs`;
    # - `read_inputs_all` alone: `supervision.facts.read`; `rehearse`: `operations.rehearsal.prepare`.
    # Both conditions also stand in `attention.jobs._RECHECK`, and the one of the silent device in `openpulls.wakes`.
    # All of these measured together: `tests/platform/hub/openpulls/test_openpulls_timing.py` and the timing files of
    # those areas, run with the heavy runs after Review 1.
    f" CASE WHEN {_ESCALATED.replace('{kind}', 'NOT ' + OF_TODOS.format(row='v'))}"
    f" OR {_ESCALATED.replace('{kind}', OF_TODOS.format(row='v'))} THEN 'escalated'"
    f" WHEN {limited('t.id', '{person}')} THEN '{LIMIT}' END,"
    # rule 2a b: the main session's current access order still waits (by the primary key of `hub.session_access`)
    " EXISTS (SELECT 1 FROM hub.session_access q WHERE q.session_id = m.id AND q.wait IS NOT NULL),"
    # rule 1a (ADR-2911): the person an open step waits for - a task a `person.request` captured (by the primary key of
    # `hub.operation`); one nobody is assigned to any more waits for its owner
    " (SELECT COALESCE(t.assignee_id, t.owner_id) FROM hub.operation r WHERE r.id = t.request_operation_id"
    f" AND r.type = '{PERSON_REQUEST}'), t.created_at,"
    # rule 6 (ADR-4681 section 7): a turn stopped early and nothing settled that since, or nobody knows, because the end
    # of the last turn was not checked - at once where the last turn stopped early and the hub continues it no more
    f" CASE WHEN {_RESTED} THEN {ended_early_sql('t.id')} WHEN t.state = 'idle' THEN {broken_off_sql('t.id')}"
    " ELSE false END,"
    f" CASE WHEN {_RESTED} THEN {end_unchecked_sql('t.id')} ELSE false END,"
    # rule 6 (ADR-4681 sections 2 and 8): a wake for what that turn left may still come, or a close may lose something
    f" CASE WHEN {_RESTED} THEN {unread_sql('t.id', '%(now)s::timestamptz')} ELSE false END,"
    f" CASE WHEN {_RESTED} THEN {unsaved_sql('t.id')} END,"
    # rule 6 (ADR-4685): the hub gave up a wake of the main session, which began no turn since (`LINK_OPEN` says why
    # it asks for one row in the order of the index, here `session_ping_undelivered`). The turn began after that by the
    # clock of its device too: a device that was away reports a turn of before when it comes back
    " (SELECT true FROM hub.session_ping g WHERE g.session_id = m.id AND g.delivered_at IS NULL"
    " AND g.gave_up_at IS NOT NULL AND g.gave_up_at >= COALESCE((SELECT LEAST(w.received_at, w.at)"
    " FROM hub.session_transition w WHERE w.session_id = m.id AND w.state = 'working' ORDER BY w.seq DESC LIMIT 1),"
    " '-infinity'::timestamptz) ORDER BY g.created_at LIMIT 1) IS NOT NULL,"
    # rule 6 (ADR-4685, KONZEPT E-106): since when the hub is waking the main session for the end of a step - the end of
    # the oldest step whose wake is neither delivered nor given up (the same index; an aggregate reads every row its
    # condition keeps, so no early end tempts the planner to a scan). Only the delivery ends the wait: a turn the hub
    # heard of since may be an old one
    " (SELECT min(COALESCE(g.step_ended_at, g.created_at)) FROM hub.session_ping g WHERE g.session_id = m.id"
    " AND g.delivered_at IS NULL AND g.next_at < 'infinity'),"
    # since when the session's device is away (as `agent_hub.sessions.derive.works_sql` judges it), for the same wake
    # and for a prompt no turn took yet
    " (SELECT LEAST(v.offline_since, v.retired_at) FROM hub.device v WHERE v.id = m.device_id),"
    # rules 3d and 6 (ADR-4686): the subagents that stand still without a model access
    " x.missing_since, x.instruction_until,"
    # rule 6 (ADR-1517 section 10): since when the device of the main session takes no notice of the guard
    f" {silent('t.id', 'm.id')}, s.subagent_login,"
    # ADR-4783: what of the task works now, the silent device it depends on, and what the hub does with a resting one
    " s.turn_runs, s.silent_since, u.machine_runs, u.silent_since,"
    " CASE WHEN t.state = 'idle' AND m.state NOT IN ('stopped', 'failed') THEN {untaken} ELSE false END,"
    " CASE WHEN t.state = 'idle' THEN {closes} ELSE false END, u.run_untold,"
    " u.test_waits, s.subagent_starts"
    " FROM hub.task t LEFT JOIN hub.task_attention a ON a.task_id = t.id"
    " LEFT JOIN LATERAL (SELECT id, state, state_reason, wait_until, dfx_choice, device_id FROM hub.session"
    " WHERE task_id = t.id AND depth = 0"
    " ORDER BY created_at DESC, id DESC LIMIT 1) m ON TRUE"
    " CROSS JOIN LATERAL (SELECT COALESCE(bool_or(depth = 0 AND state = 'working'), false) AS main_working,"
    # a subagent works or is on its way to work (ADR-4581, as `agent_hub.sessions.derive.works_sql` counts it)
    f" COALESCE(bool_or(depth > 0 AND state IN ({ON_ITS_WAY})), false) AS subagent_working,"
    f" COALESCE(bool_or(depth > 0 AND state IN ({ON_ITS_WAY}) AND state <> 'working'), false) AS subagent_starts,"
    " count(*) FILTER (WHERE depth > 0) AS subagents_total,"
    " count(*) FILTER (WHERE depth > 0 AND state NOT IN ('stopped', 'failed')) AS subagents_active,"
    # the earliest GitHub quota wait of a live session that has not passed (HOT-52; a runner restarted during a wait
    # never reports its end, and such a passed time must not hide a later wait of another session)
    " min(github_wait_until) FILTER (WHERE state NOT IN ('stopped', 'failed') AND github_wait_until > %(now)s)"
    " AS github_wait_until,"
    # the earliest continuation of a turn a model error ended that is to come or starting (FIX-02 amendment 2026-12-11)
    f" {retry_until_sql('%(now)s')} AS retry_until,"
    # a subagent rests with a refused login, which the runner continues (`continuation_expected`); the row keeps the
    # stop's reason through a pause (`agent_hub.sessions.transitions._STOP_KEPT`)
    " COALESCE(bool_or(depth > 0 AND state IN ('idle', 'suspended')"
    f" AND state_reason = '{LOGIN_STOP}'), false) AS subagent_login,"
    " COALESCE(bool_or(state = 'working' AND NOT interrupted AND wait_until IS NULL AND silent_at IS NULL), false)"
    " AS turn_runs,"
    # a silent device matters where it carries a turn, a start or a wait of rules 3c and 3d (of a continuation as long
    # as `retry_until_sql` names it)
    f" min(silent_at) FILTER (WHERE state IN ({ON_ITS_WAY}) OR (state NOT IN ('stopped', 'failed')"
    " AND (github_wait_until > %(now)s"
    f" OR retry_wait_until > %(now)s::timestamptz - interval '{RETRY_STARTS_S} seconds'))) AS silent_since"
    f" FROM ({_SESSIONS}) z) s"
    f" CROSS JOIN LATERAL ({_RUNS}) u"
    f" CROSS JOIN LATERAL {unserved_subagents_sql('t.id')} x"
    " WHERE t.id = %(task)s"
)
# Rule 3a: the task's open question - the newest question or approval of any of its main sessions (an earlier one too:
# the continuation after a failure) decided by the hub after the last input of a person (`person_input`, hub clock),
# except one the main session asked in the turn it works in now (created after the end of its previous turn, device
# clock, as `_LAST_TURN` reads a turn): that turn shows `working` until it ends. Turns the platform starts itself end no
# question (ADR-076 addendum 2026-12-14). A question asked before the record's cut-off (`asked_since`, migration
# 20261214195512_open_questions) counts only while the record shows it. State and types are literals, so the planner
# reads the partial index `operation_task_asked` (only the task's succeeded questions) instead of every operation.
_QUESTION_LIST = ", ".join(f"'{name}'" for name in sorted(QUESTION_TYPES))
_ASKED = (
    "SELECT o.id, o.type, o.state, o.error_code FROM hub.operation o"
    " JOIN hub.session s ON s.id = o.session_id AND s.depth = 0"
    f" WHERE o.task_id = %(task)s AND o.state = '{SUCCEEDED}' AND o.type IN ({_QUESTION_LIST})"
    " AND COALESCE(o.decided_at, o.created_at) > %(person)s"
    " AND (o.created_at > %(since)s OR o.id = %(shown)s)"
    " AND NOT COALESCE(o.session_id = %(working)s AND o.created_at > %(turn)s, false)"
    " ORDER BY o.created_at DESC, o.id DESC LIMIT 1"
)
# Rule 3b: the newest refused operation of the main session's last turn (created by the device after the end of its
# previous turn - its last `idle` before its newest `working`, device clock; an operation may be requested a moment
# before the guest reports `working` - and decided by the hub after the last prompt, hub clock) that matters.
_LAST_TURN = (
    "SELECT o.id, o.type, o.state, o.error_code FROM hub.operation o"
    " WHERE o.session_id = %(session)s AND o.created_at > %(turn)s"
    " AND COALESCE(o.decided_at, o.created_at) > %(prompt)s"
    " AND o.state = ANY(%(refused)s) AND o.error_code = ANY(%(codes)s)"
    " AND NOT EXISTS (SELECT 1 FROM hub.operation l WHERE l.task_id = o.task_id AND l.type = o.type"
    " AND l.state = %(succeeded)s AND (l.created_at, l.id) > (o.created_at, o.id))"
    " ORDER BY o.created_at DESC, o.id DESC LIMIT 1"
)
_NO_PROMPT = datetime.fromisoformat("0001-01-01T00:00:00+00:00")


def _credit_counts(row: tuple[Any, ...], *, held: bool) -> bool:
    """Whether the record of an `_INPUTS` row asks for its org's credit: only for a main session that waits for model
    quota, is held by the urgency rule (`held`, rule 2a) or is suspended for model quota (rule 2a c: credit first once
    the wait is lifted)."""
    main_state, main_reason, wait_until = row[4:7]
    return held or waits(main_state, main_reason, wait_until) or quota_paused(main_state, main_reason)


def _held(connection: Connection, main_ids: Sequence[UUID | None]) -> Callable[[], set[UUID]]:
    """The main sessions of `main_ids` with an open hold of the urgency rule (rule 2a a, which counts it only for a live
    main session; ADR-1148 section 7), one statement for all of them on the partial index of the open hold - read only
    while the switch `urgency_quota_pause` is on: switched off the rule is not asked at all. The statement is sent
    now and its answer read by the returned function (`read_inputs_all`)."""
    from agent_hub.urgency import rule  # noqa: PLC0415 - the urgency area derives tasks through this module
    from agent_hub.urgency import store as urgency  # noqa: PLC0415 - as above

    sessions = [main_id for main_id in main_ids if main_id is not None]
    if not sessions or not rule.enabled():
        return set
    return urgency.held_sessions_sent(connection, sessions)


def person_input(task: str) -> str:
    """The SQL of the hub's time of a task's newest input of a person, NULL without one (ADR-076 addendum 2026-12-14):
    the newer of its newest prompt event and the newest turn a person typed into the pane of one of its main sessions
    (`typed_prompt`, KONZEPT E-52); a turn the platform starts itself is none. `task` is the SQL of the task's ID. The
    one definition that the record (rule 3a) and the booking of a report (`agent_hub.tasks.completion`) read; each part
    reads a partial index (the prompts of `event`, `session_transition_typed`)."""
    from agent_hub.sessions.prompts import TYPED_TURN  # noqa: PLC0415 - the sessions area refreshes this record

    return (
        "GREATEST((SELECT max(e.received_at) FROM hub.event e JOIN hub.task p ON p.id = e.task_id"
        f" AND p.wg_id = e.scope_id WHERE e.task_id = {task} AND e.kind = 'prompt'),"
        " (SELECT max(x.received_at) FROM hub.session y JOIN hub.session_transition x ON x.session_id = y.id"
        f" AND x.state = 'working' AND x.reason = '{TYPED_TURN}' WHERE y.task_id = {task} AND y.depth = 0))"
    )


_INPUTS_ALL = (
    "SELECT k.task, x.* FROM unnest(%(tasks)s::uuid[]) AS k(task) CROSS JOIN LATERAL ("
    + _INPUTS.replace("%(task)s", "k.task")
    + ") x"
)
"""`_INPUTS` of several tasks at once (`read_inputs_all`), each row after its task's ID; `{person}`, `{untaken}` and
`{closes}` as in `_INPUTS` (`_inputs_query`)."""
_LAST_TURNS = (
    "SELECT k.n, x.id, x.type, x.state, x.error_code"
    " FROM unnest(%(sessions)s::uuid[], %(turns)s::timestamptz[], %(prompts)s::timestamptz[]) WITH ORDINALITY"
    " AS k(session, turn, prompt, n) CROSS JOIN LATERAL ("
    + _LAST_TURN.replace("%(session)s", "k.session").replace("%(turn)s", "k.turn").replace("%(prompt)s", "k.prompt")
    + ") x"
)
"""`_LAST_TURN` of several main sessions at once (`read_inputs_all`), each with its position (from 1)."""
_ASKED_ALL = (
    "SELECT k.n, x.id, x.type, x.state, x.error_code FROM unnest(%(tasks)s::uuid[], %(persons)s::timestamptz[],"
    " %(sinces)s::timestamptz[], %(shown)s::uuid[], %(working)s::uuid[], %(turns)s::timestamptz[]) WITH ORDINALITY"
    " AS k(task, person, since, shown, working, turn, n) CROSS JOIN LATERAL ("
    + _ASKED.replace("%(task)s", "k.task")
    .replace("%(person)s", "k.person")
    .replace("%(since)s", "k.since")
    .replace("%(shown)s", "k.shown")
    .replace("%(working)s", "k.working")
    .replace("%(turn)s", "k.turn")
    + ") x"
)
"""`_ASKED` of several tasks at once (`read_inputs_all`), each with its position (from 1)."""


def _ids(task_ids: Sequence[UUID | str]) -> list[UUID]:
    """The task IDs as UUIDs, for an array parameter."""
    return [UUID(str(task_id)) for task_id in task_ids]


def _inputs_query(task_ids: Sequence[UUID], now: datetime) -> tuple[str, dict[str, Any]]:
    """The first query of `read_inputs_all` (`_INPUTS_ALL`) with its parameters."""
    from agent_hub.sessions.prompts import untaken_sql  # noqa: PLC0415 - the sessions area refreshes this record
    from agent_hub.tasks.completion import closes_sql  # noqa: PLC0415 - so does the booking of a finished task

    query = _INPUTS_ALL.format(person=person_input("t.id"), untaken=untaken_sql(), closes=closes_sql())
    return query, {"tasks": list(task_ids), "now": now}


def rehearse(connection: Connection, unknown: UUID, now: datetime) -> None:
    """The inputs' query of a refresh planned ahead for a task nobody has (`agent_hub.operations.rehearsal`); not the
    queries after it, whose parameter types follow the values of the tasks' rows."""
    connection.execute(*_inputs_query([unknown], now)).fetchall()


def read_inputs_all(
    connection: Connection,
    task_ids: Sequence[UUID],
    now: datetime,
    *,
    rows: Sequence[tuple[Any, ...]] | None = None,
    pull_known: Mapping[UUID, str] | None = None,
) -> dict[UUID, Read]:
    """The inputs of the derivation of known tasks (at least one, each with its task row), by task: each query once
    for all of them (ADR-1191). The queries that follow the first one need only its rows: they go out together and
    are read after the last one is sent, so in a pipeline (`agent_hub.tasks.completion.report`) they cost one wait
    instead of up to five. `rows`: the answer of the first query (`_inputs_query`) for these tasks that the caller read
    already (`refresh_all`, sent with the lock of the records). `pull_known`: what a read of every link of a task just
    found its pull requests lack (`agent_hub.attention.pulls.lacks_sent`, `known`)."""
    ordered = list(task_ids)
    found_rows = connection.execute(*_inputs_query(ordered, now)).fetchall() if rows is None else rows
    rows_by_task = {cast(UUID, row[0]): tuple(row[1:]) for row in found_rows}
    turns = [task_id for task_id in ordered if rows_by_task[task_id][10] is not None]
    last_turns: dict[UUID, list[Operation]] = {task_id: [] for task_id in ordered}
    turns_sent = None
    if turns:
        turns_sent = connection.execute(
            _LAST_TURNS,
            {
                "sessions": [rows_by_task[task_id][3] for task_id in turns],
                "turns": [rows_by_task[task_id][10] for task_id in turns],
                "prompts": [rows_by_task[task_id][11] or _NO_PROMPT for task_id in turns],
                "succeeded": SUCCEEDED,
                "refused": sorted(REFUSED_STATES),
                "codes": list(BLOCKING_CODES),
            },
        )
    held_sent = _held(connection, [rows_by_task[task_id][3] for task_id in ordered])
    asked_sent = connection.execute(
        _ASKED_ALL,
        {
            "tasks": ordered,
            "persons": [rows_by_task[task_id][22] or _NO_PROMPT for task_id in ordered],
            "sinces": [rows_by_task[task_id][23] or _NO_PROMPT for task_id in ordered],
            "shown": [rows_by_task[task_id][24] for task_id in ordered],
            "working": [
                rows_by_task[task_id][3] if rows_by_task[task_id][4] == WORKING else None for task_id in ordered
            ],
            "turns": [rows_by_task[task_id][10] for task_id in ordered],
        },
    )
    untold_sent = _conflicts_untold(
        connection, [task_id for task_id in ordered if rows_by_task[task_id][0] == "idle"], now
    )
    pulls_sent = pulls.lacks_sent(
        connection,
        [task_id for task_id in ordered if rows_by_task[task_id][0] == "idle" and rows_by_task[task_id][19]],
        now,
        known=pull_known,
    )
    # every statement is sent: their answers are read in the order they went out
    for row in [] if turns_sent is None else turns_sent.fetchall():
        last_turns[turns[int(row[0]) - 1]].append(Operation(*row[1:]))
    held = held_sent()
    asked = {ordered[int(row[0]) - 1]: Operation(*row[1:]) for row in asked_sent.fetchall()}
    untold = untold_sent()
    lacks = pulls_sent()
    # the credit of the organizations that need it, read once for all of them (`credit.exhausted_orgs`)
    asking = {
        task_id: str(rows_by_task[task_id][9])
        for task_id in ordered
        if _credit_counts(rows_by_task[task_id], held=rows_by_task[task_id][3] in held)
    }
    exhausted = credit.exhausted_orgs(connection, sorted(set(asking.values())), now) if asking else {}
    return {
        task_id: _read(
            rows_by_task[task_id],
            now,
            credit_exhausted=task_id in asking and exhausted[asking[task_id]],
            last_turn=tuple(last_turns[task_id]),
            asked=asked.get(task_id),
            untold=task_id in untold,
            pull=lacks.get(task_id),
            held=rows_by_task[task_id][3] in held,
        )
        for task_id in ordered
    }


_CLOSED_INPUTS = (
    "SELECT t.id, t.state, t.state_reason, t.state_at, count(s.id) FILTER (WHERE s.depth > 0),"
    " count(s.id) FILTER (WHERE s.depth > 0 AND s.state NOT IN ('stopped', 'failed'))"
    " FROM hub.task t LEFT JOIN hub.session s ON s.task_id = t.id WHERE t.id = ANY(%b::uuid[]) GROUP BY t.id"
)
"""Of each task what the record of a closed one needs: its state, its last state change and the counters of its
subagents, counted as `_INPUTS` counts them."""


def read_closed_all(
    connection: Connection,
    task_ids: Sequence[UUID],
    now: datetime,
    *,
    rows: Sequence[tuple[Any, ...]] | None = None,
) -> dict[UUID, Read]:
    """`read_inputs_all` of tasks the caller closed: the record of a closed task is `done/closed` whatever else the
    inputs hold (`derive`, rule 1), so only the state and the counters of its subagents are read, in one statement
    (ADR-1191: a page that completes 50 tasks refreshes their records once more after the close). A task that is not
    closed after all is read in full (`read_inputs_all`). `rows`: the answer of `_CLOSED_INPUTS` for these tasks (or
    more) that the caller read already (`refresh_all`, sent with the lock of the records)."""
    wanted = set(task_ids)
    answered = connection.execute(_CLOSED_INPUTS, (list(task_ids),)).fetchall() if rows is None else rows
    found = {cast(UUID, row[0]): tuple(row[1:]) for row in answered if row[0] in wanted}
    reads = {
        task_id: Read(Inputs(task_state=state, task_reason=reason), int(total), int(active), state_at)
        for task_id, (state, reason, state_at, total, active) in found.items()
        if state == CLOSED
    }
    rest = [task_id for task_id in task_ids if task_id not in reads]
    return {**reads, **(read_inputs_all(connection, rest, now) if rest else {})}


def _read(
    row: tuple[Any, ...],
    now: datetime,
    *,
    credit_exhausted: bool,
    last_turn: tuple[Operation, ...],
    asked: Operation | None,
    untold: bool,
    pull: str | None,
    held: bool,
) -> Read:
    """The `Read` of one task from its `_INPUTS` row and what `read_inputs_all` found for it."""
    state, reason, state_at, main_id, main_state, main_reason, wait_until, dfx_choice, consent = row[:9]
    _turn, _prompt, main_working, subagent_working, total, active, running, device, assigned_to = row[10:19]
    github_wait, retry_until = row[20:22]
    pulls_unfinished, order_waits, step_of, created_at, ended_early, end_unchecked, result_unread, unsaved = row[25:33]
    wake_undelivered, wake_since, main_silent, missing_since, instruction_until, unheard_since = row[33:39]
    turn_runs, session_silent, machine_runs, operation_silent, prompt_waits, closes, run_untold = row[40:47]
    test_waits, subagent_starts = row[47:49]
    # a wake that comes (ADR-4685) or may still come for an unread result (ADR-4681) needs the main session's device
    woken = state == "idle" and (wake_since is not None or bool(result_unread))
    silences = [session_silent, operation_silent, main_silent if prompt_waits or woken else None]
    inputs = Inputs(
        task_state=state,
        task_reason=reason,
        main_id=main_id,
        main_state=main_state,
        main_reason=main_reason,
        last_turn=last_turn,
        asked=asked,
        device_assigned=bool(device),
        operation_running=bool(running),
        main_working=bool(main_working),
        subagent_working=bool(subagent_working),
        main_wait_until=wait_until,
        main_order_waits=bool(order_waits),
        main_dfx_choice=bool(dfx_choice),
        model_consent=bool(consent),
        credit_exhausted=credit_exhausted,
        main_held=held,
        assigned_to=assigned_to,
        step_of=step_of,
        # a time that passed is no wait: a runner restarted during a reported wait never sends its end (review of
        # HOT-52 stage 3b), and the operation is checked again at that time anyway
        github_wait_until=github_wait if github_wait is not None and github_wait > now else None,
        # the query keeps only a time that has not passed, or that the turn is starting at (`retry_until_sql`)
        retry_until=retry_until or continuation_expected(state, reason, state_at, now, subagent_login=bool(row[39])),
        pull=pull,
        conflict_untold=state == "idle" and untold,
        pulls_unfinished=bool(pulls_unfinished),
        access_missing_since=missing_since,
        instruction_until=instruction_until,
        pulls_unheard=unheard_since,
        ended_early=bool(ended_early),
        end_unchecked=bool(end_unchecked),
        result_unread=bool(result_unread),
        unsaved=unsaved,
        wake_undelivered=bool(wake_undelivered),
        wake_since=wake_since,
        main_device_away=main_silent is not None,
        # of an idle task `pulls` was read: None says that every linked pull request is known as merged or closed
        pull_open=bool(row[19]) and (state != "idle" or pull is not None),
        turn_runs=bool(turn_runs),
        machine_runs=bool(machine_runs),
        silent_since=min((at for at in silences if at is not None), default=None),
        prompt_waits=bool(prompt_waits),
        closes=bool(closes),
        run_untold=bool(run_untold),
        test_waits=bool(test_waits),
        subagent_starts=bool(subagent_starts),
    )
    if pull in NO_AGENT_STEP:  # no agent has the next step any more; an escalation of the supervision stays
        inputs = replace(inputs, pulls_unfinished=pulls_unfinished not in (None, LIMIT), pulls_unheard=None)
    return Read(inputs, int(total), int(active), state_at, None if step_of is None else created_at)


def _conflicts_untold(connection: Connection, task_ids: list[UUID], now: datetime) -> Callable[[], set[UUID]]:
    """The tasks of which a link they watch is in a stored conflict that no session was told of past the bound (rule
    6; ADR-608 amendment of 2026-12-12) - read only for idle tasks, the only state rule 6 decides. The statement is
    sent now and its answer read by the returned function (`read_inputs_all`)."""
    if not task_ids:
        return set
    from agent_hub.contexts import watch  # noqa: PLC0415 - the contexts area refreshes this record

    return watch.tasks_untold_sent(connection, task_ids, now=now)


def _lock(
    connection: Connection, task_ids: list[UUID], now: datetime, *, then: tuple[str, Any]
) -> tuple[dict[UUID, tuple[Stored, bool]], list[tuple[Any, ...]]]:
    """The tasks' attention rows held `FOR UPDATE` (in the order of their task IDs) and whether this call inserted
    each; an unknown task is left out. A captured task without a session gets its record too (`done/unstarted`: no
    agent works on it, ADR-107 section 6, HOT-53). The insert and the locking read go out together and are read after
    both are sent: the server runs them in that order, so the read sees the inserted rows, and in the pipeline of a
    request (`agent_hub.tasks.completion.report`) they cost one wait instead of two (ADR-1191). `then`: a query of
    the tasks with its parameters, sent right after the locking read, so the server runs it with the rows locked; its
    answer comes second."""
    wait_audit_lock(connection)
    inserting = connection.execute(
        "INSERT INTO hub.task_attention (task_id, org_id, wg_id, owner_id, category, reason, since, seq,"
        " subagents_total, subagents_active, updated_at)"
        " SELECT t.id, t.org_id, t.wg_id, t.owner_id, 'working', 'queued', t.state_at, 1, 0, 0, %s FROM hub.task t"
        " WHERE t.id = ANY(%b::uuid[]) ORDER BY t.id ON CONFLICT (task_id) DO NOTHING RETURNING task_id",
        (now, task_ids),
    )
    locking = connection.execute(
        f"SELECT task_id, {_STORED} FROM hub.task_attention WHERE task_id = ANY(%b::uuid[]) ORDER BY task_id"
        " FOR UPDATE",
        (task_ids,),
    )
    following = connection.execute(*then)
    new = {cast(UUID, row[0]) for row in inserting.fetchall()}
    found = locking.fetchall()
    rows = following.fetchall()
    return {cast(UUID, row[0]): (Stored(*row[1:]), row[0] in new) for row in found}, rows


def _next(current: Stored, new: bool, derived: Attention, read: Read, now: datetime) -> Stored:
    """The record to store (module docstring, step 3)."""
    next_step = hub_next(read.inputs, derived)
    seq, since = _began(current, new, derived, read, now, next_step=next_step)
    stands_since, cause_since = _stands(current, new, derived, read, now, since=since)
    return Stored(
        current.org_id,
        current.wg_id,
        current.owner_id,
        derived.category,
        derived.reason,
        derived.ref_kind,
        derived.ref_id,
        since,
        seq,
        read.subagents_total,
        read.subagents_active,
        derived.wait_until,
        derived.need,
        next_step,
        stands_since,
        cause_since,
    )


def _phase(current: Stored, read: Read, now: datetime, next_step: str | None) -> datetime:
    """When a phase begins whose beginning no transition of the task tells: now, and for a task nobody knows more of the
    time its device went silent, never before the phase it ends."""
    silent = read.inputs.silent_since
    return max(silent, current.since) if next_step == HUB_UNKNOWN and silent is not None else now


def _stands(
    current: Stored, new: bool, derived: Attention, read: Read, now: datetime, *, since: datetime
) -> tuple[datetime | None, datetime | None]:
    """`stands_since` and `cause_since` of the record to store (module docstring, step 3)."""
    if read.inputs.works or read.inputs.run_untold or (derived.category, derived.reason) == (DONE, CLOSED):
        return None, None
    if current.stands_since is None:
        was_closed = (current.category, current.reason) == (DONE, CLOSED)
        if new or (current.hub_next is None and not was_closed):
            began = since  # nothing tells what worked before: the record's own beginning is the best known
        else:
            # something worked, or the task was closed, until now, whatever older time the record names (the stop of a
            # turn a test outlasted, the capture of a step); only a silence no pass has seen yet began before
            silent = read.inputs.silent_since
            began = now if silent is None or now - silent > UNSEEN_SILENCE else max(silent, current.since)
        return began, began
    same = (current.reason in UNNAMED_REASONS) == (derived.reason in UNNAMED_REASONS)
    return current.stands_since, current.cause_since if same else now


def _waits(current: Stored, derived: Attention, next_step: str | None) -> bool:
    """Whether another reason begins or ends a wait that ends by itself, or one nobody knows the end of: such a wait
    begins with its own reason, and what follows it with its end (KONZEPT E-106)."""
    if derived.reason == current.reason:
        return False
    return next_step in SELF_ENDING or current.hub_next in SELF_ENDING


def _began(
    current: Stored, new: bool, derived: Attention, read: Read, now: datetime, *, next_step: str | None
) -> tuple[int, datetime]:
    """`seq` and `since` of the record to store (module docstring, step 3)."""
    record, before = (derived.category, derived.reason), (current.category, current.reason)
    step = derived.category in OCCASIONS and read.captured_at is not None
    captured = cast(datetime, read.captured_at)  # of an open step, also one that was closed and opened again
    named = read.state_at if derived.since is None else derived.since
    stopped = derived.since is not None or record in (MODEL_REFUSED, MODEL_RETRY)
    if new:
        seq, since = 1, captured if step else named
    elif stopped and record != before:
        # the stop began when the hub received it (the task's `state_at`, ADR-4581), not when the wait for the runner's
        # continuation began or ended or the task came back to it after a pause; a missing access with its first order
        seq, since = current.seq + 1, captured if step else named
    elif stopped and not step:
        # the same record for another stop: the one that held before ended and an older one still holds
        seq, since = current.seq, named
    elif derived.reason != IDLE and record in RESTING:
        # the beginning is the end of the turn, not the pass that looked (E-106); never of an open step (rule 1a)
        entered = record != before or derived.ref_id != current.ref_id
        seq, since = current.seq + int(entered), read.state_at
    elif record == PULLS_UNHEARD and not step:
        # the silence began before the hub could tell it from a slow answer (ADR-1517 section 10)
        same = record == before and derived.ref_id == current.ref_id
        seq, since = current.seq if same else current.seq + 1, read.inputs.pulls_unheard or now
    elif record in WAKES and read.inputs.wake_since is not None:
        # the wait for the agent's wake began with the end of the step it waited for (ADR-4685, KONZEPT E-106)
        seq, since = current.seq + int(record != before), read.inputs.wake_since
    elif derived.category != current.category:
        seq, since = current.seq + 1, captured if step else now
    elif derived.category == DONE and derived.reason != current.reason:
        # `done/idle` becomes `done/closed` (or back): "Finished today" counts the close, by whoever booked it (HOT-53)
        seq, since = current.seq, now
    elif derived.category == WORKING and (
        current.hub_next not in (None, next_step) or _waits(current, derived, next_step)
    ):
        # the wait names its own beginning, and the work after it is not counted from before it (KONZEPT E-106)
        seq, since = current.seq, _phase(current, read, now, next_step)
    elif derived.category in OCCASIONS and (
        (derived.reason, derived.ref_kind, derived.ref_id) != (current.reason, current.ref_kind, current.ref_id)
        or derived.need not in (None, current.need)
    ):
        # another reason begins with itself, another object of the same reason keeps its time (ADR-4783), and so does a
        # wake the hub gave up: the end of the step (ADR-4685)
        given_up = record == WAKE_UNDELIVERED and before in WAKES
        begins = derived.reason != current.reason and not given_up
        seq, since = current.seq + 1, (captured if step else now) if begins else current.since
    else:
        seq, since = current.seq, current.since
    return seq, since


def _occasions(current: Stored, stored: Stored, new: bool) -> list[str]:
    """The reasons of the occasions that start with the record `stored` (module docstring, step 4): its own when it
    entered it or its ref changed, and the need of an agent on an open step when that starts. None for an end the hub
    cannot prove, and none for a wait that ends by itself (`derive.QUIET_WAITS`): `blocked/wake_undelivered` and
    `needs_decision/model_refused` tell the people when it does not."""
    if stored.category not in OCCASIONS or stored.reason in UNPROVEN:
        return []
    if (stored.category, stored.reason) in QUIET_WAITS:
        return []
    own = (stored.category, stored.reason, stored.ref_kind, stored.ref_id)
    entered = new or own != (current.category, current.reason, current.ref_kind, current.ref_id)
    started = [] if stored.need is None or stored.need == current.need else [stored.need]
    return [stored.reason, *started] if entered else started


def row_json(connection: Connection, task_id: UUID | str) -> dict[str, Any] | None:
    """The `attention_row` of a task (API form), None without a record."""
    row = connection.execute(
        f"SELECT {ROW_COLUMNS} FROM hub.task_attention a WHERE a.task_id = %s", (task_id,)
    ).fetchone()
    return None if row is None else attention_json(row)


def with_attention(connection: Connection, tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Task rows (API form) each with its `attention` (the `attention_row`, null without a record) - one read for the
    page, so a list shows the hub's state of every row it lists."""
    ids = [task["task_id"] for task in tasks]
    found = connection.execute(
        f"SELECT {ROW_COLUMNS} FROM hub.task_attention a WHERE a.task_id = ANY(%b::uuid[])", (ids,)
    ).fetchall()
    records = {str(row[0]): attention_json(row) for row in found}
    return [{**task, "attention": records.get(task["task_id"])} for task in tasks]


def attention_json(row: tuple[Any, ...]) -> dict[str, Any]:
    """A raw row in the order of `ROW_COLUMNS` as the `attention_row` (`wait_until` for a quota reason, null when its
    time is unknown, and for every other record that stores a time, also one of a reason added later) with what
    the clients show of it, derived on every read (`agent_hub.attention.derive`): the state word and its "since" kind,
    the overview and the situation of an open task, the next step and the person the record waits for. Nothing of that
    is stored, so a record written by an older release reads with the same values. What the hub does next (`hub_next`)
    and since when the task stands still (`stands_since`, ADR-4783) are stored; an open task whose record an older
    release wrote says `unknown` and null until it is derived again."""
    (owner,) = row[len(ROW_FIELDS) :]
    found = {name: as_json(value) for name, value in zip(ROW_FIELDS, row[: len(ROW_FIELDS)], strict=True)}
    if found["wait_until"] is None and found["reason"] not in QUOTA_REASONS:
        del found["wait_until"]
    closed = (found["category"], found["reason"]) == (DONE, CLOSED)  # also one an older release closed
    step = None if closed else found["hub_next"] or HUB_UNKNOWN
    return {
        **found,
        "hub_next": step,
        "stands_since": None if closed else found["stands_since"],
        **served(found["category"], found["reason"], owner=owner, ref_id=found["ref_id"]),
    }


def announce(connection: Connection, task_id: UUID | str, now: datetime, effects: Effects) -> None:
    """Send the task's record again after a change of the task that `refresh` does not compare (its chosen device, which
    the served record no longer depends on, rule E-78): `updated_at` grows, so a client that keeps the newest record
    takes it with the task. The audit lock comes first, as in `refresh` (module docstring, step 1)."""
    wait_audit_lock(connection)
    found = connection.execute(
        "UPDATE hub.task_attention SET updated_at = GREATEST(%s, updated_at + interval '1 microsecond')"
        " WHERE task_id = %s RETURNING org_id, wg_id",
        (now, task_id),
    ).fetchone()
    if found is not None:
        effects.org_frame(found[0], FRAME, row_json(connection, task_id) or {}, wg_id=found[1])


def refresh(
    connection: Connection,
    task_id: UUID | str,
    now: datetime,
    effects: Effects,
    *,
    pull_known: Mapping[UUID, str] | None = None,
) -> bool:
    """Derive and store the record of a task in the caller's transaction (module docstring); whether it changed
    (`refresh_all` of the one task)."""
    return bool(refresh_all(connection, [task_id], now, effects, pull_known=pull_known))


def moved(
    connection: Connection, task_ids: Sequence[UUID], now: datetime, *, pull_known: Mapping[UUID, str] | None = None
) -> list[UUID]:
    """The tasks of `task_ids` whose record `refresh_all` would change or make, read without any lock (ADR-4716
    section 7), by ID. The answer is a look, not the decision: `refresh_all` derives everything again under the
    locks."""
    ids = sorted(set(task_ids))
    if not ids:
        return []
    stored = {
        cast(UUID, row[0]): Stored(*row[1:])
        for row in connection.execute(
            f"SELECT task_id, {_STORED} FROM hub.task_attention WHERE task_id = ANY(%b::uuid[])", (ids,)
        ).fetchall()
    }
    inputs = [row for row in connection.execute(*_inputs_query(ids, now)).fetchall() if row[0] in stored]
    reads = read_inputs_all(connection, sorted(stored), now, rows=inputs, pull_known=pull_known) if stored else {}
    return [
        task_id
        for task_id in ids
        if task_id not in stored
        or _next(stored[task_id], False, derive(reads[task_id].inputs), reads[task_id], now) != stored[task_id]
    ]


_WRITE_ALL = (
    "UPDATE hub.task_attention a SET category = k.category, reason = k.reason, ref_kind = k.ref_kind,"
    " ref_id = k.ref_id, since = k.since, seq = k.seq, subagents_total = k.subagents_total,"
    " subagents_active = k.subagents_active, wait_until = k.wait_until, need = k.need,"
    " hub_next = k.hub_next, stands_since = k.stands_since, cause_since = k.cause_since,"
    " updated_at = GREATEST(%s, a.updated_at + interval '1 microsecond')"
    " FROM unnest(%b::uuid[], %b::text[], %b::text[], %b::text[], %b::uuid[], %b::timestamptz[], %b::int[], %b::int[],"
    " %b::int[], %b::timestamptz[], %b::text[], %b::text[], %b::timestamptz[], %b::timestamptz[])"
    " AS k(task_id, category, reason, ref_kind, ref_id, since, seq, subagents_total, subagents_active, wait_until,"
    " need, hub_next, stands_since, cause_since) WHERE a.task_id = k.task_id RETURNING " + ROW_COLUMNS
)
"""The changed records of `refresh_all`, in one statement that answers them as stored (`ROW_COLUMNS`): no second
statement reads them back (ADR-1191)."""


def refresh_all(
    connection: Connection,
    task_ids: Sequence[UUID | str],
    now: datetime,
    effects: Effects,
    *,
    closed: bool = False,
    pull_known: Mapping[UUID, str] | None = None,
) -> set[UUID]:
    """Derive and store the records of tasks in the caller's transaction (module docstring), each step once for all of
    them (ADR-1191): the rows locked in the order of their task IDs, the inputs read, the changed records written and
    read back together; the frames and signals in the order of the task IDs. The tasks whose record changed.
    `closed`: the caller closed the tasks in this transaction (`agent_hub.tasks.completion`), so their inputs are read
    as `read_closed_all` reads them. `pull_known`: as `read_inputs_all` takes it."""
    ids = sorted(set(_ids(task_ids)))
    # the inputs of the derivation - of a closed task `_CLOSED_INPUTS` - are read with the lock of the records, in the
    # same wait
    then = (_CLOSED_INPUTS, (ids,)) if closed else _inputs_query(ids, now)
    locked, inputs = _lock(connection, ids, now, then=then) if ids else ({}, [])
    if not locked:  # no task, or only unknown ones
        return set()
    if closed:
        reads = read_closed_all(connection, list(locked), now, rows=inputs)
    else:
        reads = read_inputs_all(connection, list(locked), now, rows=inputs, pull_known=pull_known)
    changed: dict[UUID, tuple[Stored, Stored, bool, Read]] = {}
    for task_id, (current, new) in locked.items():
        read = reads[task_id]  # known: the attention row was inserted from the task row
        stored = _next(current, new, derive(read.inputs), read, now)
        if stored != current or new:
            changed[task_id] = (current, stored, new, read)
    if not changed:
        return set()
    written = [(task_id, entry[1]) for task_id, entry in changed.items()]
    columns = (
        "category",
        "reason",
        "ref_kind",
        "ref_id",
        "since",
        "seq",
        "subagents_total",
        "subagents_active",
        "wait_until",
        "need",
        "hub_next",
        "stands_since",
        "cause_since",
    )
    found = connection.execute(
        _WRITE_ALL,
        (
            now,
            [task_id for task_id, _stored in written],
            *([getattr(stored, name) for _task_id, stored in written] for name in columns),
        ),
    ).fetchall()
    records = {cast(UUID, row[0]): attention_json(row) for row in found}
    woken: list[tuple[UUID, str]] = []
    for task_id, (current, stored, new, read) in changed.items():
        effects.org_frame(stored.org_id, FRAME, records.get(task_id) or {}, wg_id=stored.wg_id)
        timed = stored.reason in (GITHUB_WAIT[1], MODEL_RETRY[1])
        if timed and stored.wait_until is not None and stored.wait_until != current.wait_until:
            effects.signal(TIMED)
        # A row created late for an older task (before the backfill reached it) describes a known state: no signal.
        fresh = not new or stored.since >= now
        event = events.kind_of(stored.category, stored.reason)
        before = None if new else events.kind_of(current.category, current.reason)
        again = stored.seq != current.seq and not {stored.reason, current.reason} & set(UNPROVEN)
        if event is not None and fresh and (again or event != before):
            woken.append((task_id, event))
        for reason in _occasions(current, stored, new) if fresh else []:
            effects.signal(
                SIGNAL,
                task_id=task_id,
                org_id=stored.org_id,
                wg_id=stored.wg_id,
                owner_id=stored.owner_id,
                category=stored.category,
                reason=reason,
                seq=stored.seq,
                task_state=read.inputs.task_state,
            )
    events.record(connection, woken, now)
    return set(changed)
