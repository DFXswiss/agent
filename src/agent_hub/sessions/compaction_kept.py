"""What applies to the main session of a task, kept with the task (ADR-5798, KONZEPT E-101).

`hub.task.compaction` holds what the task row of the API shows: the choice, and whether the task's newest main session
compacts early, at how many tokens and why not. No read derives it. `keep` writes it by the one rule
(`agent_hub.sessions.compaction.decide`) in the transaction that changes an input of it, and writes nothing where it is
the same:

| Input | Writer |
|---|---|
| a captured task is created | `agent_hub.tasks.service`, `agent_hub.tasks.requests`, `agent_hub.redrepair.orders` |
| a main session is created: a first start, a follow-up, a retry, a successor | `agent_hub.sessions.lifecycle` |
| that session is bound to the model it runs | `agent_hub.models.access.bind`, `agent_hub.sessions.transitions` |
| the handling or the role model | `agent_hub.handling.task` |
| the working mode `coordinator` | `agent_hub.modes.store` |
| the model of the task | `agent_hub.models.choice` |
| its agent program, chosen again by the hub | `agent_hub.sessions.rechoice` |

The model is the one the device state names for that session (`agent_hub.sessions.device_state`): the one it is bound
to, else the one of the session it continues, else the task's, else its owner's default (`access.main_model`). So what
is stored and what a start gets come from the same rule and the same facts. A session keeps what it was bound to when it
ends; the next one is decided when it is created.

**The job `tasks.compaction`** writes what no such transaction can.

- **By the event** (KONZEPT E-105): a person's new default model concerns their open tasks without a model of their own.
  The request names the person after its commit (`follow`) and the pass begins at once, with no pause behind the pass
  before; a pass that is at other work looks for such a person before each page and each task (`_urgent`). Each task it
  writes is told to the pages by its frame `task` after its commit.
- **A held lock**: a task is written in a transaction of its own, first the global audit lock, waited for only briefly,
  then the task's row, only tried - the one lock order of `agent_hub.sessions.taskstate`. Where another transaction
  holds one of them the task is tried again after `HELD_SECONDS` until it is written, whatever else the job does. A task
  whose writing failed is logged and tried again after `FAILED_SECONDS`.
- **The first pass of a process** goes through every task. It completes the backfill of the migration
  `20270102111204_early_compaction` and corrects every stored value when the threshold or the model catalog changed,
  since both change only with a start of the hub.
- **The safety net**: a pass that no event began, at the latest every `INTERVAL_SECONDS`, looks for the tasks of persons
  whose settings changed since the last one and at the next `BATCH` of all tasks. What it corrects no event brought: it
  is logged as a defect of the event path, by the task with its old and its new value (`LOST`). That also names what
  the previous hub code still wrote while a new one is deployed.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from threading import Lock
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.audit.chain import AuditHeld, brief_audit_lock
from agent_hub.jobs import next_pass, wake
from agent_hub.scheduler import settings
from agent_hub.sessions import compaction, rows
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import try_lock_task

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.sessions")
JOB = "tasks.compaction"
INTERVAL_SECONDS = 60.0
HELD_SECONDS = (0.1, 0.2, 0.4)
"""The seconds to the next try of a task whose lock another transaction held, the last one for every further try: within
the second of KONZEPT E-105 once the lock is free."""
FAILED_SECONDS = 5.0
"""The seconds to the next try after an error, which no free lock ends."""
BATCH = 200
"""The tasks one statement of the job reads."""
OVERLAP = timedelta(minutes=2)
"""How far the safety net looks back before the start of the last one: settings carry the time of their request, which
may commit after the pass that began later has read."""
LOST = (
    "tasks.compaction task=%s corrected by the timed pass from %s to %s: no event brought it"
    " (a defect of the event path)"
)
_FACTS = (
    f"SELECT t.id, t.compaction, {compaction.MAIN_FACTS}, c.agent_program, c.provider_family, c.access_kind,"
    " COALESCE(s.bound_family, f.bound_family),"
    " CASE WHEN s.bound_family IS NOT NULL THEN s.bound_model_id ELSE f.bound_model_id END,"
    " t.model_id, u.model_id FROM hub.task t"
    " LEFT JOIN LATERAL (SELECT n.bound_family, n.bound_model_id, n.failover_of FROM hub.session n"
    " WHERE n.task_id = t.id AND n.depth = 0 ORDER BY n.created_at DESC, n.id DESC LIMIT 1) s ON true"
    " LEFT JOIN hub.session f ON f.id = s.failover_of"
    " LEFT JOIN hub.task_combination c ON c.task_id = t.id"
    " LEFT JOIN hub.user_settings u ON u.user_id = t.owner_id"
    " WHERE t.id = ANY(%b::uuid[])"
)
"""What is stored with each task and what the rule reads of it, by primary keys and the task's newest main session."""
_STORE = "UPDATE hub.task SET compaction = %s WHERE id = %s"
_NEXT = "SELECT id FROM hub.task WHERE id > %s ORDER BY id LIMIT %s"
_OPEN = " AND t.model_id IS NULL AND t.state <> 'closed' AND t.id > %s ORDER BY t.id LIMIT %s"
_OF_OWNERS = "SELECT t.id FROM hub.task t WHERE t.owner_id = ANY(%s::uuid[])" + _OPEN
"""The open tasks without a model of their own of some persons."""
_OF_CHANGED = (
    "SELECT t.id FROM hub.user_settings u JOIN hub.task t ON t.owner_id = u.user_id WHERE u.updated_at >= %s" + _OPEN
)
"""The same of every person whose settings changed since a time."""
_FIRST = UUID(int=0)


