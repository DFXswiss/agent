"""The cases of the early-stop check and their decision (pull request #2194, the owner's order of 2026-12-23).

A case is the report of a main session's guest that the final text of a turn matched the hub's rule
(`session.stopped_early {rule, cause, at}`, `found`, stored by `record`): the session ended its turn with a question in
plain text, an announced next step or work it names as still open, while the last instruction of a person asked for
more than an answer, a plan or a stop (`agent_guest.early_stop`). The hub decides it from its own state only - the text
never reaches it - in one transaction per case (`decide`, the job `earlystop.decide`); a case is decided once
(`hub.early_stop_event`, the unique index `early_stop_event_decided`). The case is bound to the `idle` transition of
exactly the turn end it reports: the report names that transition's device time (`at`, the runner enqueues the
transition first in the same transaction), and a report whose turn end the hub does not hold among the session's
newest transitions, or whose time two `idle` transitions of the session share, is stored as no case (#2310: the time
is unique only to the device's millisecond, so an ambiguous match fails closed; #2335: over all of the session's
`idle` transitions, not only the newest). The case keeps the runner's number of the reported turn
(`turn`, `Report.turn`), which its continuation carries back: the device hands it only while that turn is still the
session's newest (`agent_hub.notices.early_stop`). A turn end has one case at most (the unique index
`early_stop_event_turn`), so a report sent again stores nothing; the rule's version must be one the hub wrote
(`agent_hub.earlystop.rule`, `agent_hub.earlystop.outbox`). Every comparison of turns is by that transition's `seq`
(Review 2 at 60f3a92: a delayed or repeated report bound to the newest turn end attached to a later, correctly finished
turn).

1. **Still the session's turn end, of a session that works a task through**: the task is open, the session is its newest
   main session, rests at the end of its turn (`idle`) and has no `working` transition after the reported turn's end;
   else `final` `task_closed`, `superseded` (also every subagent: it reports to its main agent) or `newer_turn` (a
   person's prompt or a wake came first). A session that no longer runs on the device that reported the case (a
   failover, a move) is `final` `superseded` as well: only the reporting device's runner is known to carry this change
   (`agent_hub.notices.early_stop`). A session of a hosted orchestrator (`orchestrator`), of a process analysis
   (`analysis`) or of a task with the working mode `monitor` on (`monitor`) is never continued: each has its own
   rules of when it rests. A task whose mode answers no turn end (the coordinator mode, `answer_turn_end` false of
   `agent_hub.coordinator.turns`, read as the moved-target check reads it) is `final` `unanswered` when the hub gave it
   a job after the reported turn ended, whose own turn is about to begin, or when no person ever instructed the session
   (`handed_job`): counted and audited, and that job or the mode's next one continues the session. A job the hub gave
   before, also one whose delivery is reported only after its own turn ended, finishes no instruction of a person: what
   it named beside is still open, so the case goes on as for every task (ADR-1417 addendum "An early stop no job
   continues"), and a job that still runs in a subagent or an operation is a legitimate wait (step 3).
2. **Not paused or stopped**: a session that is `suspended`, held by urgency (`hub.urgency_hold` open) or whose turn
   ended with a reason (a credit, budget or quota pause, a cut of the device: the guest's `Stop` ends a turn without
   one, and a stop by the model provider, ADR-4581, counts as none) is `final` `paused`; a session a person stopped
   or whose last turn a person interrupted (`agent_hub.sessions.failover.held`) is `final` `stopped`.
3. **No legitimate reason to stop** (`legitimate`): the legitimate reasons of the moved-target check
   (`agent_hub.movedtarget.store.legitimate`: a `task.complete` or `review.verdict` of the task that succeeded since
   the turn began, a `test.run` of the task that has not ended, a subagent of the task at work) and an operation of the
   session that has not ended (`OPEN_STATES`: an operation that answered `pending` and wakes the session when it ends,
   checks it waits for with `wait_seconds`); else `final` `legitimate`. Waiting for a person is none (ADR-2911 as
   amended by #3282): neither a question nor an open step recorded before that rule holds a session.
4. **The bound** (`MAX_CONTINUATIONS` per instruction of a person, as the hub's supervision wakes a task at most
   `agent_hub.supervision.rules.MAX_WAKES` times under one input of a person): the continuations the hub ordered for the
   session since the last instruction of a person (its newest `working` transition before the turn's end without a
   reason - a delivered prompt of a person, `agent_hub.sessions.prompts` - or with the reason `typed_prompt`, text a
   person typed into the session's pane, `TYPED_TURN`, Review 2 at 60f3a92); only a new instruction of a person starts
   the count anew. The queue's count of delivered prompts is
   not changed by it. A session without such an instruction is `final` `no_person`. At the bound `final` `limit` with
   the count. After a continuation, a turn that started
   no operation of the session since the continuation was ordered changed nothing the hub can see, and the next
   early stop is `final` `no_progress` (as the supervision's `no_progress`): the session rests and a person sees it.
5. **The continuation**: else `ordered` with the count (`answers`), listed to the session's device by the notices of
   the kind `early_stop` (`agent_hub.notices.early_stop`); the device gets the hint `notice_now` after the commit.

Every decision is audited `session.early_stop {case_id, step, reason, answers}` on the session with the hub as actor
(`audit`; for `ordered` the reason is the cause), the delivery with the device as actor, so the people of the workgroup
see each case's outcome and the effect can be counted per reason.

While a case of a resting session may still be continued, the coordinator's machine orders its task no next job
(`pending`, read by `agent_hub.coordinator.store.continuing`), and a job ordered already or whatever the turn is not
listed to the device (the same read, by `agent_hub.notices.coordinator.listed`).

Every statement reads by an index - the case's session and task, the session's transitions from its newest backwards,
the session's operations from its newest backwards - and takes no row lock; the decision is one insert that the unique
index keeps single, with its audit row (ADR-1191). The job decides each case in a transaction of its own, under the
session's transaction lock (`SESSION_LOCK`), so two deciders of cases of one session count its continuations one after
the other and the bound holds for decisions at the same time. The lock is tried and never waited for (ADR-2194 point
17): while another decision of the session holds it, `decide` reads and writes nothing (`Decided.locked`), and the case
stays undecided: the job notes it and its next pass decides it first (`noted`, ADR-2194 point 18).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents.hosted_rows import ROWS as HOSTED_ROWS
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.coordinator import store as coordinator
from agent_hub.coordinator import turns
from agent_hub.crypto.ids import uuid7
from agent_hub.movedtarget import store as moved
from agent_hub.operations.types import HUMAN_TYPES
from agent_hub.sessions import failover, prompts
from agent_hub.sessions.derive import MODEL_STOP_REASONS
from agent_hub.supervision.rules import DELIVERY_BOUND, MAX_WAKES

Connection = psycopg.Connection[Any]
AUDIT = "session.early_stop"
"""The audit action of a decision and of a delivery (`audit`)."""
CAUSES = ("question", "announced", "open")
"""The kinds of an early stop the guest reports (`agent_guest.early_stop.CAUSES`)."""
MAX_CONTINUATIONS = MAX_WAKES
"""Continuations per instruction of a person (step 4): the bound of the supervision's wakes under one input of a
person, the same job - prompts of the platform that continue a task without a person in between."""
PENDING_MAX = DELIVERY_BOUND
"""How long after its report a case holds the coordinator's next job at most (`pending`): the delivery bound of the
supervision, after which a job may no longer hold the coordinator's machine silently either."""
SCAN_WINDOW = moved.SCAN_WINDOW
"""How far back the scan of a pass reads undecided cases, the moved-target check's window of the same job: a case is
decided by the first pass that sees it, unless another decision of its session holds the session's lock
(`SESSION_LOCK`); then the job notes it and its next pass decides it first, whatever its age (`noted`, ADR-2194 point
18). A case the job could not note - its note full, or a hub restarted since - is decided by a later scan inside the
window, or not at all once the window has passed it."""
OPEN_STATES = moved.TEST_OPEN
"""The states of an operation that has not ended (step 3), the moved-target check's states of the same question."""
OPEN_WINDOW = moved.TEST_WINDOW
"""How far back an operation that has not ended is read: the longest operation the platform runs (a `test.run`)."""
REFUSED = moved.REFUSED
"""Operations that count for no progress (step 4): refused, denied, duplicates, failed or expired."""
UNANSWERED_MODES = moved.UNANSWERED_MODES
"""The modes whose turn rules say no turn end of the task is answered (step 1)."""
MONITOR = "monitor"
"""The working mode of a monitor task (ADR-940): its check runs on the platform's schedule and wakes the session."""
FOUND, FINAL, ORDERED, DELIVERED = "found", "final", "ordered", "delivered"
UNANSWERED, BOUND_REACHED, NO_PROGRESS = "unanswered", "limit", "no_progress"
"""Reasons of a `final`: a mode answers no turn end (step 1), the bound is reached (`limit`, step 4), and a continuation
changed nothing (step 4)."""


