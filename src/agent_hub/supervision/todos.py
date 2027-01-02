"""The wakes for the open to-dos of a task whose pull requests all ended (ADR-4681 section 3).

A to-do of a review is work of a follow-up pull request of the same task (docs/platform/pull-request-records.md, "After
the merge"), and the task stays open for it. When its session rests at the end of a turn, nothing brings it back. The
job `supervision.todos` wakes it with the rows, the bound and the notices of the supervision (ADR-1490): a wake names
the open to-dos (`rules.Todo`) in the place of pull requests, and the rows of the two never mix (`rules.OF_TODOS`). It
needs the switch `task_todos`, without which no to-do holds a task, and not `pull_supervision`, which is the switch of
the wakes for unreviewed heads.

`case` says what the facts mean, `rules.decided` answers the row to append, as for the pull requests:

- `RESOLVED`: no to-do is open, a pull request of the task is open (its own work goes on there), the task is closed, a
  person stopped the session or interrupted its turn, no person ever wrote, or a person put the task into the mode
  `monitor` or `coordinator`, whose behaviour stays as it is;
- `WAIT`: the session works, starts or ended no normal turn after the newest input of a person, less than `GRACE` ago,
  any session of the task, subagents included, runs or starts (`completion.RUNNING`), something of it waits
  (`agent_hub.tasks.pending`: an operation, the model provider, quota), or the attention record shows something else
  (`CALM`);
- a `Case`: the open to-dos. Its key is the state the task is woken for once: the open to-dos and how many pull
  requests of the task ended. A to-do that was done, a new one and a follow-up that merged are each a new state.

No wake is ordered while the device of a live session of the task is offline: whether something still runs there is
unknown (KONZEPT E-106). A wake ordered before keeps its bound, and a retired device, which never returns, holds none.

So one state is woken once, `rules.MAX_WAKES` states at most under one input of a person; a turn that changed nothing,
a wake nobody delivered and the bound show the task to people (`blocked/pulls_unfinished`).

A to-do that is no longer valid holds no task for ever and is never dropped by the hub: the wake tells the session to
mark it done with the merged pull request that settled it (`task.todo_done`, which names the pull request and is
audited; a review or a person opens it again), and after the bound a person sees the task and may drop it.

A pass costs one statement and nothing for a task that did not change (`candidates`): it looks at a task only during
`delivered.RECENT` after the grace of its turn end, after a change of its attention record or a to-do, or after the
bound of an undelivered wake, at once when an event elsewhere names it (`agent_hub.tasks.looks`), and otherwise once an
hour in the minute its ID names (`delivered.SLOT`), as the safety net: what that look alone finds is logged as a lost
event (`looks.Hourly`). The rule needs neither the setting `hub_leads` of a workgroup nor the working mode
`coordinator`.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.attention import store as attention
from agent_hub.attention.derive import RESTING
from agent_hub.sessions.effects import Effects
from agent_hub.tasks import completion, delivered
from agent_hub.tasks.pending import pending_sql, silent_sql

from . import facts as reading
from . import store
from .rules import (
    CLEARED,
    DELIVERY_BOUND,
    ENDED,
    ESCALATED,
    GRACE,
    OF_TODOS,
    RESOLVED,
    TURN_ENDED,
    WAIT,
    WOKEN,
    Case,
    Decision,
    Facts,
    Row,
    Todo,
    decided,
    newest,
)

Connection = psycopg.Connection[Any]
MAX_TODOS = 100
"""The to-dos a row names at most, the bound of `contracts/audit/task.supervision.json`; the key counts the same."""
CALM = frozenset({("blocked", "pulls_unfinished"), *RESTING})
"""The attention records under which the task shows nothing else a person or the platform does."""
_NEWEST = (
    "(SELECT s.event IN ('woken', 'escalated') FROM hub.task_supervision s"
    f" WHERE s.task_id = t.id AND s.event <> 'delivered' AND {OF_TODOS.format(row='s')}"
    " ORDER BY s.at DESC, s.id DESC LIMIT 1)"
)
_UNDELIVERED = (
    "(SELECT max(u.at) FROM hub.task_supervision u WHERE u.task_id = t.id AND u.event = 'woken'"
    " AND u.at <= %(woken_until)s) > %(woken_since)s"
)
"""The delivery bound of a wake of the task `t` passed within `delivered.RECENT` (`task_supervision_task`)."""
_MOVED = f"(t.state_at > %(since)s OR {delivered.CHANGED} OR {_UNDELIVERED})"
_CANDIDATES = (
    f"SELECT f.id, f.moved FROM (SELECT t.id, COALESCE({_MOVED}, false) AS moved"
    " FROM hub.task t WHERE t.state <> 'closed'"
    f" AND ({delivered.SLOT} OR {_MOVED})"
    f" AND ((t.open_todos > 0 AND t.state = 'idle') OR {_NEWEST}) OFFSET 0) f"
    " WHERE f.id > %(after)s ORDER BY f.id LIMIT %(limit)s"
)
"""The resting tasks with an open to-do, and those whose newest wake or escalation is about to-dos, so its end is
written also once none is open; of both only the tasks a pass looks at now (module docstring). The inner query is
planned by itself, as `delivered._CANDIDATES`."""
_ROWS = (
    "SELECT s.id, s.event, s.key, s.person_at, s.session_id, s.at, s.wake_id, s.reason FROM hub.task_supervision s"
    f" WHERE s.task_id = %s AND ({OF_TODOS.format(row='s')} OR EXISTS (SELECT 1 FROM hub.task_supervision w"
    f" WHERE w.id = s.wake_id AND {OF_TODOS.format(row='w')})) ORDER BY s.at, s.id"
)
"""The task's rows about its to-dos, a delivery by the wake it names."""
_OPEN = "SELECT id FROM hub.task_todo_item WHERE task_id = %s AND state = 'open' ORDER BY position LIMIT %s"
_STATE = (
    "SELECT EXISTS (SELECT 1 FROM hub.task_mode m WHERE m.task_id = %(task)s AND m.mode = 'monitor'"
    " AND m.state = 'on'), EXISTS (SELECT 1 FROM hub.session r WHERE r.task_id = %(task)s"
    f" AND r.state = ANY(%(running)s)) OR ({pending_sql('%(task)s')}) IS NOT NULL,"
    f" {silent_sql('%(task)s', retired=False)}, count(*) FILTER (WHERE l.outcome IS NULL),"
    " count(*) FILTER (WHERE l.outcome IS NOT NULL)"
    " FROM hub.pr_link l WHERE l.task_id = %(task)s AND l.session_id IS NOT NULL"
)