def outdated(connection: Connection, tasks: Sequence[UUID]) -> dict[UUID, tuple[Any, dict[str, Any]]]:
    """Of `tasks` those that hold something else than the rule says now, each with what it holds and what the rule
    says; one statement."""
    from agent_hub.models import access  # noqa: PLC0415 - it imports modules that import a writer of this one

    known = settings.access()
    catalog = None if known is None else known.catalog
    found = {}
    for row in connection.execute(_FACTS, (list(tasks),)).fetchall():
        task, held, facts, program, family, kind, bound_family, bound_model, chosen, default = row
        model = access.main_model(
            catalog, chosen, default, bound=(bound_family, bound_model), pinned=(program, family, kind)
        )
        value = compaction.stored(facts, compaction.window_of(catalog, model), program)
        if value != held:
            found[task] = (held, value)
    return found


def keep(connection: Connection, tasks: Iterable[UUID]) -> list[UUID]:
    """Store what applies to the main session of each task (module docstring), in the transaction that changed an input
    of it and holds the tasks or has just created them; the tasks it wrote."""
    asked = list(dict.fromkeys(tasks))
    if not asked:
        return []
    found = outdated(connection, asked)
    for task, (_held, value) in found.items():
        connection.execute(_STORE, (Jsonb(value), task))
    return list(found)


@dataclass(frozen=True)
class _Due:
    """One task the job is to write."""

    task: UUID
    old: Any
    """What it held when the job found it."""
    told: bool
    """An event, or the first pass of the process, brought it; else the safety net found it."""
    tries: int = 0
    at: float = 0.0
    """The time of its next try (`time.monotonic`)."""


@dataclass
class State:
    """What the passes of this process keep between them. One pass runs at a time; only `follow` writes beside it."""

    owners: set[UUID] = field(default_factory=set)
    """The persons whose default model changed and whose tasks no pass has looked at yet (`lock`)."""
    lock: Lock = field(default_factory=Lock)
    left: dict[UUID, _Due] = field(default_factory=dict)
    """The tasks that are tried again."""
    since: datetime | None = None
    """When the last look of the safety net began; None before the first pass ended, which looks at every task."""
    last: UUID = _FIRST
    """The last task the walk through all tasks looked at."""
    looked: float = 0.0
    """The time of that look (`time.monotonic`)."""


STATE = State()


@dataclass
class _Pass:
    """What one pass did."""

    written: int = 0
    told: set[UUID] = field(default_factory=set)
    """The persons an event named to it."""
    lost: list[tuple[UUID, UUID, Any, Any]] = field(default_factory=list)
    """What the safety net corrected: the task, its owner, the old and the new value."""


def follow(owner: UUID) -> None:
    """The person's default model changed: begin the pass that writes their tasks, after the commit of the change."""
    with STATE.lock:
        STATE.owners.add(owner)
    wake(JOB)


def _pages(context: Any, sql: str, first: Any) -> Iterator[list[UUID]]:
    """The tasks of `_OF_OWNERS` or `_OF_CHANGED`, `BATCH` per statement."""
    after = _FIRST
    while True:
        with context.pool.connection() as connection:
            found = [row[0] for row in connection.execute(sql, (first, after, BATCH)).fetchall()]
        yield found
        if len(found) < BATCH:
            return
        after = found[-1]