@dataclass(frozen=True)
class Case:
    """A `found` row: the case's ID, its place, the rule and cause it was matched with, the turn end it is bound to
    (`turn_seq`, `turn_at`: the session's `idle` or `suspended` transition, `record`) and the device that reported it
    (`device_id`; None where a caller does not need it, as the delivery's `_ONE`)."""

    id: UUID
    org_id: UUID
    wg_id: UUID
    task_id: UUID
    session_id: UUID
    rule: int
    cause: str
    turn_at: datetime
    at: datetime
    turn_seq: int = 0
    device_id: UUID | None = None

    def as_moved_target(self) -> moved.Case:
        """The same case in the form of the moved-target check, whose legitimate reasons step 3 reads."""
        return moved.Case(
            self.id, self.org_id, self.wg_id, self.task_id, self.session_id, self.rule, self.turn_at, self.at,
            self.turn_seq,
        )  # fmt: skip


@dataclass(frozen=True)
class Decided:
    """What `decide` wrote: the event (None: another decider wrote first, or the session's lock was held), its reason,
    the device to hint, and whether another decision of the session held its lock (`locked`: nothing was read or
    written, the case stays undecided for a later pass)."""

    event: str | None
    reason: str | None = None
    device: UUID | None = None
    locked: bool = False


@dataclass(frozen=True)
class Report:
    """A guest's report of an early stop: the session's place, the rule's version, the cause, the device whose runner
    pushed it (the session runs there, `agent_hub.outbox.base.session_on_device`) and `turn_at`, the device time of the
    `idle` transition of the turn end it reports, which the runner enqueued before it (`record` binds the case to
    exactly that transition)."""

    org_id: UUID
    wg_id: UUID
    task_id: UUID
    session_id: UUID
    rule: int
    cause: str
    device_id: UUID
    turn_at: datetime
    turn: int | None = None
    """The number of the reported turn in the runner's count of the session's turns (#2310), None from a runner before
    it: kept with the case and listed with its continuation, so the device hands it only while that turn is still the
    session's newest (`agent_hub.notices.early_stop`)."""