def candidates(connection: Connection, limit: int, now: datetime, after: UUID = store.FIRST) -> dict[UUID, bool]:
    """At most `limit` tasks from the one after `after` on, by task ID (`_CANDIDATES`), each with whether a time or a
    row of it changed: False for one only the hourly look names (`delivered.SLOT`). The caller holds a transaction:
    compiling took most of this search too (`delivered.NO_JIT`)."""
    connection.execute(delivered.NO_JIT)
    params = {
        "after": after,
        "limit": limit,
        "since": now - GRACE - delivered.RECENT,
        "woken_since": now - DELIVERY_BOUND - delivered.RECENT,
        "woken_until": now - DELIVERY_BOUND,
        **delivered.due(now),
    }
    return {cast(UUID, row[0]): bool(row[1]) for row in connection.execute(_CANDIDATES, params).fetchall()}


def key_of(todos: Sequence[Todo], ended: int) -> str:
    """The key of a state: SHA-256 over the open to-dos and the number of the task's ended pull requests."""
    text = "\n".join([f"ended {ended}", *sorted(str(todo.todo_id) for todo in todos)])
    return hashlib.sha256(text.encode()).hexdigest()


def case(facts: Facts, todos: Sequence[Todo], ended: int, now: datetime, *, elsewhere: bool) -> Case | str:
    """What the facts say (module docstring); `elsewhere`: an open pull request or a working mode leads the task."""
    if not todos or elsewhere:
        return RESOLVED
    if not facts.task_open or facts.stopped or facts.interrupted or facts.person_at is None:
        return RESOLVED
    turn = facts.turn_ended_at
    if facts.session_state not in TURN_ENDED or turn is None or turn <= facts.person_at:
        return WAIT
    if facts.running or facts.attention not in CALM or now - turn < GRACE:
        return WAIT
    return Case(key_of(todos, ended), tuple(todos))


