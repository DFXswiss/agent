"""The decision of the hub's supervision of a task (ADR-1490 section 2), a pure function of the facts and the task's
earlier rows of `hub.task_supervision`.

`case(facts, now)` names what the facts say:

- `RESOLVED`: nothing is to supervise - the task is closed, the working mode `coordinator` runs its pull requests (all
  but those it handed back, `Pull.handed`, for which the task counts as a normal one), a
  person stopped the newest main session or interrupted its last turn, there is no input of a person, or no pull
  request the task changed after that input lacks a clean review at its current head - a head the guard of ADR-1517
  already ordered a notice or a start for (`Pull.guarded`) is the guard's and counts as none (the owner's decision of
  2026-12-17, option A: one wake per head).
- `WAIT`: maybe later - the newest main session did not end its turn normally after the newest input of a person (it
  works, starts, failed, a person's prompt waits, or its turn ended for a credit, a quota or a device), the turn ended
  less than `GRACE` ago, an operation of the task runs, the task's attention record is not one of `QUIET` (a question,
  an approval, a refused operation, a wait the platform continues by itself, an untold conflict: their own record
  shows them), or the hub has not read a pull request since the turn ended (`Facts.unread`) or an unfinished head
  holds a stored conflict that is not current (`Pull.conflicted`: the base moved, and GitHub has not answered again),
  and the turn ended less than `READ_BOUND` ago. After that bound the stored state decides: a reader that is not
  configured or keeps failing never holds a task silently for good, and a stored conflict at the current head leaves
  that pull request to the rules of conflicts (ADR-608, ADR-1088) as a current one does, so it is never woken for.
- a `Case`: the unfinished pull requests and their key.

`decide(facts, rows, now)` then answers at most one new row:

- a `Case` whose key has no wake under the same input of a person: `woken`, unless `MAX_WAKES` wakes were given under
  that input already, then `escalated` with the reason `limit`;
- a `Case` whose session ended a turn normally after the wake without changing what is unfinished: `escalated` with
  `no_progress`, whether or not the device has reported the delivery yet - a report that failed (a transport error,
  a `503`) is repeated only after the session took the prompt and ended that turn, so the hub's time of the
  `delivered` row is no bound of the turn;
- a `Case` whose wake was not reported delivered within `DELIVERY_BOUND` and whose session ended no turn after it:
  `escalated` with `undelivered`;
- `RESOLVED` while the task's newest row is `escalated`: `cleared`;
- `RESOLVED` while the task's newest row is `woken`: `resolved`, the end of that wake - it is no longer listed to the
  device (`agent_hub.notices.supervision`) and the task no longer a candidate of every pass (`store.candidates`).

Nothing else writes a row: a case that is already escalated is escalated once, so neither a wake nor an escalation
repeats, and a person's new input starts a new count. An escalation counts for its key and its input wherever it
stands in the rows (`_escalated`): when its case resolved and was `cleared` and the same heads come back unfinished
under the same input, they are neither woken nor escalated again. An ended wake still counts for its key and its
input but decides nothing more: the same unfinished heads under the same input are neither woken again nor escalated,
only a new head or a new input of a person is decided anew. The task's newest row is always its newest row that is not
`delivered` (`newest`): a device's report of a delivery is stored also when it comes after the hub escalated that
wake (E-66), and it never takes the place of the escalation.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.attention.derive import PULL_LACKS, RESTING

GRACE = timedelta(seconds=120)
"""How long the hub waits after a turn ended before it decides: the review comment a session posts at the end of its
turn reaches the hub's state of the pull requests within the reader's interval of 60 seconds (ADR-1137)."""
READ_BOUND = GRACE + 3 * timedelta(seconds=300)
"""How long after a turn end a pull request the hub has not read since then holds the decision: the grace and three
of the reader's longest reconciliation intervals (300 seconds, ADR-1137 section 3). Then the stored state decides."""
DELIVERY_BOUND = timedelta(minutes=15)
"""How long a wake may wait for its delivery before the task is shown to people (`undelivered`)."""
MAX_WAKES = 2
"""The wakes of one task under one input of a person: a third case under the same input is shown to people."""
TURN_ENDED = ("idle", "suspended")
"""The states of the newest main session in which its turn has ended."""
QUIET = frozenset(
    {
        ("needs_decision", "merge"),
        *(("done", reason) for reason in PULL_LACKS),
        ("blocked", "pulls_unfinished"),
        # ADR-4581: a turn the model provider refused and nothing continues; before that reason existed the record
        # was `done/idle` or what a pull request lacks, and the supervision woke the task as it does now
        ("needs_decision", "model_refused"),
        # a record written before ADR-4759, until `attention.recheck` derived it again
        ("blocked", "model_refused"),
        # ADR-4681: each of them was `done/idle` before, and a wake is what such a task needs
        *RESTING,
        # ADR-1517 section 10: the device takes no notice of the guard; before that reason existed the record was
        # `done/idle` or what a pull request lacks, and the supervision decides the task as it did then
        ("blocked", "pulls_unheard"),
        # ADR-4685: the hub could not wake the task for the end of a step; the supervision may still get it going
        ("blocked", "wake_undelivered"),
    }
)
"""The attention records under which the hub supervises: the task shows nothing else a person or the platform does."""
REVIEWED = "no_defect"
WOKEN, DELIVERED, ESCALATED, CLEARED = "woken", "delivered", "escalated", "cleared"
ENDED = "resolved"
"""The event that ends a wake whose case resolved (module docstring); the same word as the case `RESOLVED`."""
NO_PROGRESS, UNDELIVERED, SPENT = "no_progress", "undelivered", "limit"
RESOLVED, WAIT = "resolved", "wait"


