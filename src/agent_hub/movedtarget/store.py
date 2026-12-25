"""The cases of the moved-target check and their decision (ADR-497; ADR-1316 P9, decision D-5).

A case is the report of a main session's guest that the final text of a turn matched the hub's rule
(`session.target_moved`, `found`, stored by `record`). The hub decides it from its own state only - the text never
reaches it - in one transaction per case (`decide`, the job `movedtarget.decide`); a case is decided once
(`hub.moved_target_event`, the unique index `moved_target_event_decided`) and stays undecided only while the hub's pull
request state cannot say yet (`UNKNOWN`), up to `DECIDE_WINDOW`:

The case is bound to the turn's end by the hub's own order of the session's transitions: `record` stores the
session's newest `idle` or `suspended` transition the hub holds when the report comes (its `seq` as `turn_seq`, its
device time as `turn_at`) - the runner enqueues that transition before the report, so it is the turn's own end. Every
comparison of turns below is by `seq`, never by a time of the guest or the device, so a skewed guest clock or a turn
the device applies late in a batch never picks the wrong turn. The operations of steps 2 are bounded by the hub's own
time the transitions were received (`received_at`), as `hub.operation.created_at` is the hub's.

1. **Still the session's turn end**: the task is open, the session is its newest main session, has ended its turn
   (`idle` or `suspended`) and has no `working` transition after the reported turn's end; else `final` `task_closed`,
   `superseded` or `newer_turn`. So a person's prompt that came first leaves the case unanswered, and of several cases
   of one session only the newest can be answered.
2. **No legitimate reason** (the runner's `LEGITIMATE` before P9b, from the hub's operations and sessions): a
   `human.question`, `human.approval` or `person.request` of the session since the last prompt of a person (its newest
   `working` transition without a reason, `agent_hub.sessions.prompts`); a `task.complete` or `review.verdict` of the
   task that succeeded since the turn began (the hub keeps no verdict's outcome in the clear, so every succeeded
   verdict counts - a case is rather left alone than answered wrongly); a `test.run` of the task that has not ended; a
   subagent of the task at work. Operations that were refused, denied, duplicates, failed or expired count for nothing.
   Else `final` `legitimate`.
3. **The GitHub part from the hub's pull request state** (ADR-1137; no read of GitHub, E-93): the pull requests linked
   to the task as its own (`core_pull_task` by its operation in the roles of `OWN_ROLES`, or by its title). None in the
   hub's state: `final` `no_pull_state` (a repository outside the core repositories is not checked); none open:
   `nothing_open`; one with a conflict: `conflict` (resolving it is the work); one whose merge state is not current:
   undecided; every open one out of draft: `ready` (finished work). Else the answer names the open ones.
4. **The bound** (`MAX_ANSWERS` in a row, the runner's before P9b): the answer of the session's previous case counts
   when it was delivered, this turn is a platform prompt's (its `working` transition has the reason
   `platform_prompt`) and it is the first turn after the previous case's turn end - any other turn between them (a
   person's prompt, typed text, a turn that ended without a case) starts the row anew, as the runner's rule did - all in
   the order of the session's transitions (`seq`), since the device reports a delivery only after the session took
   the prompt; past the bound
   `final` `exhausted` with the count - the case stays in the audit (the device's `session.target_moved`) for the
   people of the workgroup. A case past the bound carries the count on to the next case of the same kind (without a
   delivery, as none was made): the session stays past the bound until another turn comes between. A previous answer
   that would count but has no delivery yet holds the case undecided (`PENDING_DELIVERY`) for up to
   `DELIVERY_HOLD_MAX` after it was ordered, for the device's repeated report; after that it counts as delivered.
5. **The answer**: where a mode on for the task answers no turn end (the hub's turn rule `answer_turn_end` false of
   `agent_hub.coordinator.turns`, the coordinator mode; ADR-1417 addendum of 2026-12-21, which the runner's check
   carried out before P9b), `final` `unanswered`: the case is counted and audited, and the mode's next job continues
   the session; read in step 1's statement, so it costs none of its own. A coordinator task for
   which the machine drives no open pull request with a change gets no turn rules (ADR-1417 addenda "The hand-back"
   and "An early stop no job continues", `coordinator.store.normal_turns`), so its case is answered as for every
   task. Else `ordered` with the rows of the
   open pull requests (`heads`) and the count, listed to the session's device by the notices of kind `moved_target`
   (`agent_hub.notices.moved_target`), which name them by repository and number; the device gets the hint
   `notice_now` after the commit.

Every decision is audited `session.moved_target {case_id, step, reason, answers}` on the session with the hub as actor
(`audit`), the delivery with the device as actor, so the people of the workgroup see each case's outcome - also a
session past the bound, which the runner reported as `runner.alert target_moved_idle` before P9b.

Every statement reads by an index - the case's session and task, the session's transitions from its newest backwards,
the task's operations from its newest backwards and its links - and takes no row lock; the decision is one insert that
the unique index keeps single, with its audit row (ADR-1191). The job decides each case in a transaction of its own.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.coordinator import store as coordinator
from agent_hub.coordinator import turns
from agent_hub.crypto.ids import uuid7

Connection = psycopg.Connection[Any]
AUDIT = "session.moved_target"
"""The audit action of a decision and of a delivery (`audit`)."""
MAX_ANSWERS = 2
"""Answers in a row per session (step 4)."""
DECIDE_WINDOW = timedelta(hours=1)
"""How long a case waits for the hub's pull request state to say whether it conflicts (`UNKNOWN`); after that it is
`final` `expired`."""
SCAN_WINDOW = timedelta(hours=2)
"""How far back a pass reads undecided cases: every case older than `DECIDE_WINDOW` is decided by the pass that sees
it, so none older than this is left."""
ASKED = ("human.question", "human.approval", "person.request")
FINISHED = ("task.complete", "review.verdict")
REFUSED = ("rejected", "denied", "duplicate", "failed", "expired")
TEST_OPEN = ("received", "accepted", "executing")
TEST_WINDOW = timedelta(days=1)
"""The longest a `test.run` was ever allowed to ask for (`timeout_seconds` up to 86 400 before the addendum of
2026-12-24 to ADR-1849, 5280 since): an older one that never ended is no running test."""
SUBAGENT_WORKING = (
    "requested",
    "vm_assigning",
    "vm_ready",
    "sandbox_ready",
    "agent_starting",
    "prompt_delivering",
    "working",
    "resuming",
)
OWN_ROLES = ("created", "adopted", "pushed", "rebased", "resolved_conflicts")
"""The roles of a link by which a pull request is the task's own work (ADR-650): the runner checked those its task
opened; the hub also counts the ones it adopted, pushed to or resolved."""
TURN_ENDED = ("idle", "suspended")
PLATFORM_TURN = "platform_prompt"
FOUND, FINAL, ORDERED, DELIVERED = "found", "final", "ordered", "delivered"
UNKNOWN = "unknown"
"""The hub's pull request state cannot say yet: the case stays undecided (step 3)."""
UNANSWERED = "unanswered"
"""The reason of the `final` of a case to answer whose task has a mode on with the turn rule `answer_turn_end` false
(step 5, `UNANSWERED_MODES`): counted and audited, never answered."""
PENDING_DELIVERY = "delivery_pending"
"""Step 4 cannot count yet: the previous answer is ordered without a delivery, but this case's turn is the platform
prompt's first turn after it, so the device's `delivered` may still come (`DELIVERY_HOLD_MAX`); the case stays
undecided."""
DELIVERY_HOLD_MAX = timedelta(minutes=5)
"""How long after the previous answer was ordered step 4 waits for its `delivered` before it counts the answer as
delivered anyway (errs toward fewer answers). The device reports a lost `delivered` again with its next fetch
(`agent_runner.notices.delivery.REPORT_UNLISTED`), at the latest after the conflict watch's tick of 120 s
(`agent_runner.github.events.TICK_S`, the branch keeper's until ADR-1316 P9a): twice that and a minute's margin. Past
it - also after a daemon restart lost the report - the answer counts."""


