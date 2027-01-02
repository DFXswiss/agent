"""The job of the hub's supervision (ADR-1490 section 2): `supervision.sweep`, every `SWEEP_INTERVAL_SECONDS` while
the switch `pull_supervision` is on (`src/agent_hub/features.json`), decides each candidate task (`store.candidates`,
at most `SWEEP_LIMIT` per pass, going on after the last task of the pass before), each in a transaction of its own
(`store.step`), so it holds no row a request needs longer than one decision (ADR-1191 section 3). A new wake is told to
the device of the session after the commit (the hint `notice_now`, ADR-1316 P4), and the frames of a changed attention
record are sent then too. A task whose decision fails is logged with its ID and its transaction rolled back; the pass
goes on with the next task. Off, the job reads nothing and writes nothing.

`supervision.todos` (ADR-4681), as often, wakes the tasks whose pull requests all ended while to-dos of them are open
(`agent_hub.supervision.todos`). It follows the switch `task_todos`, not `pull_supervision`.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.features import OPEN_PULL_GUARD, PULL_SUPERVISION, RECORDS_DECIDE, TASK_TODOS
from agent_hub.jobs import Job
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.sessions.effects import Effects
from agent_hub.tasks import looks

from . import store, todos
from .rules import WOKEN

LOG = logging.getLogger("agent_hub.supervision")
SWEEP_INTERVAL_SECONDS = 60.0
SWEEP_LIMIT = 500
_after: list[UUID] = [store.FIRST]
"""The last task of the pass before: the next pass goes on after it (`store.candidates`). A position of this process
only, never a fact: a new process starts at the first task."""


def sweep(context: Any) -> int:
    """One pass (module docstring); the number of devices told of a new wake."""
    switches = context.config.features
    if switches is None or not switches.enabled(PULL_SUPERVISION):
        return 0
    # a head the guard of ADR-1517 ordered for is its own, only while its switch is on (`facts.read`)
    guard = switches.enabled(OPEN_PULL_GUARD)
    # the reviews of the head are its review records while the records decide, its comments otherwise (`facts.read`)
    records = switches.enabled(RECORDS_DECIDE)
    now = context.clock()
    with transaction(context.pool) as connection:
        tasks = store.candidates(connection, SWEEP_LIMIT, now, _after[0])
    _after[0] = tasks[-1] if tasks else store.FIRST
    told = 0
    for task_id in tasks:
        effects = Effects()
        try:
            with transaction(context.pool) as connection:
                stepped = store.step(connection, task_id, now, effects, guard=guard, records=records)
        except Exception:  # one task's failure is logged with its ID and never stops the others' decisions
            LOG.exception("supervision.sweep task=%s failed", task_id)
            continue
        if stepped is not None and stepped.device is not None:
            effects.hint(stepped.device, NOTICE_HINT, {})
            told += 1
        effects.flush()
    return told


WAKES_PER_PASS = 10
"""The tasks one pass wakes for their to-dos at most: the first hour after a deployment finds every resting task with an
open to-do, and each wake is a turn of a session."""
_after_todos: list[UUID] = [store.FIRST]
"""As `_after`, for `todos_sweep`."""
_HOURLY = looks.Hourly(looks.TODOS.job)


def todos_sweep(context: Any) -> int:
    """One pass over the tasks with open to-dos (`agent_hub.supervision.todos`), each in a transaction of its own; the
    number of devices told of a new wake. While the switch `task_todos` is off no to-do holds a task, and the pass
    reads nothing. Beyond `WAKES_PER_PASS` wakes a task stays undecided and is woken by a later pass, which looks at it
    whatever changed (`looks.Looks.keep`). What only the hourly look finds is logged as a defect (`looks.Hourly`)."""
    switches = context.config.features
    if switches is None or not switches.enabled(TASK_TODOS):
        return 0
    now = context.clock()
    _HOURLY.begins(now)
    with transaction(context.pool) as connection:
        found = todos.candidates(connection, SWEEP_LIMIT, now, _after_todos[0])
    _after_todos[0] = list(found)[-1] if len(found) == SWEEP_LIMIT else store.FIRST
    # those an event named first, such as the return of their device
    named = dict.fromkeys(looks.TODOS.take(SWEEP_LIMIT), True)
    told = woken = 0
    for task_id, moved in {**named, **found, **named}.items():
        effects = Effects()
        try:
            with transaction(context.pool) as connection:
                stepped = todos.step(connection, task_id, now, effects, wake=woken < WAKES_PER_PASS)
        except Exception:  # as in `sweep`: one task's failure never stops the others' decisions
            LOG.exception("supervision.todos task=%s failed", task_id)
            continue
        if stepped is not None:
            if not moved:
                _HOURLY.found(task_id, stepped.event, now)
            if stepped is todos.LATER:
                looks.TODOS.keep(task_id)
            woken += stepped.event == WOKEN
            if stepped.device is not None:
                effects.hint(stepped.device, NOTICE_HINT, {})
                told += 1
        effects.flush()
    return told


JOBS = (
    Job("supervision.sweep", SWEEP_INTERVAL_SECONDS, sweep),
    Job(looks.TODOS.job, SWEEP_INTERVAL_SECONDS, todos_sweep, wakeable=True),
)