_CASE_COLUMNS = (
    "f.id, f.org_id, f.wg_id, f.task_id, f.session_id, f.rule, f.cause, f.turn_at, f.at, f.turn_seq, f.device_id"
)
_IS_DECIDED = "EXISTS (SELECT 1 FROM hub.early_stop_event d WHERE d.case_id = f.id AND d.event IN ('final', 'ordered'))"
"""Whether the case `f` is decided, by the unique index `early_stop_event_decided`."""
_UNDECIDED = (
    f"SELECT {_CASE_COLUMNS}, {_IS_DECIDED} FROM (SELECT * FROM hub.early_stop_event c WHERE c.event = 'found'"
    " AND (c.at, c.id) > (%(after_at)s, %(after_id)s) ORDER BY c.at, c.id LIMIT %(page)s) f ORDER BY f.at, f.id"
)
"""One page of at most `SCAN_PAGE_LIMIT` cases after the cursor `(at, id)`, oldest first, each with whether it is
decided: the cursor is the only bound of the scan, as in `agent_hub.movedtarget.store._UNDECIDED`, so the partial index
`early_stop_event_found` is entered exactly there and read for one page."""
_NOTED = (
    f"SELECT {_CASE_COLUMNS} FROM hub.early_stop_event f WHERE f.id = ANY(%s::uuid[]) AND f.event = 'found'"
    f" AND NOT {_IS_DECIDED} ORDER BY f.at, f.id"
)
"""The cases the job noted as skipped (`noted`) that are still undecided, oldest first, by the primary key: at most the
job's bounded note (`agent_hub.earlystop.jobs.NOTED_MAX`), whatever their age (ADR-2194 point 18)."""
SCAN_PAGE_LIMIT = moved.SCAN_PAGE_LIMIT
"""The cases one page of the scan reads, the moved-target check's page of the same read."""
_NO_ID = UUID(int=0)
FIRST: tuple[datetime, UUID] = (datetime.min.replace(tzinfo=UTC), UUID(int=0))
"""The cursor before every case."""
_INSERT = (
    "INSERT INTO hub.early_stop_event (id, case_id, org_id, wg_id, task_id, session_id, event, rule, cause, turn_at,"
    " turn_seq, turn, reason, answers, device_id, at) VALUES (%(id)s, %(case)s, %(org)s, %(wg)s, %(task)s,"
    " %(session)s, %(event)s, %(rule)s, %(cause)s, %(turn_at)s, %(turn_seq)s, %(turn)s, %(reason)s, %(answers)s,"
    " %(device)s, %(at)s)"
)
_DECISION = _INSERT + " ON CONFLICT (case_id) WHERE event IN ('final', 'ordered') DO NOTHING RETURNING id"
_FOUND = _INSERT + " ON CONFLICT (session_id, turn_seq) WHERE event = 'found' DO NOTHING RETURNING id"
"""A case once per turn end of a session (the unique index `early_stop_event_turn`): a report sent again - a replay
under a new outbox sequence, a duplicate - stores nothing."""
TURN_SCAN_LIMIT = 64
"""The newest transitions of a session among which `_TURN_END` binds the reported turn end: a report is enqueued right
after its own transition, so a turn end further back is a report so late that newer turns ended since - nothing to
continue, and it is stored as no case."""
_TURN_END = (
    "SELECT t.seq, t.at, t.seq > COALESCE((SELECT n.seq FROM hub.session_transition n"
    " WHERE n.session_id = %(session)s ORDER BY n.seq DESC OFFSET %(scan)s LIMIT 1), 0)"
    " FROM hub.session_transition t WHERE t.session_id = %(session)s AND t.state = 'idle'"
    " AND t.at >= date_trunc('milliseconds', %(at)s::timestamptz)"
    " AND t.at < date_trunc('milliseconds', %(at)s::timestamptz) + interval '1 millisecond' LIMIT 2"
)
"""The reported turn end: the session's `idle` transitions of exactly the report's `turn_at` (the contract's
millisecond time) among all of the session's transitions, read by the partial index `session_transition_idle`
(`session_id`, `at`, `WHERE state = 'idle'`; hub migration `20261223213041_session_transition_idle`) - at most two,
for `record` binds the report only to a transition the time names alone - each with whether it lies among the
session's newest `TURN_SCAN_LIMIT` transitions (its `seq` above the one `TURN_SCAN_LIMIT` places back from the newest,
read backwards by the primary key). The runner stamps a page of journal records in one pass, so a fast turn's `idle`
can share its device millisecond with the one before (#2310, Review 2 of #2194 finding 3): the time then names no
transition, and the report stores no case (fail closed). The ambiguity is judged over every `idle` transition of the
session of that time, not only over the newest `TURN_SCAN_LIMIT`, so a transition just outside the window that shares
the time makes the report ambiguous too (#2335, Review 2 of #2310 finding 3): the transition carries no identity of
the runner the hub stores, so the report cannot name its transition otherwise."""
SESSION_LOCK = 742182194
"""The class of the transaction lock of one session's decisions (`pg_try_advisory_xact_lock(SESSION_LOCK,
hashtext(session_id))`, `decide`): two deciders of cases of the same session never count its continuations at once, so
the bound holds also for decisions that run at the same time. It is tried and never waited for
(`_TRY_SESSION_LOCK`)."""
_TRY_SESSION_LOCK = "SELECT pg_try_advisory_xact_lock(%s, hashtext(%s))"
"""The session's lock, tried and never waited for (ADR-2194 point 17), as the wakes try the task's prompt lock
(`agent_hub.autofix.wake._prompt_lock`, `agent_hub.openpulls.store`): it answers at once whether it is held now."""
_SESSION = (
    "SELECT s.state, s.device_id, s.depth, t.state, (SELECT n.id FROM hub.session n WHERE n.task_id = s.task_id"
    " AND n.depth = 0 ORDER BY n.created_at DESC, n.id DESC LIMIT 1), EXISTS (SELECT 1 FROM hub.task_mode m"
    " WHERE m.task_id = s.task_id AND m.mode = ANY(%s) AND m.state = 'on'"
    " AND NOT (m.mode = %s AND " + coordinator.normal_turns("m.task_id") + ")),"
    " EXISTS (SELECT 1 FROM hub.task_mode o WHERE o.task_id = s.task_id AND o.mode = %s AND o.state = 'on'),"
    f" EXISTS (SELECT 1 FROM {HOSTED_ROWS} h WHERE h.task_id = s.task_id), t.analysis IS NOT NULL,"
    " EXISTS (SELECT 1 FROM hub.urgency_hold u WHERE u.session_id = s.id AND u.released_at IS NULL)"
    " FROM hub.session s JOIN hub.task t ON t.id = s.task_id WHERE s.id = %s"
)
"""Step 1 and the hold of step 2 in one statement: the session, its task's state, the task's newest main session,
whether a mode on for the task answers no turn end (as `agent_hub.movedtarget.store._SESSION` reads it), whether the
mode `monitor` is on, whether the task is a hosted orchestrator's or a process analysis, and whether an urgency hold of
the session is open (`urgency_hold_open`)."""
_NEWEST_TURN = (
    "SELECT seq FROM hub.session_transition WHERE session_id = %s AND state = 'working' ORDER BY seq DESC LIMIT 1"
)
_TURN_REASON = "SELECT reason, received_at FROM hub.session_transition WHERE session_id = %s AND seq = %s"
"""The reason of the turn end the case is bound to (step 2) and the hub's time of it (`handed_job`; the primary key)."""
_TURN_START = (
    "SELECT received_at FROM hub.session_transition WHERE session_id = %s AND state = 'working' AND seq < %s"
    " ORDER BY seq DESC LIMIT 1"
)
"""The hub's time the reported turn began (step 3)."""
_PERSON_AT = (
    "SELECT received_at FROM hub.session_transition WHERE session_id = %s AND state = 'working'"
    " AND (reason IS NULL OR reason = %s) AND seq < %s ORDER BY seq DESC LIMIT 1"
)
"""The last instruction of a person before the turn's end, with the hub's time it was received: a delivered prompt of
a person (no reason, `agent_hub.sessions.prompts`) or text a person typed into the pane (`TYPED_TURN`). The start of
the count of step 4; read backwards by the primary key."""
TYPED_TURN = prompts.TYPED_TURN
"""The reason of a `working` transition that a person's typed text started (`agent_hub.sessions.prompts.TYPED_TURN`):
an instruction of a person for this check, which the queue's count of delivered prompts leaves out."""
_RUNNING = (
    "SELECT 1 FROM hub.operation WHERE session_id = %s AND created_at >= %s AND state = ANY(%s) AND type <> ALL(%s)"
    " ORDER BY created_at DESC, id DESC LIMIT 1"
)
"""An operation of the session that has not ended and turns to no person (step 3): the newest first, in the order of
the index `operation_session`, so the planner walks that index from the session's newest operation and stops at the
first match instead of scanning the table where it expects many matching rows (ADR-1191; the lesson of
`20261222232441_attention_inputs_open`)."""
_ORDERED = "SELECT count(*), max(at) FROM hub.early_stop_event WHERE session_id = %s AND event = 'ordered' AND at >= %s"
"""The continuations of the session since the last prompt of a person and when the newest was ordered (step 4; the
partial index `early_stop_event_session`)."""
_PROGRESS = (
    "SELECT 1 FROM hub.operation WHERE session_id = %s AND created_at > %s AND state <> ALL(%s)"
    " ORDER BY created_at DESC, id DESC LIMIT 1"
)
"""An operation the session started after the newest continuation (step 4), the newest first in the order of the index
`operation_session` (as `_RUNNING`): without the order the planner scanned `hub.operation` for a session with a long
history (`tests/platform/hub/earlystop/test_earlystop_timing.py`)."""
JOB_SCAN_LIMIT = 200
"""The newest rows `task.mode_driver` of a task among which `_HANDED_JOB` looks for a delivered job: a job is followed
by a few rows of the hub's own steps, so one further back is one the machine went on from long ago."""
_HANDED_JOB = (
    "SELECT 1 FROM (SELECT a.actor_kind, a.at, a.detail FROM hub.audit a WHERE a.org_id = %s AND a.target_id = %s"
    " AND a.action = 'task.mode_driver' ORDER BY (- a.seq) LIMIT %s) n WHERE n.actor_kind = 'device' AND n.at >= %s"
    " AND n.detail ->> 'mode' = %s AND n.detail -> 'mid' IS NULL AND n.detail -> 'begun' IS NULL LIMIT 1"
)
"""A job of the coordinator a device reported as handed to the task's session (`agent_hub.modes.store.keep_hub_driver`,
`delivered`) since a time, but for one handed into a turn with its own work (`mid`, ADR-3486), which that turn still has
to carry out, and one whose own turn the hub knew before the report (`begun`): the row has the time of the report, which
may come after the end of that turn. Read among the task's newest rows of that action, in the order `(- seq)` of the
index `audit_org_target_action_newest`, so a task's long audit history is never walked (ADR-1191)."""
_PENDING = (
    "SELECT s.id FROM unnest(%s::uuid[]) AS s(id) CROSS JOIN LATERAL (SELECT 1 FROM hub.early_stop_event f"
    " WHERE f.session_id = s.id AND f.event = 'found' AND f.turn_seq > COALESCE((SELECT t.seq"
    " FROM hub.session_transition t WHERE t.session_id = s.id AND t.state = 'working' ORDER BY t.seq DESC LIMIT 1), 0)"
    " AND f.at > %s AND NOT EXISTS (SELECT 1 FROM hub.early_stop_event d WHERE d.case_id = f.id"
    " AND d.event IN ('final', 'ordered') AND d.event = 'final') LIMIT 1) p"
)
"""Those of the sessions that have a case of the turn end they rest at (above their newest `working` transition) which
may still be continued: not decided, or ordered (`pending`). One lookup per session (`LATERAL` kept by its `LIMIT`) by
the unique indexes `early_stop_event_turn` and `early_stop_event_decided`."""