def rows_of(connection: Connection, task_id: UUID) -> list[Row]:
    """The task's rows about its to-dos, oldest first."""
    return [Row(*row) for row in connection.execute(_ROWS, (task_id,)).fetchall()]


def _decide(connection: Connection, task_id: UUID, now: datetime) -> tuple[Facts, list[Row], Decision] | None:
    """The decision of the task as it is read now with what it was read from; None: nothing to write."""
    facts = reading.read(connection, task_id, now)
    if facts is None:
        return None
    todos = [Todo(cast(UUID, row[0])) for row in connection.execute(_OPEN, (task_id, MAX_TODOS)).fetchall()]
    state = connection.execute(_STATE, {"task": task_id, "running": list(completion.RUNNING)}).fetchone()
    monitor, pends, silent, unended, ended = cast(tuple[bool, bool, bool, int, int], state)
    facts = replace(facts, running=facts.running or pends)
    elsewhere = monitor or facts.coordinator or unended > 0 or delivered.open_pull(connection, task_id)
    rows = rows_of(connection, task_id)
    decision = decided(case(facts, todos, ended, now, elsewhere=elsewhere), facts, rows, now)
    if decision is None or (decision.event == WOKEN and silent):
        return None  # whether the session still works on a silent device is unknown: no turn is started on it
    return facts, rows, decision


LATER = store.Stepped("later", None)
"""What `step` answers for a decision it left to the next pass; no row has this event."""


def step(  # noqa: PLR0911 - one return per outcome
    connection: Connection, task_id: UUID, now: datetime, effects: Effects, *, wake: bool = True
) -> store.Stepped | None:
    """One decision of the task (module docstring), read without a lock first and again under the locks, which are only
    tried, as `store.step` does it; None when nothing is to change, `LATER` when another transaction holds the task or
    the decision is a wake and the pass ordered its share already (`wake` false)."""
    first = _decide(connection, task_id, now)
    if first is None:
        return None
    if first[2].event == WOKEN and not wake:
        return LATER
    task = store.hold(connection, task_id)
    if task is None:
        return LATER
    found = _decide(connection, task_id, now)
    if found is None:
        return None
    facts, rows, decision = found
    if decision.event == WOKEN and not wake:
        return LATER
    if decision.event in (CLEARED, ENDED):
        held = cast(Row, newest(rows))
        [(heads,)] = connection.execute("SELECT heads FROM hub.task_supervision WHERE id = %s", (held.id,)).fetchall()
        store.append(
            connection, task, held.session_id, decision, person_at=held.person_at, key=held.key, now=now, heads=heads
        )
    else:
        key = cast(Case, decision.case).key
        session = cast(UUID, facts.session_id)
        store.append(connection, task, session, decision, person_at=facts.person_at, key=key, now=now)
    if decision.event in (ESCALATED, CLEARED):
        attention.refresh(connection, task_id, now, effects)
    if decision.event != WOKEN:
        return store.Stepped(decision.event, None)
    device = connection.execute("SELECT device_id FROM hub.session WHERE id = %s", (facts.session_id,)).fetchone()
    return store.Stepped(WOKEN, None if device is None else cast(UUID | None, device[0]))