@dataclass(frozen=True)
class Pull:
    """A pull request the task changed after the newest input of a person (ADR-1137's state): its repository, number,
    current head and the newest result of Review 1 and Review 2 at that head (None: no review of the head)."""

    pull_id: UUID
    repo: str
    number: int
    head: str
    review1: str | None
    review2: str | None
    guarded: bool = False
    """The guard of ADR-1517 ordered a notice or a start for this head of the task (`facts`, only while its switch is
    on): the head is the guard's, and the supervision takes no case for it (`case`)."""
    conflicted: bool = False
    """GitHub reported a conflict for exactly this head, and the hub has not had its answer since the base moved
    (`mergeable_current` false, `facts`): the head is never taken for a case, and it holds the decision (`case`)."""
    handed: bool = False
    """The task's working mode `coordinator` handed this pull request back to it (ADR-1417 addendum "The hand-back",
    `agent_hub.coordinator.store.handed_back`): the task counts as a normal one for it (`case`)."""

    @property
    def unfinished(self) -> bool:
        """A clean Review 1 or Review 2 of the current head is missing."""
        return self.review1 != REVIEWED or self.review2 != REVIEWED

    def json(self) -> dict[str, Any]:
        """The entry of a row's `heads`: the core pull request by its row, never its repository or number."""
        return {"id": str(self.pull_id), "head": self.head, "review1": self.review1, "review2": self.review2}


@dataclass(frozen=True)
class Facts:
    """What the hub holds of a task (`agent_hub.supervision.facts.read`)."""

    task_open: bool
    coordinator: bool
    session_id: UUID | None
    session_state: str | None
    person_at: datetime | None
    """The hub's time of the newest input of a person (`agent_hub.attention.store.person_input`)."""
    turn_ended_at: datetime | None
    """When the hub received the newest main session's normal turn end (`idle` without a reason after its newest
    `working`); None without one."""
    stopped: bool
    interrupted: bool
    attention: tuple[str, str]
    running: bool
    """An operation of the task is accepted or executing."""
    pulls: tuple[Pull, ...]
    """The open pull requests the task changed after `person_at` with a head that is not in a current conflict, each
    once; a stored conflict at the head that is not current is kept and marked (`Pull.conflicted`)."""
    unread: bool
    """The hub has not read one of them since the turn ended: neither its row was written since then nor did a
    reconciliation of its repository that started since then complete (`agent_hub.supervision.facts`)."""


@dataclass(frozen=True)
class Todo:
    """An open to-do of a task whose pull requests all ended (`agent_hub.supervision.todos`), by its row."""

    todo_id: UUID

    def json(self) -> dict[str, Any]:
        """The entry of a row's `heads`: the to-do by its row. The member `todo` is what tells the rows of the to-dos
        from those of the pull requests (`agent_hub.supervision.store`)."""
        return {"todo": str(self.todo_id)}


OF_TODOS = "COALESCE(({row}.heads -> 0) ? 'todo', false)"
"""SQL: the row `row` of `hub.task_supervision` is one of the task's open to-dos (`Todo.json`), decided by
`agent_hub.supervision.todos` alone; every other row is one of its pull requests (`agent_hub.supervision.store`). Each
kind has a newest row of its own: a reader that takes the newest row of either lets one kind hide the other."""


@dataclass(frozen=True)
class Case:
    """Unfinished pull requests of a task, by their key (`key_of`), or its open to-dos (`Todo`)."""

    key: str
    pulls: tuple[Pull, ...] | tuple[Todo, ...]


@dataclass(frozen=True)
class Row:
    """A row of `hub.task_supervision` (`agent_hub.supervision.store`)."""

    id: UUID
    event: str
    key: str
    person_at: datetime | None
    session_id: UUID
    at: datetime
    wake_id: UUID | None = None
    reason: str | None = None


@dataclass(frozen=True)
class Decision:
    """The one row to append: its event, its reason (`escalated` only) and the case it is for (None for `cleared` and
    `resolved`)."""

    event: str
    reason: str | None = None
    case: Case | None = None