def record(connection: Connection, report: Report, now: datetime) -> str | None:
    """Store the report of a session's guest as a `found` case bound to the `idle` transition of exactly its turn end
    (`_TURN_END`, module docstring), with the runner's number of that turn (`Report.turn`); its ID, None when the hub
    holds no such turn end among the session's newest transitions, when two of them carry its time (ambiguous: no
    case), or when that turn end has its case already (a replay or a duplicate): nothing is stored."""
    found = {"session": report.session_id, "scan": TURN_SCAN_LIMIT, "at": report.turn_at}
    ends = connection.execute(_TURN_END, found).fetchall()
    if len(ends) != 1 or not ends[0][2]:
        return None  # none, two that share the time, or one older than the newest transitions: no case
    end = ends[0]
    case_id = uuid7()
    written = connection.execute(
        _FOUND,
        {
            "id": case_id,
            "case": case_id,
            "org": report.org_id,
            "wg": report.wg_id,
            "task": report.task_id,
            "session": report.session_id,
            "event": FOUND,
            "rule": report.rule,
            "cause": report.cause,
            "turn_at": end[1],
            "turn_seq": end[0],
            "turn": report.turn,
            "reason": None,
            "answers": None,
            "device": report.device_id,
            "at": now,
        },
    ).fetchone()
    return None if written is None else case_id