@dataclass(frozen=True)
class Case:
    """A `found` row: the case's ID, its place and the turn end it is bound to (`turn_seq`, `turn_at`: the session's
    `idle` or `suspended` transition, `record`)."""

    id: UUID
    org_id: UUID
    wg_id: UUID
    task_id: UUID
    session_id: UUID
    rule: int
    turn_at: datetime
    at: datetime
    turn_seq: int = 0


@dataclass(frozen=True)
class Decided:
    """What `decide` wrote: the event (None: undecided, `UNKNOWN`), its reason and the device to hint."""

    event: str | None
    reason: str | None = None
    device: UUID | None = None


_CASE_COLUMNS = "f.id, f.org_id, f.wg_id, f.task_id, f.session_id, f.rule, f.turn_at, f.at, f.turn_seq"
_UNDECIDED = (
    f"SELECT {_CASE_COLUMNS}, EXISTS (SELECT 1 FROM hub.moved_target_event d WHERE d.case_id = f.id"
    " AND d.event IN ('final', 'ordered')) FROM (SELECT * FROM hub.moved_target_event c WHERE c.event = 'found'"
    " AND (c.at, c.id) > (%(after_at)s, %(after_id)s) ORDER BY c.at, c.id LIMIT %(page)s) f ORDER BY f.at, f.id"
)
"""One page of at most `SCAN_PAGE_LIMIT` cases after the cursor `(at, id)`, oldest first, each with whether it is
decided (`moved_target_event_decided`). The cursor is the only bound of the scan - `undecided` moves it to the start of
`SCAN_WINDOW` at least - so the partial index `moved_target_event_found` is entered exactly there and read for one page:
with a second bound `at > since` beside it, the scan began at the cursor (the first case of the table) and filtered
every older case, also in a generic plan (Review 1 of #1970 at ef2185e). The page bounds the statement, however many
cases the window holds (ADR-1191)."""
SCAN_PAGE_LIMIT = 1000
"""The cases one read of `undecided` takes at most, decided or not (`_UNDECIDED`)."""
_NO_ID = UUID(int=0)
FIRST: tuple[datetime, UUID] = (datetime.min.replace(tzinfo=UTC), UUID(int=0))
"""The cursor before every case."""
_INSERT = (
    "INSERT INTO hub.moved_target_event (id, case_id, org_id, wg_id, task_id, session_id, event, rule, turn_at,"
    " turn_seq, reason, answers, heads, device_id, at) VALUES (%(id)s, %(case)s, %(org)s, %(wg)s, %(task)s,"
    " %(session)s, %(event)s, %(rule)s, %(turn_at)s, %(turn_seq)s, %(reason)s, %(answers)s, %(heads)s, %(device)s,"
    " %(at)s)"
)
_DECISION = _INSERT + " ON CONFLICT (case_id) WHERE event IN ('final', 'ordered') DO NOTHING RETURNING id"
_SESSION = (
    "SELECT s.state, s.device_id, s.depth, t.state, (SELECT n.id FROM hub.session n WHERE n.task_id = s.task_id"
    " AND n.depth = 0 ORDER BY n.created_at DESC, n.id DESC LIMIT 1), EXISTS (SELECT 1 FROM hub.task_mode m"
    " WHERE m.task_id = s.task_id AND m.mode = ANY(%s) AND m.state = 'on'"
    " AND NOT (m.mode = %s AND " + coordinator.normal_turns("m.task_id") + "))"
    " FROM hub.session s JOIN hub.task t ON t.id = s.task_id WHERE s.id = %s"
)
"""Step 1 in one statement: the session, its task's state, the task's newest main session, and whether a mode on for
the task answers no turn end (`UNANSWERED_MODES`, step 5) - but not a coordinator task for which the machine drives no
open pull request with a change, which the hub gives the turn rules of a task without the mode
(`coordinator.store.normal_turns`, ADR-1417 addendum "An early stop no job continues"), so its case is answered."""
UNANSWERED_MODES = tuple(mode for mode in (turns.MODE,) if (turns.of(mode) or {}).get("answer_turn_end") is False)
"""The modes whose hub turn rules say no turn end of the task is answered (`agent_hub.coordinator.turns`,
`answer_turn_end` false, ADR-1417 addendum of 2026-12-21): the coordinator mode, whose next job continues the session,
so an answer would only start a turn that holds that job back (task 01a2977e, 2026-12-21 07:36Z)."""
_TURN_START = (
    "SELECT seq, reason, received_at FROM hub.session_transition WHERE session_id = %s AND state = 'working'"
    " AND seq < %s ORDER BY seq DESC LIMIT 1"
)
"""The `working` transition that began the reported turn: the newest one before its end in the hub's order (`seq`),
with the hub's time it was received (`received_at`, for the operations of step 2)."""
_TURN_BEFORE = (
    "SELECT seq FROM hub.session_transition WHERE session_id = %s AND state = 'working' AND seq < %s"
    " ORDER BY seq DESC LIMIT 1"
)
"""The session's `working` transition right before the start of the reported turn (step 4): read backwards from the
newest by the primary key, so it stops at the turn before."""
_NEWEST_TURN = (
    "SELECT seq FROM hub.session_transition WHERE session_id = %s AND state = 'working' ORDER BY seq DESC LIMIT 1"
)
"""The session's newest `working` transition: a turn that began after the reported turn's end makes the case past."""
_PERSON_AT = (
    "SELECT received_at FROM hub.session_transition WHERE session_id = %s AND state = 'working' AND reason IS NULL"
    " AND seq < %s ORDER BY seq DESC LIMIT 1"
)
"""The last delivered prompt of a person before the turn's end in the hub's order (`agent_hub.sessions.prompts`: only
a `working` transition without a reason is one), with the hub's time it was received: the bound of the operations of
step 2, whose `created_at` is the hub's as well."""
_ASKED = (
    "SELECT 1 FROM hub.operation WHERE session_id = %s AND created_at >= %s AND type = ANY(%s)"
    " AND state <> ALL(%s) LIMIT 1"
)
_FINISHED = (
    "SELECT 1 FROM hub.operation WHERE task_id = %s AND created_at >= %s AND type = ANY(%s) AND state = 'succeeded'"
    " LIMIT 1"
)
_TESTING = (
    "SELECT 1 FROM hub.operation WHERE task_id = %s AND created_at >= %s AND type = 'test.run' AND state = ANY(%s)"
    " LIMIT 1"
)
_SUBAGENT = "SELECT 1 FROM hub.session WHERE task_id = %s AND depth > 0 AND state = ANY(%s) LIMIT 1"
_PULLS = (
    "SELECT DISTINCT p.id::text, r.full_name, p.number, p.state, p.draft, p.mergeable, p.mergeable_current"
    " FROM hub.core_pull_task l JOIN hub.core_pull p ON p.repo_id = l.repo_id AND p.number = l.number"
    " JOIN hub.core_repo r ON r.id = p.repo_id WHERE l.task_id = %s AND (l.source = 'title' OR l.role = ANY(%s))"
    " ORDER BY 2, 3"
)
"""The task's own pull requests in the hub's state (step 3; the index `core_pull_task_task`)."""
_PREVIOUS = (
    "SELECT o.event, o.answers, f.turn_seq, EXISTS (SELECT 1 FROM hub.moved_target_event d WHERE d.case_id = o.case_id"
    " AND d.event = 'delivered'), o.at FROM hub.moved_target_event o JOIN hub.moved_target_event f ON f.id = o.case_id"
    " WHERE o.session_id = %s AND (o.event = 'ordered' OR (o.event = 'final' AND o.reason = 'exhausted'))"
    " AND o.case_id <> %s ORDER BY o.at DESC LIMIT 1"
)
"""The session's previous counted decision - an answer, or a case past the bound (`exhausted`) - with its count, the
end of the turn its case is bound to (`turn_seq`, the hub's order of the session's transitions), whether an answer
was delivered and when it was decided (the hub's clock, for `DELIVERY_HOLD_MAX`) (step 4; the partial index
`moved_target_event_session`, whose predicate is the same)."""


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
        "turn_at": None,
        "turn_seq": None,
        "reason": None,
        "answers": None,
        "heads": None,
        "device": None,
        "at": now,
        **values,
    }


