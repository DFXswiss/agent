"""The jobs of the guard of open pull requests (ADR-1517).

**`openpulls.step`** decides right after an event and at a deadline (section 12, rule E-105). A note or a deadline wakes
it (`noted`), and a pass takes what was noted (`step_noted`): one read by keys says which of these pull requests are
open, whose task works, which linked tasks rest, and whether the facts of the newest change are there.

- A pull request whose task works costs nothing more: the end of that turn or operation notes the task again. Only a
  decision that is repeated (`_Taken.repeated`) is made all the same, since it takes back the orders of former tasks in
  parts, also while the task works (`store.FORMER_LIMIT`).
- The status of a resting task that names a pull request follows it at once, also when the pull request was closed or
  merged (`agent_hub.attention.jobs.follow`), whether the guard is on or not. For an open one the hub's decision is made
  anew first, by the one function that makes it (`agent_hub.evaluation.decide.decide_switched`), since the status reads
  it.
- The guard decides an open pull request whose task rests (`store.step`), after its stored next step was worked out from
  the present state (`agent_hub.coordinator.nextstore.store_now`), and only on facts of its newest change: until they
  are built, whose end is an event of its own, it waits, for at most `store.GUARD_AFTER`, also when a lock holds the
  decision back at that time and the pull request changes again (`noted.Deadlines.waited`). So it wakes no session for
  a step the hub is about to take. It does not wait for a pull request of which the hub builds no facts
  (`agent_hub.automerge.hubfacts.BUILT_FOR`).

A pass takes at most `PASS_LIMIT` pull requests and tasks, and the next one follows at once with the rest. One part of a
pass that fails is logged and costs no other. A decision a lock held back is repeated alone, without what was worked out
for it before; neither an event while the task works nor a read that failed takes that repetition away. The decisions of
tasks at work come last in a pass, and a part of it is always open for what is new.

**`openpulls.sweep`**, every `SWEEP_INTERVAL_SECONDS` while the switch `open_pull_guard` is on, is the safety net: it
decides at most `SWEEP_LIMIT` open pull requests per pass, those left over and then new ones (`store.candidates`, going
on after the last one of the pass before), and sets their deadlines, but leaves one that waits for its facts to the
other job, also where a restart or another hub lost that wait (`_park`), and never replaces a deadline that job set
meanwhile. An order it gives is one the events missed, so it is logged as a defect of the event path, except
in the first round of a new process, which catches up on what happened while no hub ran.

Both take each pull request in a transaction of its own (`store.step`), so they hold no row a request needs longer than
one decision (ADR-1191 section 3). A notice is told to the device of its session after the commit (the hint
`notice_now`, ADR-1316 P4); a started session is placed by the scheduler, whose hint the start sends. A pull request
whose decision fails is logged with its repository and number and its transaction rolled back; the pass goes on with the
next one. While the switch `pull_supervision` is also on, a head the supervision of ADR-1490 woke or escalated is left
to it (rule 5 of `store`).

A pull request the hub no longer leads waits for neither job ("Left by the hub" of `store`): the job
`coordinator.step` calls `owed` for the tasks an event noted (`agent_hub.coordinator.noted`), which decides exactly the
pull requests whose session is still to be told, by the same `store.step`.
A decision waits for a lock only for a moment, also for the audit lock an order needs: one left over is rolled back
whole and comes first in a pass that follows soon (`agent_hub.jobs.turns`, ADR-4716 section 7); for `owed` the caller
names its tasks again.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.attention import jobs as attention
from agent_hub.automerge import hubfacts, review_columns
from agent_hub.contexts import watch
from agent_hub.coordinator import nextstore
from agent_hub.coordinator.noted import SETTLE_S, Key
from agent_hub.db.pool import transaction
from agent_hub.evaluation import decide
from agent_hub.features import E93_AGENT_DB_AUTHORITY, OPEN_PULL_GUARD, PULL_SUPERVISION, RECORDS_DECIDE
from agent_hub.jobs import Job, wake
from agent_hub.jobs.turns import HOLDING_MS, REFUSALS, REFUSED, WAITS_MS, Turns, bound
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.pulls import frames
from agent_hub.records import kinds
from agent_hub.sessions.effects import Effects
from agent_hub.tasks.completion import RUNNING

from . import SWEEP_JOB, noted, store, wakes

LOG = logging.getLogger("agent_hub.openpulls")
SWEEP_INTERVAL_SECONDS = 60.0
SWEEP_LIMIT = 500
_after: list[tuple[UUID, int]] = [store.FIRST]
"""The last pull request of the pass before: the next pass goes on after it. A position of this process only, never a
fact: a new process starts at the first pull request."""
_caught_up = [False]
"""Whether the sweep went through every open pull request once in this process (module docstring)."""
LEFT: Turns[tuple[UUID, int]] = Turns(SWEEP_JOB)
"""The pull requests another transaction's lock left over, or a pass that ended early did not reach. Each pass takes
them first, since `_after` has gone on past them, and new ones only up to `SWEEP_LIMIT` together."""
NOTED_LEFT: Turns[Key] = Turns(noted.JOB)
"""`LEFT` of the job `openpulls.step`."""
PASS_LIMIT = 50
"""The most pull requests and the most tasks one pass of `openpulls.step` takes, one page of the stored next steps
(`nextstore.PAGE`); the next pass takes the rest (`_take`). Left-over ones may make it more (`ROOM_PART`)."""
ROOM_PART = 5
"""One fifth of `PASS_LIMIT` is open for what was not left over, so such a pass reads that many more."""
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
    left = list(LEFT.left())
    room = max(0, SWEEP_LIMIT - len(left))
    pulls: list[Key] = []
    if room:
        with transaction(context.pool) as connection:
            pulls = store.candidates(connection, room, _after[0])
    # a full pass goes on after its last pull request; a shorter one reached the end, so the next starts at the first
    whole = len(pulls) < room
    if whole or pulls:
        _after[0] = store.FIRST if whole else pulls[-1]
    counted: dict[str, int] = {}
    caught: list[Key] = []
    due = list(dict.fromkeys([*left, *pulls]))
    _park(context, due, now)
    with LEFT.round() as pass_:
        for repo_id, number in pass_.turns(due):
            seen = noted.DUE.get((repo_id, number))  # asked right before each decision: an event may come meanwhile
            if noted.DUE.parked((repo_id, number)):
                continue  # the job `openpulls.step` decides it with the facts that are being built
            with pass_.step((repo_id, number)) as wait_ms:
                kind = _decide(context, repo_id, number, now, wait_ms, since=(seen,))
                if kind is not None:
                    counted[kind] = counted.get(kind, 0) + 1
                if kind in ORDERS:
                    caught.append((repo_id, number))
    noted.DUE.arm(context.clock())  # the pass took its time, and the wake counts from now
    _log(SWEEP_JOB, counted)
    if caught and _caught_up[0]:
        LOG.warning(
            "openpulls.sweep caught what no event and no deadline brought (a defect of the event path): %s",
            ", ".join(f"repo={repo_id} number={number}" for repo_id, number in caught),
        )
    _caught_up[0] = _caught_up[0] or whole
    return counted


def owed(context: Any, task_ids: Collection[UUID]) -> set[UUID]:
    """Decide at once every pull request whose session is still to be told that the hub no longer leads it, because of
    the tasks `task_ids` (`store.owed`, module docstring); the tasks of those another transaction holds or whose lock
    was not free within a moment, which the caller names again soon. It never raises: a failure is logged, and the
    jobs decide then."""
    if not task_ids or not context.config.features.enabled(OPEN_PULL_GUARD):
        return set()
    try:
        with transaction(context.pool) as connection:
            bound(connection, WAITS_MS[0])
            pulls, devices = store.owed(connection, task_ids)
    except REFUSED:
        return set(task_ids)
    except Exception:
        LOG.exception("openpulls.owed reading the pull requests failed")
        return set()
    effects = Effects()
    for device in devices:
        effects.hint(device, NOTICE_HINT, {})
    effects.flush()
    held: set[UUID] = set()
    refused = 0
    for (repo_id, number), tasks in pulls.items():
        if refused >= REFUSALS:  # as a pass of the sweep: the rest waits with them
            held |= tasks
            continue
        try:
            kind = _decide(context, repo_id, number, context.clock(), WAITS_MS[0])
        except REFUSED:
            refused += 1
            held |= tasks
            continue
        if kind == store.BUSY:
            held |= tasks
        elif kind in ORDERS:
            LOG.info("openpulls.owed repo=%s number=%d %s", repo_id, number, kind)
    return held


def _decide(
    context: Any,
    repo_id: UUID,
    number: int,
    now: datetime,
    wait_ms: int,
    *,
    since: tuple[noted.Deadline | None] | None = None,
) -> str | None:
    """The kind of the decision for one pull request in its own transaction, with what goes out after its commit; None
    for one that failed, which is logged and never stops the others' decisions. A lock held longer than `wait_ms` is
    raised (`LEFT`). The time the decision holds until is kept (`noted.DUE`), for the sweep only while the deadline is
    still the one it saw before (`since`): the job `openpulls.step` may have set a newer one meanwhile."""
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
    why = noted.RETRY if stepped.kind == store.BUSY else None
    if since is None:
        noted.DUE.put((repo_id, number), stepped.due, now, why)
    else:
        noted.DUE.put_since((repo_id, number), since[0], stepped.due, now, why)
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
    " CASE WHEN p.state = 'open' THEN coalesce(" + hubfacts.BUILT_FOR + ", false) ELSE false END,"
    " ARRAY(SELECT a.task_id FROM hub.task_attention a WHERE a.task_id IN (SELECT l.task_id FROM hub.core_pull_task l"
    " WHERE l.repo_id = p.repo_id AND l.number = p.number)"
    " AND (a.reason = ANY(%(reasons)s) OR a.need = ANY(%(reasons)s) OR (a.need IS NULL AND EXISTS (SELECT 1"
    " FROM hub.core_pull_order u JOIN hub.task ut ON ut.id = u.task_id AND ut.state = 'failed'"
    " WHERE u.task_id = a.task_id AND u.kind = 'limit'))))"
    " FROM n JOIN hub.core_pull p ON p.repo_id = n.repo_id AND p.number = n.number"
    " JOIN hub.core_repo r ON r.id = p.repo_id"
    " LEFT JOIN hub.core_pull_shown s ON s.pull_id = p.id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number AND f.head_sha = p.head_sha"
    " ORDER BY p.repo_id, p.number"
)
"""The noted pull requests and the open ones of the noted tasks, by the keys of every row: `core_pull_task_task` and
`core_pull_task_pull` for the links, `session_task` and `operation_task_running` for the work, `core_pull_order_limit`
for the used-up wakes of a failed task."""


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
    built: bool
    """The hub builds facts of it at all (`hubfacts.BUILT_FOR`), so those of its newest change come."""
    resting: Sequence[UUID]
    """The linked tasks whose status names a pull request or could (`attention.PULL_REASONS`), also a failed one that
    says beside its own reason (`need`) that the wakes are used up, or would once an agent has the next step again."""


def _read(connection: Any, keys: Collection[Key], tasks: Collection[UUID]) -> list[_Found]:
    named = {
        "repos": [repo_id for repo_id, _number in keys],
        "numbers": [number for _repo_id, number in keys],
        "tasks": list(tasks),
        "roles": list(watch.WORKING_ROLES),
        "running": list(RUNNING),
        "pending": list(store.PENDING_OPERATIONS),
        "reasons": list(attention.PULL_REASONS),
        "records": review_columns.records(),
    }
    rows = connection.execute(_NOTED, named).fetchall()
    return [
        _Found((row[0], row[1]), row[2], row[3], row[4] is True, row[5] is True, row[6], row[7] is True, row[8])
        for row in rows
    ]


@dataclass(frozen=True)
class _Taken:
    """What one pass of `openpulls.step` looks at (`_take`)."""

    keys: list[Key]
    tasks: list[UUID]
    again: frozenset[Key]
    """Those of `keys` of which nothing is new: only the guard's decision is repeated, which a lock held back. The rest
    was done before, or an event of its own brings it."""
    repeated: frozenset[Key]
    """Those of `keys` whose decision is repeated, whether something is new or not."""


def _take(now: datetime) -> _Taken:
    """At most `PASS_LIMIT` pull requests and as many tasks: the left-over ones first, then those whose time has come,
    then the notes, the oldest first. However many are left over, a part of `PASS_LIMIT` (`ROOM_PART`) is open for
    others, so a lock that stays busy never keeps a new event out. What does not fit stays noted, and the next pass
    follows right after this one."""
    left = list(NOTED_LEFT.left())
    room = max(PASS_LIMIT // ROOM_PART, PASS_LIMIT - len(left))
    ripe = noted.DUE.ripe(now, room)
    pulls, tasks = noted.NOTED.take()
    known = {*left, *ripe}
    new = [key for key in pulls if key not in known]
    fits = max(0, room - len(ripe))
    rest = new[fits:], tasks[fits:]
    if any(rest):
        noted.NOTED.back(*rest)
        wake(noted.JOB, after=noted.AGAIN.total_seconds() if left else SETTLE_S)
    repeated = frozenset([*left, *(key for key, why in ripe.items() if why == noted.RETRY)])
    keys = list(dict.fromkeys([*left, *ripe, *new[:fits]]))
    # a noted task names its pull requests only in the read, so then none is taken for a mere repetition
    again = frozenset[Key]() if tasks[:fits] else repeated.difference(pulls)
    return _Taken(keys, tasks[:fits], again, repeated)


def _judged(context: Any, found: Sequence[_Found], now: datetime) -> list[Key]:
    """The hub's decision of each open pull request a status names, made anew from its present facts (module
    docstring); those whose row another transaction held. One that fails is logged, and the next pass of
    `evaluation.decide` makes it."""
    held: list[Key] = []
    if not context.config.features.enabled(E93_AGENT_DB_AUTHORITY):
        return held
    orgs: set[UUID] = set()
    for each in found:
        if not each.open or each.behind is not None or not each.resting:
            continue
        changed: list[decide.Decision] = []
        try:
            with transaction(context.pool) as connection:
                bound(connection, WAITS_MS[0])
                decide.decide_switched(connection, *each.key, now, context.config.features, told=changed.append)
        except REFUSED:
            held.append(each.key)
        except Exception:
            LOG.exception("openpulls.step judging repo=%s number=%d failed", *each.key)
        else:
            orgs |= {decision.tell for decision in changed if decision.tell is not None}
            for decision in changed:
                decide.stored(decision, context.clock)  # the job does not know when this view reaches its age
    if orgs:
        frames.send(orgs)  # the job `evaluation.decide` finds no change any more, so the pages are told here
    return held


def _tried(what: str, work: Callable[[], object]) -> None:
    """Run one part of a pass of `openpulls.step`. One that fails is logged and costs no other part: what the pass took
    is decided all the same, and the minute passes correct what the part left."""
    try:
        work()
    except Exception:
        LOG.exception("openpulls.step %s failed", what)


def step_noted(context: Any) -> dict[str, int]:
    """One pass of `openpulls.step` (module docstring); the number of the guard's decisions of each kind. What it could
    not read is noted again."""
    now = context.clock()
    taken = _take(now)
    counted: dict[str, int] = {}
    if taken.keys or taken.tasks:
        try:
            with transaction(context.pool) as connection:
                found = _read(connection, taken.keys, taken.tasks)
        except Exception:
            LOG.exception("openpulls.step reading what was noted failed")
            noted.NOTED.back([key for key in taken.keys if key not in taken.again], taken.tasks)
            for key in taken.repeated:  # a note alone would not repeat the decision of a task at work
                noted.DUE.put(key, now + timedelta(seconds=UNREAD_S), now, noted.RETRY)
            wake(noted.JOB, after=UNREAD_S)
            return counted
        new = [each for each in found if each.key not in taken.again]
        held = _judged(context, new, now)
        if held:
            noted.NOTED.back(held, [])
            wake(noted.JOB, after=noted.AGAIN.total_seconds())
        _tried("status", lambda: attention.follow(context, [task_id for each in new for task_id in each.resting]))
        if context.config.features.enabled(OPEN_PULL_GUARD):
            counted = _guarded(context, found, now, taken)
    elif attention.FOLLOWED.left():
        _tried("status", lambda: attention.follow(context, []))
    noted.DUE.arm(context.clock())  # the pass took its time, and the wake counts from now
    _log(noted.JOB, counted)
    return counted


def _facts_until(each: _Found, now: datetime) -> datetime | None:
    """Until when the guard waits for the facts of the newest change of the pull request (module docstring), None when
    it does not: they are there or never come, its task works, or it waited for them as long as it may."""
    if not each.open or each.works or each.behind is None or not each.built or noted.DUE.waited(each.key):
        return None
    until = each.behind + store.GUARD_AFTER
    return until if until > now else None


def _park(context: Any, keys: Sequence[Key], now: datetime) -> None:
    """Keep the wait for the facts again of those of `keys` without any deadline in this process: a restart lost it, or
    another hub took the event. One page per statement; a page that fails is logged, and its pull requests are decided
    without that wait."""
    unknown = [key for key in keys if noted.DUE.get(key) is None]
    for start in range(0, len(unknown), PASS_LIMIT):
        try:
            with transaction(context.pool) as connection:
                found = _read(connection, unknown[start : start + PASS_LIMIT], [])
        except Exception:
            LOG.exception("openpulls.sweep reading which facts are still to come failed")
            continue
        for each in found:
            until = _facts_until(each, now)
            if until is not None:  # an event may have set a deadline meanwhile
                noted.DUE.put_since(each.key, None, until, now, noted.PARKED)


def _guarded(context: Any, found: Sequence[_Found], now: datetime, taken: _Taken) -> dict[str, int]:
    """The guard's decision of each open pull request whose task rests and whose facts are there, never come, or were
    waited for as long as it may (module docstring), and of one whose task works only when it is repeated. The next step
    of those in `taken.again` was worked out before, and the one of a task at work is nobody's to take. Nobody waits for
    the decision of a task at work, so it comes behind all others and never waits for a lock longer than `HOLDING_MS`.
    """
    due: list[_Found] = []
    for each in found:
        until = _facts_until(each, now)
        if until is not None:
            noted.DUE.put(each.key, until, now, noted.PARKED)
        elif each.open and (not each.works or each.key in taken.repeated):
            due.append(each)
        elif each.open:
            noted.DUE.at_work(each.key)
        else:
            noted.DUE.put(each.key, None, now)
    stored = {each.pull_id: each.org_id for each in due if not each.works and each.key not in taken.again}
    if stored:
        _tried("next step", lambda: nextstore.store_now(context, stored))
    counted: dict[str, int] = {}
    at_work = {each.key for each in due if each.works}
    with NOTED_LEFT.round() as pass_:
        for key in pass_.turns((each.key for each in due), last=at_work):
            with pass_.step(key, most_ms=HOLDING_MS if key in at_work else WAITS_MS[-1]) as wait_ms:
                kind = _decide(context, *key, now, wait_ms)
                if kind is not None:
                    counted[kind] = counted.get(kind, 0) + 1
    return counted


JOBS = (
    Job(SWEEP_JOB, SWEEP_INTERVAL_SECONDS, sweep, wakeable=True),
    Job(noted.JOB, SWEEP_INTERVAL_SECONDS, step_noted, wakeable=True),
)