def _look(context: Any, tasks: list[UUID], *, told: bool) -> list[_Due]:
    """Which of `tasks` are to be written, without a lock."""
    if not tasks:
        return []
    with context.pool.connection() as connection:
        return [_Due(task, old, told) for task, (old, _new) in outdated(connection, tasks).items()]


def _write(context: Any, task: UUID) -> dict[str, Any] | None:
    """Write one task and tell its frame; its row, None where there was nothing to write any more."""
    effects = Effects()
    with context.pool.connection() as connection, connection.transaction():
        brief_audit_lock(connection)
        if try_lock_task(connection, task) is None or not keep(connection, [task]):
            return None
        row = rows.task_json(connection, task) or {}
        effects.org_frame(UUID(row["org_id"]), "task", row)
    effects.flush()
    return row


def _settle(context: Any, work: _Pass, due: _Due) -> None:
    """Write one task, or keep it for its next try (module docstring)."""
    STATE.left.pop(due.task, None)
    wait = FAILED_SECONDS
    try:
        row = _write(context, due.task)
    except (AuditHeld, psycopg.errors.LockNotAvailable):
        wait = HELD_SECONDS[min(due.tries, len(HELD_SECONDS) - 1)]
    except Exception:  # one task's failure is logged with its ID and never stops the others
        LOG.exception("tasks.compaction task=%s failed", due.task)
    else:
        work.written += row is not None
        if row is not None and not due.told:
            work.lost.append((due.task, UUID(row["owner_id"]), due.old, row["compaction"]))
        return
    STATE.left[due.task] = _Due(due.task, due.old, due.told, due.tries + 1, time.monotonic() + wait)


def _urgent(context: Any, work: _Pass) -> bool:
    """The tasks of the persons an event named, and the tasks whose next try is due; whether there was any."""
    with STATE.lock:
        owners, STATE.owners = STATE.owners, set()
    if owners:
        work.told |= owners
        try:
            for page in _pages(context, _OF_OWNERS, list(owners)):
                for due in _look(context, page, told=True):
                    _settle(context, work, due)
        except Exception:
            with STATE.lock:
                STATE.owners |= owners
            raise
    now = time.monotonic()
    again = [due for due in STATE.left.values() if due.at <= now]
    for due in again:
        _settle(context, work, due)
    return bool(owners or again)


def _timed(context: Any, work: _Pass, tasks: list[UUID], *, told: bool) -> None:
    """Write what is outdated of a page of the safety net or of the first pass; the urgent tasks go before each one."""
    _urgent(context, work)
    for due in _look(context, tasks, told=told):
        _urgent(context, work)
        if due.task not in STATE.left:
            _settle(context, work, due)


def _net(context: Any, work: _Pass) -> None:
    """The safety net, and the first pass of the process (module docstring)."""
    now, first = context.clock(), STATE.since is None
    if STATE.since is not None:
        for page in _pages(context, _OF_CHANGED, STATE.since - OVERLAP):
            _timed(context, work, page, told=False)
    while True:
        with context.pool.connection() as connection:
            found = [row[0] for row in connection.execute(_NEXT, (STATE.last, BATCH)).fetchall()]
        _timed(context, work, found, told=first)
        ended = len(found) < BATCH
        STATE.last = _FIRST if ended else found[-1]
        if ended or not first:
            break
    STATE.since, STATE.looked = now, time.monotonic()


def _end(work: _Pass) -> None:
    """Log what the safety net corrected, except for a person whose change an event named while the pass ran or has
    named since: it was on its way. Then ask for the next pass at the time of the next try."""
    with STATE.lock:
        named, failed = work.told | STATE.owners, bool(STATE.owners)
    for task, owner, old, new in work.lost:
        if owner not in named:
            LOG.warning(LOST, task, old, new)
    waits = [due.at - time.monotonic() for due in STATE.left.values()]
    if failed:  # the look at their tasks failed; a person named meanwhile has woken the job already
        waits.append(FAILED_SECONDS)
    if waits:
        next_pass(JOB, max(0.0, min(waits)))


def run(context: Any) -> int:
    """One pass of the job (module docstring); how many tasks were written."""
    work = _Pass()
    try:
        urgent = _urgent(context, work)
        if not urgent or STATE.since is None or time.monotonic() - STATE.looked >= INTERVAL_SECONDS:
            _net(context, work)
    finally:
        _end(work)
    return work.written