def undecided(
    connection: Connection, now: datetime, limit: int, after: tuple[datetime, UUID] = FIRST
) -> tuple[list[Case], tuple[datetime, UUID]]:
    """At most `limit` undecided cases of the last `SCAN_WINDOW` after the cursor `after`, oldest first, read page by
    page, with the cursor of the next pass: the last case when `limit` were found, else `FIRST`
    (`agent_hub.movedtarget.store.undecided`)."""
    cases: list[Case] = []
    after = max(after, (now - SCAN_WINDOW, _NO_ID))
    while True:
        params = {"after_at": after[0], "after_id": after[1], "page": SCAN_PAGE_LIMIT}
        rows = connection.execute(_UNDECIDED, params).fetchall()
        for row in rows:
            after = (row[8], row[0])
            if row[11]:
                continue  # decided already
            cases.append(Case(*row[:11]))
            if len(cases) == limit:
                return cases, after
        if len(rows) < SCAN_PAGE_LIMIT:
            return cases, FIRST


def noted(connection: Connection, ids: list[UUID]) -> list[Case]:
    """The cases of `ids` that are still undecided, oldest first, whatever their age (`_NOTED`): a case decided
    meanwhile, or no longer stored, is not among them. No ID, no statement."""
    if not ids:
        return []
    return [Case(*row) for row in connection.execute(_NOTED, (ids,)).fetchall()]


