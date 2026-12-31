"""The stored next step, facts and figures of every open pull request (ADR-3368, ADR-1516 section 13, KONZEPT E-101):
the job `coordinator.next_steps`.

Every `INTERVAL_SECONDS` it works out what happens next on each open pull request of the central state
(`agent_hub.coordinator.nextstep`) and stores the answer, exactly as the list of every open pull request shows it
(`agent_hub.pulls.every`), in one row with the facts the list and the figures of the page take
(`agent_hub.pulls.shown`). `hub.core_pull_next`, where the release before stored it, is no longer written or read: a
hub of that release still writes it during a deployment, and its answer must never stand beside newer facts. At its
end it settles the figures of each organization with an overview setting. The request reads those rows and works out
nothing. The answer changes with the coordinator's state, the sessions, the operations, the checks and the merge
requests of a pull request, and with the time alone (a wait whose bound passed), so a pass looks at all of them instead
of following each write.

A pass goes through the pull requests in pages of `PAGE`, each in a transaction of its own, so it holds nothing a
request needs for longer than one page (ADR-1191 section 3). The transaction is `REPEATABLE READ`, so the facts and the
step of a row are of one snapshot of the database: a push between two of its statements never gives the facts of one
head and the step of another. It begins only once the lock of its organizations is held (`_written`, `shown.held`), so
that snapshot holds everything another hub stored of them, the setting's state included. Where another hub holds that
lock, it waits in no statement: after `PAUSE_SECONDS` it tries again. After `ATTEMPTS` tries the page waits for the next
pass, while the other hub writes the same answers.

It writes a row only when its answer changed, and tells the browsers of the organization after the commit (the frame
`pulls`). A page that fails is taken again one pull request at a time, so one that cannot be worked out keeps its last
answer and holds back no other. A page the database refused, for example for a deadlock, waits for the next pass, and
the pages after it go on; only a lost connection ends the pass (`_lost`). An organization with a repository of its
setting of which a pass could not work out every pull request keeps its `counted_at`, so its figures never look checked
when they were not; the other organizations' moves on. While that lasts longer than `shown.STALE_SECONDS` the repository
has no current count any more, so no kept answer is shown as a present one without an end, and one without a current
count gets it only from a pass that worked out all of it (`shown.settle`). A pull
request that is no longer open keeps its last row, no longer counted: no page lists it, and nothing is deleted.
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub import features
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.pulls import frames, overview, shown

from . import nextstep

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.coordinator")
INTERVAL_SECONDS = 5.0
PAGE = 50
GONE = frozenset({"53300", "57P01", "57P02", "57P03"})
"""The states of a server that ends its connections or takes none: too many of them, a shutdown, a crash, a start."""
ATTEMPTS = 3
"""How often a transaction runs that another writer overtook or held up, before its page waits for the next pass."""
PAUSE_SECONDS = 0.1
"""Before the next try where another hub holds the lock: longer than one page of it takes, and outside a transaction."""
OPEN: LiteralString = "SELECT id, org_id FROM hub.core_pull WHERE state = 'open' ORDER BY id"
ORGS: LiteralString = "SELECT org_id FROM hub.core_pull_overview ORDER BY org_id"


Kept = tuple[dict[UUID, UUID], set[UUID]]
"""What a page stored: the organization of each pull request of which something changed, by its ID, and every pull
request that was worked out, changed or not (`shown.settle`)."""


def keep(connection: Connection, pulls: Sequence[UUID], now: datetime, *, records: bool) -> Kept:
    """Work out and store the answers and the facts of `pulls` as they stand at `now`; one that is no longer open is not
    worked out. `records` is the switch `records_decide` (`review_source.params`). The caller holds the lock of their
    organizations and gives one snapshot (`_written`)."""
    facts = shown.facts(connection, pulls, records=records, now=now)
    found = nextstep.read(connection, facts, now)
    steps = {
        ident: shown.Step(
            actor=nextstep.actor(
                found[ident].work,
                ready=item.ready,
                release=item.release,
                task=item.task is not None,
                held=item.hold is not None,
            ),
            work=found[ident].work,
            outside=found[ident].outside,
            wgs=found[ident].wgs,
        )
        for ident, item in facts.items()
    }
    return shown.store(connection, facts, steps, now), set(facts)


def _lost(error: Exception) -> bool:
    """Whether the connection broke or none is to be had, so no other page can be worked out either. An operational
    error is that without a state of the server, with one of the class 08 or with one of `GONE`; a deadlock, a lock or
    a statement that timed out concerns its own page alone."""
    if not isinstance(error, psycopg.OperationalError):
        return False
    return error.sqlstate is None or error.sqlstate.startswith("08") or error.sqlstate in GONE


def _pause() -> None:
    time.sleep(PAUSE_SECONDS)


def _written[T](context: Any, orgs: Collection[UUID], work: Callable[[Connection], T]) -> T:
    """`work` in one transaction that reads one snapshot, taken while the figures of `orgs` are held (`shown.held`): it
    holds what every other writer of them committed, and none commits before this one ended. While another hub holds
    them it pauses and tries again, without a transaction; no statement waits for that hub. A write PostgreSQL refuses
    for a change since the snapshot, which no writer that holds them makes, runs again with a new one."""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with context.pool.connection() as connection, shown.held(connection, orgs), connection.transaction():
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                connection.execute(overview.NO_JIT)  # the statements probe per task, never compiled (ADR-1191 V47)
                return work(connection)
        except (psycopg.errors.SerializationFailure, shown.Contended) as error:
            if attempt == ATTEMPTS:
                raise
            if isinstance(error, shown.Contended):
                _pause()  # nothing is held meanwhile, neither a lock nor a connection
    raise AssertionError  # every attempt returned or raised


def _page(context: Any, pulls: Mapping[UUID, UUID]) -> Kept:
    """One page in a transaction of its own (module docstring): `pulls` are the organization of each of its pull
    requests, by their ID. What `keep` answers of those that could be worked out."""
    records = context.config.features.enabled(features.RECORDS_DECIDE)
    idents = list(pulls)
    try:
        return _written(
            context, set(pulls.values()), lambda found: keep(found, idents, context.clock(), records=records)
        )
    except shown.Contended:
        return {}, set()  # another hub writes them now: this one's figures count as checked with a later pass
    except Exception as error:
        if _lost(error):
            raise  # the database, not a pull request: the next pass tries again
        LOG.exception("coordinator.next_steps failed for %d pull requests from %s on", len(pulls), next(iter(pulls)))
        if len(pulls) == 1 or isinstance(error, psycopg.OperationalError):
            return {}, set()  # a lock or a time limit: the page waits for the next pass, not 50 more such statements
        found: dict[UUID, UUID] = {}
        worked: set[UUID] = set()
        for pull, org in pulls.items():
            one, done = _page(context, {pull: org})
            found, worked = {**found, **one}, worked | done
        return found, worked


def _settle(context: Any, org: UUID, worked: Collection[UUID]) -> None:
    """The end of the pass for one organization (`shown.settle`), in a transaction of its own; `worked` are its pull
    requests the pass worked out."""
    try:
        changed = _written(
            context, [org], lambda connection: shown.settle(connection, org, context.clock(), worked=worked)
        )
    except shown.Contended:
        return  # the other hub settles them
    except Exception as error:
        if _lost(error):
            raise
        LOG.exception("coordinator.next_steps could not settle the figures of organization %s", org)
        return
    if changed:
        frames.send([org])


def run_job(context: Any) -> int:
    """One pass of the job (module docstring); the number of pull requests of which something changed."""
    with transaction(context.pool) as connection:
        pulls = connection.execute(OPEN).fetchall()
        orgs = [row[0] for row in connection.execute(ORGS).fetchall()]
    changed: set[UUID] = set()
    worked: defaultdict[UUID, set[UUID]] = defaultdict(set)
    for start in range(0, len(pulls), PAGE):
        page = dict(pulls[start : start + PAGE])
        found, done = _page(context, page)
        frames.send(found.values())
        changed |= set(found)
        for pull in done:
            worked[page[pull]].add(pull)
    for org in orgs:
        _settle(context, org, worked[org])
    return len(changed)


JOB = Job("coordinator.next_steps", INTERVAL_SECONDS, run_job)
