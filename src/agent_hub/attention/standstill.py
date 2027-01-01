"""The count of the standstills with open work, from the hub's own records (ADR-4783).

The job `attention.standstill` (`agent_hub.attention.jobs`) runs every minute, outside every request:

1. it derives the open records without a next step of the hub (written before `hub_next` existed, migration
   `20261231121500_task_standstill`) and those whose next step contradicts their category or reason (`_UNDERIVED`; a
   hub of the release before wrote the record without it, during a rolling start), and sends each changed one like any
   refresh;
2. it counts each task that is not closed, has open work and of which nothing has worked for `STANDSTILL_AFTER`, once
   per cause (`task_attention.standstill_since` keeps the `cause_since` it counted): the audit row `task.standstill
   {reason, named, open, stood_s}` on the task, by the hub. `named` false says that the record's reason does not say why
   the task stands (`derive.UNNAMED_REASONS`); the target is that no such row is written. The rows with `named` true
   show that the count runs and how many standstills there are in all. `stood_s` is the age of the whole standstill.

A task stands still while nothing of it works (ADR-4759), whatever its record says (`stands_since`): one that waits for
a place, for GitHub's quota or for a continuation is counted too, and named; one that asks a person while a turn or a
subagent of it works is not, nor one whose runner does not say whether a test runs (`derive.Inputs.untold`).
`cause_since` begins again when the reason starts or stops to say why the task stands, never when one named reason
follows another: a standstill is counted once as named and once as unnamed at most per such change, and an unnamed one
only when it lasted `STANDSTILL_AFTER` itself.

Open work (`_OPEN`, the first that holds), each `STANDSTILL_AFTER` old itself: a pull request the task opened that is
neither merged nor closed nor read as such (`pull`; not of a record of `derive.RESTS`, such as `idle`, which the hub
derives only once it knows every one of them as ended), an open to-do (`todo`), an open obligation of a merge (`merge`),
or a prompt that was not withdrawn and that no turn took (`prompt`, `agent_hub.sessions.prompts.untaken_sql`; a prompt
the agent's program refused is consumed there and waits no more).

The search holds no lock and reads the standing records by a partial index (`task_attention_standing`). What it found is
read again under the audit lock, the first lock of every writer of a record, by the task's key alone. Every task has a
short transaction of its own, whose waits for a lock are bounded; one that met a held lock is left over, comes first in
the next pass, and that pass follows soon (`agent_hub.jobs.turns`, ADR-4716 section 7). A task whose step fails for
another reason is logged and passed over, so it holds back no other task (`alone`). A pass takes `PER_PASS` tasks of
each step at most and leaves the others to the passes that follow within seconds. It reads them in pages (`_Pages`): one
statement answers at most `PAGE` records, the search of the standstills also looks at the open work of no more than
these, and the next page is read only while the pass has a part of its share left.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from itertools import chain
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.attention import store
from agent_hub.attention.derive import NEXT_STEPS, RESTS, UNNAMED_REASONS
from agent_hub.audit.chain import AuditRow, append_audits, wait_audit_lock
from agent_hub.jobs.runner import wake
from agent_hub.jobs.turns import AGAIN_S, Round, Turns, bound
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.prompts import untaken_sql

LOG = logging.getLogger("agent_hub.attention")
JOB = "attention.standstill"
AUDIT = "task.standstill"
STANDSTILL_AFTER = timedelta(minutes=10)
PER_PASS = 100
"""The records one pass derives, and the standstills it counts, at most: each takes the audit lock for its short
transaction, and the first pass after a deployment finds every task that rests. The rest follows `AGAIN_S` later."""
PAGE = 500
"""The records one statement of a search answers or looks at, at most."""
UNDERIVED: Turns[UUID] = Turns(JOB)
"""The records whose derivation another transaction's lock left over."""
STANDING: Turns[UUID] = Turns(JOB)
"""The standstills whose count another transaction's lock left over."""
LINKS = 50
"""How many of a task's oldest open pull requests one look reads."""