def audit(
    connection: Connection,
    case: Case,
    step: str,
    now: datetime,
    *,
    reason: str | None = None,
    answers: int | None = None,
    device: UUID | None = None,
) -> None:
    """The audit row `session.early_stop` of a decision (the hub as actor) or of a delivery (the device), on the session
    (contracts/audit/session.early_stop.json)."""
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="hub" if device is None else "device",
            actor_id=device,
            action=AUDIT,
            result="ok",
            org_id=case.org_id,
            wg_id=case.wg_id,
            task_id=case.task_id,
            session_id=case.session_id,
            device_id=device,
            target_kind="session",
            target_id=str(case.session_id),
            detail={"case_id": str(case.id), "step": step, "reason": reason, "answers": answers},
        ),
    )


def _row(case: Case, event: str, now: datetime, **values: Any) -> dict[str, Any]:
    return {
        "id": uuid7(),
        "case": case.id,
        "org": case.org_id,
        "wg": case.wg_id,
        "task": case.task_id,
        "session": case.session_id,
        "event": event,
        "rule": None,
        "cause": None,
        "turn_at": None,
        "turn_seq": None,
        "turn": None,
        "reason": None,
        "answers": None,
        "device": None,
        "at": now,
        **values,
    }


def _write(connection: Connection, case: Case, event: str, now: datetime, **values: Any) -> bool:
    """One decision of the case with its audit row; False when another decider wrote one first."""
    if connection.execute(_DECISION, _row(case, event, now, **values)).fetchone() is None:
        return False
    reason = values.get("reason") if event == FINAL else case.cause
    audit(connection, case, event, now, reason=reason, answers=values.get("answers"))
    return True