def key_of(pulls: Sequence[Pull]) -> str:
    """The key of unfinished pull requests: SHA-256 over their repositories, numbers and heads, in order."""
    text = "\n".join(sorted(f"{pull.repo}#{pull.number}@{pull.head}" for pull in pulls))
    return hashlib.sha256(text.encode()).hexdigest()


def case(facts: Facts, now: datetime) -> Case | str:
    """What the facts say (module docstring): `RESOLVED`, `WAIT` or a `Case`."""
    if not facts.task_open or facts.stopped or facts.interrupted or facts.person_at is None:
        return RESOLVED
    # the working mode `coordinator` runs every pull request of the task but those it handed back (`Pull.handed`)
    pulls = tuple(pull for pull in facts.pulls if pull.handed) if facts.coordinator else facts.pulls
    if facts.coordinator and not pulls:
        return RESOLVED
    pending = tuple(pull for pull in pulls if pull.unfinished and not pull.guarded)
    unfinished = tuple(pull for pull in pending if not pull.conflicted)
    ended = facts.turn_ended_at
    # an unread pull request and a stored conflict GitHub has not answered again since the base moved hold the decision
    unread = ended is not None and now - ended < READ_BOUND and (facts.unread or len(unfinished) < len(pending))
    if not unfinished and not unread:
        return RESOLVED
    if facts.session_state not in TURN_ENDED or ended is None or ended <= facts.person_at:
        return WAIT
    if facts.running or facts.attention not in QUIET or now - ended < GRACE or unread:
        return WAIT
    return Case(key_of(unfinished), unfinished)


def decide(facts: Facts, rows: Sequence[Row], now: datetime) -> Decision | None:
    """The row to append for the task, None for none (module docstring). `rows` are the task's rows, oldest first."""
    return decided(case(facts, now), facts, rows, now)


def decided(found: Case | str, facts: Facts, rows: Sequence[Row], now: datetime) -> Decision | None:
    """`decide` of what the caller found (`RESOLVED`, `WAIT` or a `Case`): the one count of wakes, escalations and
    ends, for the pull requests here and for a task's open to-dos (`agent_hub.supervision.todos`), each with the rows
    of its own kind."""
    held = newest(rows)
    if found == RESOLVED:
        # an escalation is cleared, a wake ended; nothing else is open
        event = None if held is None else {ESCALATED: CLEARED, WOKEN: ENDED}.get(held.event)
        return None if event is None else Decision(event)
    if not isinstance(found, Case) or _escalated(rows, found, facts):
        return None  # escalated once, also when cleared since: neither a wake nor an escalation repeats
    current = [row for row in rows if row.event == WOKEN and row.person_at == facts.person_at]
    wake = next((row for row in current if row.key == found.key), None)
    if wake is None:
        return Decision(ESCALATED, SPENT, found) if len(current) >= MAX_WAKES else Decision(WOKEN, case=found)
    return _after_wake(facts, rows, wake, found, now)


def newest(rows: Sequence[Row]) -> Row | None:
    """The task's newest row that is not `delivered` (module docstring), None without one. `rows` are oldest first."""
    return next((row for row in reversed(rows) if row.event != DELIVERED), None)


def _escalated(rows: Sequence[Row], found: Case, facts: Facts) -> bool:
    """A row of the task escalated this case under the newest input of a person, wherever it stands in the rows (as
    `_ends` reads the end of a wake): a `cleared` row after it ends the escalation's record, never the case, so the
    same heads under the same input are not escalated again when they come back."""
    return any(row.event == ESCALATED and row.key == found.key and row.person_at == facts.person_at for row in rows)


def _ends(row: Row, wake: Row) -> bool:
    """`row` ended the wake: a `resolved` row of its key and input after it."""
    return row.event == ENDED and row.key == wake.key and row.person_at == wake.person_at and row.at >= wake.at


def _after_wake(facts: Facts, rows: Sequence[Row], wake: Row, found: Case, now: datetime) -> Decision | None:
    """The decision on a case that has its wake: `no_progress` after a turn that ended after the wake, whether or not
    its delivery was reported yet (a report that failed is repeated after that turn); else `undelivered` when the
    delivery was not reported within the bound; else nothing. A wake that was ended (`ENDED`) decides nothing more: it
    did its work once and is no longer listed, so neither a turn after it nor a missing delivery is judged."""
    if any(_ends(row, wake) for row in rows):
        return None
    ended = facts.turn_ended_at
    if ended is not None and ended > wake.at:
        return Decision(ESCALATED, NO_PROGRESS, found)
    if any(row.event == DELIVERED and row.wake_id == wake.id for row in rows):
        return None
    return Decision(ESCALATED, UNDELIVERED, found) if now - wake.at >= DELIVERY_BOUND else None