@dataclass(frozen=True)
class Report:
    """A guest's report of a matched turn end: the session's place and the rule's version. The time the guest gave is
    not kept: the case is bound to the session's transition (`record`)."""

    org_id: UUID
    wg_id: UUID
    task_id: UUID
    session_id: UUID
    rule: int


_TURN_END = (
    "SELECT seq, at FROM hub.session_transition WHERE session_id = %s AND state IN ('idle', 'suspended')"
    " ORDER BY seq DESC LIMIT 1"
)
"""The session's newest end of a turn the hub holds (module docstring): read backwards by the primary key."""


def record(connection: Connection, report: Report, now: datetime) -> str | None:
    """Store the report of a session's guest as a `found` case bound to the session's newest `idle` or `suspended`
    transition (module docstring; `agent_hub.movedtarget.outbox`); its ID, None when the hub holds no turn end of the
    session (the runner enqueues it before the report, so only a report out of order finds none: nothing to bind it
    to, nothing is stored)."""
    end = connection.execute(_TURN_END, (report.session_id,)).fetchone()
    if end is None:
        return None
    case_id = uuid7()
    values = {
        "id": case_id,
        "case": case_id,
        "org": report.org_id,
        "wg": report.wg_id,
        "task": report.task_id,
        "session": report.session_id,
        "event": FOUND,
        "rule": report.rule,
        "turn_at": end[1],
        "turn_seq": end[0],
        "reason": None,
        "answers": None,
        "heads": None,
        "device": None,
        "at": now,
    }
    connection.execute(_INSERT, values)
    return case_id