def _final(connection: Connection, case: Case, now: datetime, reason: str, answers: int | None = None) -> Decided:
    written = _write(connection, case, FINAL, now, reason=reason, answers=answers)
    return Decided(FINAL if written else None, reason)


@dataclass(frozen=True)
class _Session:
    """What step 1 read: the reason the case is not to be continued (None: it may be) and the session's device."""

    reason: str | None
    device: UUID | None


def _session_reason(connection: Connection, case: Case) -> _Session:  # noqa: PLR0911 - one return per reason
    """Steps 1 and 2 from the session's own rows (module docstring)."""
    params = (list(UNANSWERED_MODES), turns.MODE, MONITOR, case.session_id)
    row = connection.execute(_SESSION, params).fetchone()
    if row is None:
        return _Session("superseded", None)
    state, device, depth, task_state, newest, unanswered, monitor, hosted, analysis, held = row
    if task_state == "closed":
        return _Session("task_closed", device)
    if depth != 0 or newest != case.session_id or device != case.device_id:
        return _Session("superseded", device)  # another session, or this one on another device than the reporting one
    turn = connection.execute(_NEWEST_TURN, (case.session_id,)).fetchone()
    if state not in moved.TURN_ENDED or (turn is not None and turn[0] > case.turn_seq):
        return _Session("newer_turn", device)  # a person's prompt or a wake came first
    for found, reason in ((hosted, "orchestrator"), (analysis, "analysis"), (monitor, MONITOR)):
        if found:
            return _Session(reason, device)
    ended = connection.execute(_TURN_REASON, (case.session_id, case.turn_seq)).fetchone()
    if unanswered and handed_job(connection, case, case.at if ended is None else ended[1]):
        return _Session(UNANSWERED, device)
    # a stop by the model provider is the reason of a turn end, not a pause (ADR-4581): such a turn had no reason
    # before, and the case goes on as it did then
    pause = None if ended is None or ended[0] in MODEL_STOP_REASONS else ended[0]
    if state != "idle" or held or pause is not None:
        return _Session("paused", device)
    stopped, interrupted = failover.held(connection, case.session_id)
    if stopped or interrupted:
        return _Session("stopped", device)
    return _Session(None, device)


