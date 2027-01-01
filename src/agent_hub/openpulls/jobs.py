"""The jobs of the guard of open pull requests (ADR-1517).

**`openpulls.step`** decides right after an event and at a deadline (section 12, rule E-105). A note or a deadline wakes
it (`noted`), and a pass takes what was noted (`step_noted`): one read by keys says which of these pull requests are
open, whose task works, which linked tasks rest, and whether the facts of the newest change are there.

- A pull request whose task works costs nothing more: the end of that turn or operation notes the task again.
- The status of a resting task that names a pull request follows it at once, also when the pull request was closed or
  merged (`agent_hub.attention.jobs.follow`), whether the guard is on or not. For an open one the hub's decision is made
  anew first, by the one function that makes it (`agent_hub.evaluation.decide.decide_switched`), since the status reads
  it.
- The guard decides an open pull request whose task rests (`store.step`), after its stored next step was worked out from
  the present state (`agent_hub.coordinator.nextstore.store_now`), and only on facts of its newest change: until they
  are built, whose end is an event of its own, it waits, for at most `store.GUARD_AFTER`. So it wakes no session for a
  step the hub is about to take.

**`openpulls.sweep`**, every `SWEEP_INTERVAL_SECONDS` while the switch `open_pull_guard` is on, is the safety net: it
decides at most `SWEEP_LIMIT` open pull requests per pass (`store.candidates`, going on after the last one of the pass
before) and sets their deadlines. An order it gives is one the events missed, so it is logged as a defect of the event
path, except in the first round of a new process, which catches up on what happened while no hub ran.

Both take each pull request in a transaction of its own (`store.step`), so they hold no row a request needs longer than
one decision (ADR-1191 section 3). A notice is told to the device of its session after the commit (the hint
`notice_now`, ADR-1316 P4); a started session is placed by the scheduler, whose hint the start sends. A pull request
whose decision fails is logged with its repository and number and its transaction rolled back; the pass goes on with the
next one. While the switch `pull_supervision` is also on, a head the supervision of ADR-1490 woke or escalated is left
to it (rule 5 of `store`).
A decision waits for a lock only for a moment, also for the audit lock an order needs: one left over is rolled back
whole and comes first in a pass that follows soon (`agent_hub.jobs.turns`, ADR-4716 section 7).
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.attention import jobs as attention
from agent_hub.contexts import watch
from agent_hub.coordinator import nextstore
from agent_hub.coordinator.noted import Key
from agent_hub.db.pool import transaction
from agent_hub.evaluation import decide
from agent_hub.features import E93_AGENT_DB_AUTHORITY, OPEN_PULL_GUARD, PULL_SUPERVISION, RECORDS_DECIDE
from agent_hub.jobs import Job, wake
from agent_hub.jobs.turns import REFUSED, WAITS_MS, Turns, bound
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.records import kinds
from agent_hub.sessions.effects import Effects
from agent_hub.tasks.completion import RUNNING

from . import noted, store, wakes

LOG = logging.getLogger("agent_hub.openpulls")
SWEEP_INTERVAL_SECONDS = 60.0
SWEEP_LIMIT = 500
_after: list[tuple[UUID, int]] = [store.FIRST]
"""The last pull request of the pass before: the next pass goes on after it. A position of this process only, never a
fact: a new process starts at the first pull request."""
_caught_up = [False]
"""Whether the sweep went through every open pull request once in this process (module docstring)."""
LEFT: Turns[tuple[UUID, int]] = Turns("openpulls.sweep")
"""The pull requests another transaction's lock left over, or a pass that ended early did not reach. Each pass takes
them beside its own, since `_after` has gone on past them."""
NOTED_LEFT: Turns[Key] = Turns(noted.JOB)
"""`LEFT` of the job `openpulls.step`."""
UNREAD_S = 5.0
"""When `openpulls.step` tries again after it could not read what was noted."""
ORDERS = (store.NOTICE, store.START, store.GAVE_UP, wakes.LIMIT, wakes.UNHEARD)
"""The kinds of a step that ordered or recorded something."""


def _log(job: str, counted: Mapping[str, int]) -> None:
    ordered = {kind: count for kind, count in counted.items() if kind in ORDERS}
    if ordered:
        LOG.info("%s %s", job, " ".join(f"{kind}={count}" for kind, count in sorted(ordered.items())))


def sweep(context: Any) -> dict[str, int]:
    """One pass of the safety net (module docstring); the number of decisions of each kind (empty while the switch is
    off)."""
    if not context.config.features.enabled(OPEN_PULL_GUARD):
        return {}
    now = context.clock()
    with transaction(context.pool) as connection:
        pulls = store.candidates(connection, SWEEP_LIMIT, _after[0])
    # a full pass goes on after its last pull request; a shorter one reached the end, so the next starts at the first
    whole = len(pulls) < SWEEP_LIMIT
    _after[0] = store.FIRST if whole else pulls[-1]
    counted: dict[str, int] = {}
    caught: list[Key] = []
    parked = noted.DUE.parked()  # the job `openpulls.step` decides them with the facts that are being built
    with LEFT.round() as pass_:
        for repo_id, number in pass_.turns([*LEFT.left(), *(key for key in pulls if key not in parked)]):
            with pass_.step((repo_id, number)) as wait_ms:
                kind = _decide(context, repo_id, number, now, wait_ms)
                if kind is not None:
                    counted[kind] = counted.get(kind, 0) + 1
                if kind in ORDERS:
                    caught.append((repo_id, number))
    noted.DUE.arm(now)
    _log("openpulls.sweep", counted)
    if caught and _caught_up[0]:
        LOG.warning(
            "openpulls.sweep caught what no event and no deadline brought (a defect of the event path): %s",
            ", ".join(f"repo={repo_id} number={number}" for repo_id, number in caught),
        )
    _caught_up[0] = _caught_up[0] or whole
    return counted


def _decide(context: Any, repo_id: UUID, number: int, now: datetime, wait_ms: int) -> str | None:
    """The kind of the decision for one pull request in its own transaction, with what goes out after its commit; None
    for one that failed, which is logged and never stops the others' decisions. A lock held longer than `wait_ms` is
    raised (`LEFT`). The time the decision holds until is kept (`noted.DUE`)."""
    features = context.config.features
    effects = Effects()
    try:
        with transaction(context.pool) as connection:
            bound(connection, wait_ms)
            stepped = store.step(
                connection,
                repo_id,
                number,
                now,
                online_seconds=context.config.device_online_seconds,
                effects=effects,
                # rule 5 of `store`: a head the supervision of ADR-1490 woke or escalated is its own, only while its
                # switch is on
                supervision=features.enabled(PULL_SUPERVISION),
                # the notice record of each order and count (`store`, "Records"), while `pull_records` and
                # `pull_records_notice` are on
                records=kinds.level(features, "notice"),
                # the Review 2 of the head is its review record while the records decide, its comment otherwise
                # (`Pull.decides`)
                decides=features.enabled(RECORDS_DECIDE),
            )
    except REFUSED:
        raise
    except Exception:
        LOG.exception("openpulls decision repo=%s number=%d failed", repo_id, number)
        return None
    noted.DUE.put((repo_id, number), stepped.due, now)
    if stepped.device is not None:
        effects.hint(stepped.device, NOTICE_HINT, {})
    effects.flush()
    return stepped.kind


_WORKS = (
    "(EXISTS (SELECT 1 FROM hub.session w WHERE w.task_id = s.task_id AND w.state = ANY(%(running)s))"
    " OR EXISTS (SELECT 1 FROM hub.operation o WHERE o.task_id = s.task_id AND o.state = ANY(%(pending)s)))"
)
"""The task the stored next step names works (rule 3 of `store`); false without one, and then `store.step` reads it."""
_NOTED = (
    "WITH n AS (SELECT * FROM unnest(%(repos)s::uuid[], %(numbers)s::int[]) AS k(repo_id, number)"
    " UNION SELECT ct.repo_id, ct.number FROM hub.core_pull_task ct JOIN hub.core_pull q ON q.repo_id = ct.repo_id"
    " AND q.number = ct.number AND q.state = 'open' WHERE ct.task_id = ANY(%(tasks)s::uuid[])"
    " AND (ct.source = 'title' OR ct.role = ANY(%(roles)s)))"
    " SELECT p.repo_id, p.number, p.id, p.org_id,"
    " p.state = 'open' AND r.unlisted_at IS NULL AND r.coordinated AND r.full_name IS NOT NULL, "
    + _WORKS
    + ", CASE WHEN f.repo_id IS NULL OR f.source_read_at IS NULL OR f.source_read_at < p.changed_at"
    " THEN coalesce(p.changed_at, p.read_at) END,"
    " ARRAY(SELECT a.task_id FROM hub.task_attention a WHERE a.task_id IN (SELECT l.task_id FROM hub.core_pull_task l"
    " WHERE l.repo_id = p.repo_id AND l.number = p.number) AND a.reason = ANY(%(reasons)s))"
    " FROM n JOIN hub.core_pull p ON p.repo_id = n.repo_id AND p.number = n.number"
    " JOIN hub.core_repo r ON r.id = p.repo_id"
    " LEFT JOIN hub.core_pull_shown s ON s.pull_id = p.id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number AND f.head_sha = p.head_sha"
    " ORDER BY p.repo_id, p.number"
)
"""The noted pull requests and the open ones of the noted tasks, by the keys of every row: `core_pull_task_task` and
`core_pull_task_pull` for the links, `session_task` and `operation_task_running` for the work."""


@dataclass(frozen=True)
class _Found:
    """One pull request a pass of `openpulls.step` looks at (`_NOTED`)."""

    key: Key
    pull_id: UUID
    org_id: UUID
    open: bool
    """Open in a listed, coordinated core repository."""
    works: bool
    """Its task works."""
    behind: datetime | None
    """When its newest change was, while the kept facts do not know it; None once they do."""
    resting: Sequence[UUID]
    """The linked tasks whose status names a pull request or could (`attention.PULL_REASONS`)."""


def _read(connection: Any, keys: Collection[Key], tasks: Collection[UUID]) -> list[_Found]:
    named = {
        "repos": [repo_id for repo_id, _number in keys],
        "numbers": [number for _repo_id, number in keys],
        "tasks": list(tasks),
        "roles": list(watch.WORKING_ROLES),
        "running": list(RUNNING),
        "pending": list(store.PENDING_OPERATIONS),
        "reasons": list(attention.PULL_REASONS),
    }
    rows = connection.execute(_NOTED, named).fetchall()
    return [_Found((row[0], row[1]), row[2], row[3], row[4] is True, row[5] is True, row[6], row[7]) for row in rows]


def _judged(context: Any, found: Sequence[_Found], now: datetime) -> list[Key]:
    """The hub's decision of each open pull request a status names, made anew from its present facts (module
    docstring); those whose row another transaction held. One that fails is logged, and the next pass of
    `evaluation.decide` makes it."""
    held: list[Key] = []
    if not context.config.features.enabled(E93_AGENT_DB_AUTHORITY):
        return held
    for each in found:
        if not each.open or each.behind is not None or not each.resting:
            continue
        try:
            with transaction(context.pool) as connection:
                bound(connection, WAITS_MS[0])
                decide.decide_switched(connection, *each.key, now, context.config.features)
        except REFUSED:
            held.append(each.key)
        except Exception:
            LOG.exception("openpulls.step judging repo=%s number=%d failed", *each.key)
    return held


def step_noted(context: Any) -> dict[str, int]:
    """One pass of `openpulls.step` (module docstring); the number of the guard's decisions of each kind. What it could
    not read is noted again."""
    now = context.clock()
    pulls, tasks = noted.NOTED.take()
    ripe = noted.DUE.ripe(now)
    keys = list(dict.fromkeys([*NOTED_LEFT.left(), *ripe, *pulls]))
    counted: dict[str, int] = {}
    if keys or tasks:
        try:
            with transaction(context.pool) as connection:
                found = _read(connection, keys, tasks)
        except Exception:
            LOG.exception("openpulls.step reading what was noted failed")
            noted.NOTED.back(keys, tasks)
            wake(noted.JOB, after=UNREAD_S)
            return counted
        held = _judged(context, found, now)
        if held:
            noted.NOTED.back(held, [])
            wake(noted.JOB, after=noted.AGAIN.total_seconds())
        attention.follow(context, [task_id for each in found for task_id in each.resting])
        if context.config.features.enabled(OPEN_PULL_GUARD):
            counted = _guarded(context, found, now, {key for key, parked in ripe.items() if parked})
    elif attention.FOLLOWED.left():
        attention.follow(context, [])
    noted.DUE.arm(now)
    _log(noted.JOB, counted)
    return counted


def _guarded(context: Any, found: Sequence[_Found], now: datetime, waited: Collection[Key]) -> dict[str, int]:
    """The guard's decision of each open pull request whose task rests and whose facts are there, or which `waited` for
    them as long as it may (module docstring)."""
    due: list[_Found] = []
    for each in found:
        until = None if each.behind is None else each.behind + store.GUARD_AFTER
        if each.open and not each.works and (until is None or until <= now or each.key in waited):
            due.append(each)
        elif each.open and not each.works:
            noted.DUE.put(each.key, until, now, parked=True)
        else:
            noted.DUE.put(each.key, None, now)
    nextstore.store_now(context, {each.pull_id: each.org_id for each in due})
    counted: dict[str, int] = {}
    with NOTED_LEFT.round() as pass_:
        for key in pass_.turns(each.key for each in due):
            with pass_.step(key) as wait_ms:
                kind = _decide(context, *key, now, wait_ms)
                if kind is not None:
                    counted[kind] = counted.get(kind, 0) + 1
    return counted


JOBS = (
    Job("openpulls.sweep", SWEEP_INTERVAL_SECONDS, sweep, wakeable=True),
    Job(noted.JOB, SWEEP_INTERVAL_SECONDS, step_noted, wakeable=True),
)