def undecided(
    connection: Connection, now: datetime, limit: int, after: tuple[datetime, UUID] = FIRST
) -> tuple[list[Case], tuple[datetime, UUID]]:
    """At most `limit` undecided cases of the last `SCAN_WINDOW` after the cursor `after` (`(at, id)` of the last case
    of the pass before, at the start of the window at the earliest), oldest first, read page by page
    (`SCAN_PAGE_LIMIT` cases per statement), with the cursor of the next pass: the last case when `limit` were found,
    else `FIRST` (the end of the window is reached). So cases that wait for the hub's pull request state (`UNKNOWN`)
    never hold up newer ones (`agent_hub.movedtarget.jobs`), and the decided cases of the window are read past a page
    at a time."""
    cases: list[Case] = []
    after = max(after, (now - SCAN_WINDOW, _NO_ID))
    while True:
        params = {"after_at": after[0], "after_id": after[1], "page": SCAN_PAGE_LIMIT}
        rows = connection.execute(_UNDECIDED, params).fetchall()
        for row in rows:
            after = (row[7], row[0])
            if row[9]:
                continue  # decided already
            cases.append(Case(*row[:9]))
            if len(cases) == limit:
                return cases, after
        if len(rows) < SCAN_PAGE_LIMIT:
            return cases, FIRST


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
    """The audit row `session.moved_target` of a decision (the hub as actor) or of a delivery (the device), on the
    session (contracts/audit/session.moved_target.json)."""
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