def _words(values: Iterable[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _contradictions() -> Iterator[str]:
    """The conditions of a record whose next step its category and reason never have (`derive.NEXT_STEPS`)."""
    for category, reasons in NEXT_STEPS.items():
        own = [reason for reason in reasons if reason]
        others = f" AND reason NOT IN ({_words(own)})" if own else ""
        for reason, steps in reasons.items():
            which = f" AND reason = '{reason}'" if reason else others
            yield f"(category = '{category}'{which} AND hub_next NOT IN ({_words(steps)}))"


_UNDERIVED = (
    "SELECT since, task_id, true FROM hub.task_attention WHERE reason <> 'closed' AND task_id > %(after)s"
    f" AND (hub_next IS NULL OR {' OR '.join(_contradictions())}) ORDER BY task_id LIMIT %(page)s"
)
"""A page (`_Pages`) of the open records without a next step, or with one their category and reason never have."""
_PULLED = (
    "(SELECT true FROM (SELECT l.wg_id, l.epoch, l.tag FROM hub.pr_link l WHERE l.task_id = t.id"
    " AND l.session_id IS NOT NULL AND l.outcome IS NULL AND l.created_at <= %(before)s"
    f" ORDER BY l.created_at LIMIT {LINKS}) l WHERE NOT EXISTS (SELECT 1 FROM hub.pr_link_watch w"
    " WHERE w.wg_id = l.wg_id AND w.epoch = l.epoch AND w.tag = l.tag AND w.state IN ('merged', 'closed')) LIMIT 1)"
)
_TODO = (
    "(SELECT true FROM hub.task_todo_item i WHERE i.task_id = t.id AND i.state = 'open' AND i.created_at <= %(before)s"
    " ORDER BY i.position LIMIT 1)"
)
_OWED = (
    "EXISTS (SELECT 1 FROM hub.merge_obligation m JOIN hub.merge_obligation_open q ON q.obligation_id = m.id"
    " WHERE m.task_id = t.id AND m.opened_at <= %(before)s)"
)
_OPEN = (
    f"CASE WHEN a.reason NOT IN ({_words(RESTS)}) AND {_PULLED} THEN 'pull'"
    f" WHEN t.open_todos > 0 AND {_TODO} THEN 'todo'"
    f" WHEN {_OWED} THEN 'merge' WHEN {untaken_sql('%(before)s')} THEN 'prompt' END"
)
_LONG_ENOUGH = (
    "a.cause_since IS NOT NULL AND a.reason <> 'closed' AND a.cause_since <= %(before)s"
    " AND a.standstill_since IS DISTINCT FROM a.cause_since"
)
"""The record stands for `STANDSTILL_AFTER` and is not counted for this cause."""
_FOUND = (
    "SELECT a.cause_since, a.task_id, k.open IS NOT NULL FROM (SELECT a.task_id, a.cause_since, a.reason"
    f" FROM hub.task_attention a WHERE {_LONG_ENOUGH} AND (a.cause_since, a.task_id) > (%(since)s, %(after)s)"
    " ORDER BY a.cause_since, a.task_id LIMIT %(page)s) a JOIN hub.task t ON t.id = a.task_id"
    f" CROSS JOIN LATERAL (SELECT {_OPEN} AS open) k ORDER BY a.cause_since, a.task_id"
)
"""A page (`_Pages`) of the standing records, each with whether its task has open work."""
_CONFIRMED = (
    "SELECT a.task_id, a.org_id, a.wg_id, a.reason, a.stands_since, k.open"
    " FROM hub.task_attention a JOIN hub.task t ON t.id = a.task_id"
    f" CROSS JOIN LATERAL (SELECT {_OPEN} AS open) k"
    f" WHERE {_LONG_ENOUGH} AND k.open IS NOT NULL AND a.task_id = %(task)s FOR UPDATE OF a"
)
FIRST: Mapping[str, Any] = {"since": datetime(1, 1, 1, tzinfo=UTC), "after": UUID(int=0)}
"""The place before the first record of every search."""


class _Pages:
    """The tasks of one search (`_UNDERIVED`, `_FOUND`), page by page: each page begins behind the last record of the
    one before, so a task that stays due, because its step fails or its lock is held, never hides the ones behind it."""

    def __init__(self, connection: psycopg.Connection[Any], query: str, **params: Any) -> None:
        self._connection = connection
        self._query = query
        self._params = {**FIRST, **params, "page": PAGE}
        self.more = True
        """Whether records are left behind the last page."""

    def __iter__(self) -> Iterator[list[UUID]]:
        while self.more:
            with self._connection.transaction():
                rows = self._connection.execute(self._query, self._params).fetchall()
            self.more = len(rows) == self._params["page"]
            if rows:
                self._params.update(since=rows[-1][0], after=rows[-1][1])
            yield [task_id for _since, task_id, due in rows if due]


@contextmanager
def alone(connection: psycopg.Connection[Any], job: str, what: str, task_id: UUID) -> Iterator[None]:
    """The step of one task of `job`: its failure is logged and holds back no other task. A lost connection ends the
    pass."""
    try:
        yield
    except Exception:
        if connection.closed:
            raise
        LOG.exception("%s %s task=%s failed", job, what, task_id)


class _Share:
    """The steps one pass may take (`PER_PASS`): only a step that was done uses one up, never a failed or a refused
    one, so no task that fails keeps the ones behind it from their turn."""

    def __init__(self, pages: _Pages) -> None:
        self._pages = pages
        self._seen: set[UUID] = set()
        self.done = 0

    @property
    def used_up(self) -> bool:
        return self.done >= PER_PASS

    def turns(self, pass_: Round[UUID], left: Iterable[UUID]) -> Iterator[UUID]:
        """The tasks of the pass until its share is used up: those a lock left over before (`left`, which the step
        itself looks at again), then the pages of the search, each task once."""
        for found in chain([list(left)], self._pages):
            due = [task_id for task_id in found if task_id not in self._seen]
            self._seen.update(due)
            for task_id in pass_.turns(due, whole=False):
                if self.used_up:
                    return
                yield task_id
            if self.used_up or (pass_.cut and pass_.over):
                return

    def rest_follows(self) -> bool:
        """Whether the pass left tasks to the next one, which is woken for them; the search finds them again."""
        rest = self.used_up and (self._pages.more or len(self._seen) > self.done)
        if rest:
            wake(JOB, after=AGAIN_S)
        return rest


def _derive_open(context: Any) -> bool:
    """Step 1 of the module docstring; whether every record got its turn."""
    with context.pool.connection() as connection:
        share = _Share(_Pages(connection, _UNDERIVED))
        with UNDERIVED.round() as pass_:
            for task_id in share.turns(pass_, UNDERIVED.left()):
                effects = Effects()
                with alone(connection, JOB, "derive", task_id), pass_.step(task_id) as wait_ms:
                    with connection.transaction():
                        bound(connection, wait_ms)
                        store.refresh(connection, task_id, context.clock(), effects)
                    share.done += 1
                    effects.flush()
    return not share.rest_follows() and not pass_.cut


def _count_one(connection: psycopg.Connection[Any], task_id: UUID, now: datetime) -> bool | None:
    """Count the standstill of a task the search found, in the caller's transaction: whether its reason names the
    cause, None when the task went on since."""
    wait_audit_lock(connection)
    found = connection.execute(_CONFIRMED, {"before": now - STANDSTILL_AFTER, "task": task_id}).fetchone()
    if found is None:
        return None
    _task, org_id, wg_id, reason, stands_since, work = found
    named = reason not in UNNAMED_REASONS
    row = AuditRow(
        at=now,
        actor_kind="hub",
        action=AUDIT,
        result="ok",
        org_id=org_id,
        wg_id=wg_id,
        task_id=task_id,
        target_kind="task",
        target_id=str(task_id),
        detail={
            "reason": reason,
            "named": named,
            "open": work,
            "stood_s": int((now - stands_since).total_seconds()),
        },
    )
    append_audits(connection, [row])
    connection.execute("UPDATE hub.task_attention SET standstill_since = cause_since WHERE task_id = %s", (task_id,))
    return named


def count(context: Any) -> int:
    """The job (module docstring); how many standstills it counted."""
    if not _derive_open(context):
        return 0  # the lock is busy or records are left: the next pass follows soon
    counted: list[bool] = []
    with context.pool.connection() as connection:
        share = _Share(_Pages(connection, _FOUND, before=context.clock() - STANDSTILL_AFTER))
        with STANDING.round() as pass_:
            for task_id in share.turns(pass_, STANDING.left()):
                with alone(connection, JOB, "count", task_id), pass_.step(task_id) as wait_ms:
                    with connection.transaction():
                        bound(connection, wait_ms)
                        named = _count_one(connection, task_id, context.clock())
                    share.done += 1
                    if named is not None:
                        counted.append(named)
        share.rest_follows()
    if counted:
        LOG.info("%s counted=%d unnamed=%d", JOB, len(counted), counted.count(False))
    return len(counted)