def person_at(connection: Connection, case: Case) -> datetime | None:
    """When the hub received the person's last instruction before the case's turn end (`_PERSON_AT`); None without
    one."""
    found = connection.execute(_PERSON_AT, (case.session_id, TYPED_TURN, case.turn_seq)).fetchone()
    return None if found is None else found[0]


def handed_job(connection: Connection, case: Case, ended: datetime) -> bool:
    """Whether the coordinator gave the case's task a job since its turn ended at `ended` (step 1) whose own turn is
    still to begin (`_HANDED_JOB`), so that job continues the session; without an instruction of a person every turn is
    a job's. A job of before does not count, also when its report came late: the person's instruction may name more than
    what the hub leads."""
    if person_at(connection, case) is None:
        return True
    params = (case.org_id, str(case.task_id), JOB_SCAN_LIMIT, ended, turns.MODE)
    return connection.execute(_HANDED_JOB, params).fetchone() is not None


def pending(connection: Connection, sessions: list[UUID], now: datetime) -> set[UUID]:
    """Those of `sessions` that rest at a turn end this check may still continue: its case is undecided, or its
    continuation is ordered and no turn of the session began since (`_PENDING`). At most `PENDING_MAX` after the
    report, so a case nobody decides or a continuation that starts no turn holds the coordinator's next job no
    longer. No session, no statement."""
    if not sessions:
        return set()
    return {row[0] for row in connection.execute(_PENDING, (sessions, now - PENDING_MAX)).fetchall()}


def legitimate(connection: Connection, case: Case, now: datetime) -> bool:
    """Step 3: the turn ended for a legitimate reason (module docstring)."""
    start = connection.execute(_TURN_START, (case.session_id, case.turn_seq)).fetchone()
    turn_start = None if start is None else start[0]
    if moved.legitimate(connection, case.as_moved_target(), turn_start, now):
        return True
    running = (case.session_id, now - OPEN_WINDOW, list(OPEN_STATES), sorted(HUMAN_TYPES))
    return connection.execute(_RUNNING, running).fetchone() is not None


def continuations(
    connection: Connection, case: Case, person: datetime | None
) -> tuple[int, datetime | None, bool] | None:
    """Step 4: `(count, newest, progress)` - the continuations ordered for the session since `person`, the person's
    last instruction (`person_at`), when the newest was ordered and whether the session started an operation after it;
    None without an instruction of a person."""
    if person is None:
        return None
    count, newest = connection.execute(_ORDERED, (case.session_id, person)).fetchone() or (0, None)
    if not count or newest is None:
        return 0, None, True
    progress = connection.execute(_PROGRESS, (case.session_id, newest, list(REFUSED))).fetchone() is not None
    return int(count), newest, progress


def decide(connection: Connection, case: Case, now: datetime) -> Decided:
    """Decide one case (module docstring); what was written. The session's lock (`SESSION_LOCK`) is tried first and
    held to the end of the transaction, so a second decider of a case of the same session counts after this one's
    continuation (step 4). While another decision holds it, nothing is read or written (`Decided.locked`): the case
    stays undecided, and the job's next pass decides it."""
    taken = connection.execute(_TRY_SESSION_LOCK, (SESSION_LOCK, str(case.session_id))).fetchone()
    if taken is None or not taken[0]:
        return Decided(None, locked=True)
    session = _session_reason(connection, case)
    if session.reason is not None:
        return _final(connection, case, now, session.reason)
    person = person_at(connection, case)
    if legitimate(connection, case, now):
        return _final(connection, case, now, "legitimate")
    counted = continuations(connection, case, person)
    if counted is None:
        return _final(connection, case, now, "no_person")
    count, _newest, progress = counted
    bounded = BOUND_REACHED if count >= MAX_CONTINUATIONS else None if progress else NO_PROGRESS
    if bounded is not None:  # the bound first, then a continuation that changed nothing (step 4)
        return _final(connection, case, now, bounded, count)
    written = _write(connection, case, ORDERED, now, answers=count + 1)
    return Decided(ORDERED if written else None, case.cause, session.device if written else None)