def _write(connection: Connection, case: Case, event: str, now: datetime, **values: Any) -> bool:
    """One decision of the case with its audit row; False when another decider wrote one first."""
    if connection.execute(_DECISION, _row(case, event, now, **values)).fetchone() is None:
        return False
    audit(connection, case, event, now, reason=values.get("reason"), answers=values.get("answers"))
    return True


@dataclass(frozen=True)
class _Session:
    """What step 1 read: the reason the case is past (None: it is the session's turn end), the session's device and
    whether a mode on for the task answers no turn end (`UNANSWERED_MODES`)."""

    reason: str | None
    device: UUID | None
    unanswered: bool = False


def _session_reason(connection: Connection, case: Case) -> _Session:
    """Step 1: the reason the case is no longer the session's turn end (None: it is), with the session's device."""
    row = connection.execute(_SESSION, (list(UNANSWERED_MODES), turns.MODE, case.session_id)).fetchone()
    if row is None:
        return _Session("superseded", None)
    state, device, depth, task_state, newest, unanswered = row
    if task_state == "closed":
        return _Session("task_closed", device)
    if depth != 0 or newest != case.session_id:
        return _Session("superseded", device)
    if state not in TURN_ENDED:
        return _Session("newer_turn", device)
    newest = connection.execute(_NEWEST_TURN, (case.session_id,)).fetchone()
    if newest is not None and newest[0] > case.turn_seq:
        # a turn began after the reported one ended (a person's prompt, or a later turn of its own): the case is
        # past, and of several cases of one session only the newest stays answerable
        return _Session("newer_turn", device)
    return _Session(None, device, bool(unanswered))


def legitimate(
    connection: Connection, case: Case, turn_start: datetime | None, now: datetime, person: datetime | None = None
) -> bool:
    """Step 2: the turn ended for a legitimate reason. Every bound of the operations is the hub's time: the reception of
    the person's prompt and of the turn's start (`turn_start`), or the case's own record (`case.at`) without one.
    `person`: the reception of the person's last instruction when the caller read it with its own rule (the early-stop
    check counts text typed into the pane as well, `agent_hub.earlystop.store.person_at`); else read here."""
    if person is None:
        found = connection.execute(_PERSON_AT, (case.session_id, case.turn_seq)).fetchone()
        person = None if found is None else found[0]
    since_person = person if person is not None else case.at - TEST_WINDOW
    if connection.execute(_ASKED, (case.session_id, since_person, list(ASKED), list(REFUSED))).fetchone():
        return True
    began = turn_start if turn_start is not None else case.at
    if connection.execute(_FINISHED, (case.task_id, began, list(FINISHED))).fetchone():
        return True
    if connection.execute(_TESTING, (case.task_id, now - TEST_WINDOW, list(TEST_OPEN))).fetchone():
        return True
    return connection.execute(_SUBAGENT, (case.task_id, list(SUBAGENT_WORKING))).fetchone() is not None


def pulls_of(connection: Connection, task_id: UUID) -> tuple[str, list[dict[str, Any]]]:
    """Step 3: `(outcome, open pull requests)`: the outcome `answer` with the rows of the open ones (`[{id}]` of
    `hub.core_pull`), or the reason of a `final`, or `UNKNOWN`."""
    rows = connection.execute(_PULLS, (task_id, list(OWN_ROLES))).fetchall()
    if not rows:
        return "no_pull_state", []
    open_ = [row for row in rows if row[3] == "open"]
    if not open_:
        return "nothing_open", []
    if any(row[5] == "conflict" and row[6] for row in open_):
        return "conflict", []
    if any(row[5] is None or not row[6] for row in open_):
        return UNKNOWN, []
    if not any(row[4] for row in open_):
        return "ready", []
    return "answer", [{"id": row[0]} for row in open_]


def answers_in_row(
    connection: Connection, case: Case, turn: tuple[int, str | None] | None, now: datetime
) -> int | None:
    """Step 4: how many answers in a row this one would be; None while that cannot be said yet (`PENDING_DELIVERY`).
    The previous answer counts when this turn is a platform prompt's that began after the previous case's turn ended,
    and this turn is the first one after that turn end: the session's `working` transition right before this turn's
    start is not later than the previous case's turn end. Any other turn between the two cases - a person's prompt,
    text typed into the pane, a turn that ended without a case - starts the row anew, as the runner's rule before P9b
    did (reset by a turn end that is not such a case). Such a previous answer counts when it was delivered (whenever
    the device reported it: it reports after the session took the prompt, and repeats a report the hub did not take
    until the hub takes it, also once the answer is no longer listed - `agent_runner.notices.delivery.REPORT_UNLISTED`,
    `agent_hub.notices.moved_target._ONE`). While it has no delivery yet, the case waits up to `DELIVERY_HOLD_MAX`
    after the answer was ordered for the device's repeated report (None), since the device fetches only every 120 s
    and this job decides every 30 s; after that the answer counts as delivered (errs toward fewer answers; it also
    covers a report a daemon restart lost). A previous case past the bound (`exhausted`) carries the count on as well -
    nothing was delivered for it, so the delivery is not asked - so a session that goes on ending its platform prompts'
    turns for the same reason stays past the bound until another turn comes between. Every turn is compared in the
    hub's order of the session's transitions (`seq`: `turn` is this turn's start and reason, the cases' `turn_seq` their
    ends); only the hold compares the hub's own times (the answer's `at` and `now`)."""
    previous = connection.execute(_PREVIOUS, (case.session_id, case.id)).fetchone()
    if previous is None or turn is None:
        return 1
    event, answers, previous_end, delivered, ordered_at = previous
    started, reason = turn
    if reason != PLATFORM_TURN or started <= previous_end:
        return 1
    before = connection.execute(_TURN_BEFORE, (case.session_id, started)).fetchone()
    if before is None or before[0] > previous_end:
        return 1  # another turn came between the two cases: the row starts anew
    if event == ORDERED and not delivered and now - ordered_at < DELIVERY_HOLD_MAX:
        return None  # the device's repeated `delivered` may still come
    return int(answers) + 1


def decide(connection: Connection, case: Case, now: datetime) -> Decided:
    """Decide one case (module docstring); what was written."""
    session = _session_reason(connection, case)
    reason = session.reason
    if reason is not None:
        return Decided(FINAL if _write(connection, case, FINAL, now, reason=reason) else None, reason)
    turn = connection.execute(_TURN_START, (case.session_id, case.turn_seq)).fetchone()
    if legitimate(connection, case, None if turn is None else turn[2], now):
        return Decided(FINAL if _write(connection, case, FINAL, now, reason="legitimate") else None, "legitimate")
    outcome, pulls = pulls_of(connection, case.task_id)
    if outcome == UNKNOWN:
        if now - case.at < DECIDE_WINDOW:
            return Decided(None, UNKNOWN)
        outcome = "expired"
    if outcome != "answer":
        return Decided(FINAL if _write(connection, case, FINAL, now, reason=outcome) else None, outcome)
    return _answer(connection, case, now, session, (None if turn is None else (turn[0], turn[1]), pulls))


def _answer(
    connection: Connection,
    case: Case,
    now: datetime,
    session: _Session,
    facts: tuple[tuple[int, str | None] | None, list[dict[str, Any]]],
) -> Decided:
    """Steps 4 and 5 of a case to answer: `facts` are the reported turn's start with its reason and the open pull
    requests."""
    turn, pulls = facts
    if session.unanswered:
        # a case to answer, counted and audited, but the task's mode answers no turn end: its next job continues the
        # session (step 5, `UNANSWERED_MODES`)
        written = _write(connection, case, FINAL, now, reason=UNANSWERED)
        return Decided(FINAL if written else None, UNANSWERED)
    answers = answers_in_row(connection, case, turn, now)
    if answers is None:
        return Decided(None, PENDING_DELIVERY)
    if answers > MAX_ANSWERS:
        written = _write(connection, case, FINAL, now, reason="exhausted", answers=answers)
        return Decided(FINAL if written else None, "exhausted")
    written = _write(connection, case, ORDERED, now, answers=answers, heads=Jsonb(pulls))
    return Decided(ORDERED if written else None, None, session.device if written else None)
