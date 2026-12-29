"""The stored next step, facts and figures of every open pull request (ADR-3368, ADR-1516 section 13, KONZEPT E-101):
the job `coordinator.next_steps`.

Every `INTERVAL_SECONDS` it works out what happens next on each open pull request of the central state
(`agent_hub.coordinator.nextstep`) and stores the answer in `hub.core_pull_next`, exactly as the list of every open
pull request shows it (`agent_hub.pulls.every`), and beside it, in the same transaction, the facts the list and the
figures of the page take (`agent_hub.pulls.shown`). At its end it settles the figures of each organization with an
overview setting. The request reads those rows and works out nothing. The answer changes
with the coordinator's state, the sessions, the operations, the checks and the merge requests of a pull request, and
with the time alone (a wait whose bound passed), so a pass looks at all of them instead of following each write.

A pass goes through the pull requests in pages of `PAGE`, each in a transaction of its own, so it holds nothing a
request needs for longer than one page (ADR-1191 section 3). The transaction is `REPEATABLE READ` and takes the lock of
its organizations first (`_written`), so the facts and the step of a row are of one snapshot of the database: a push
between two of its statements never gives the facts of one head and the step of another. Where another hub wrote one of
its rows since that snapshot, PostgreSQL refuses the older write, and the page is read again in a new one, at most
`ATTEMPTS` times.

It writes a row only when its answer changed, and tells the browsers of the organization after the commit (the frame
`pulls`). A page that fails is taken again one pull request at a time, so one that cannot be worked out keeps its last
answer and holds back no other. A page the database refused, for example for a deadlock, waits for the next pass, and
the pages after it go on; only a lost connection ends the pass (`_lost`). An organization of which a pass could not work
out every pull request keeps its `counted_at`, so its figures never look checked when they were not; the other
organizations' moves on. A pull request that is no longer open keeps its last row, no longer counted: no page lists it,
and nothing is deleted.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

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
"""How often a transaction runs whose snapshot another writer overtook, before its page waits for the next pass."""
OPEN: LiteralString = "SELECT id, org_id FROM hub.core_pull WHERE state = 'open' ORDER BY id"
ORGS: LiteralString = "SELECT org_id FROM hub.core_pull_overview ORDER BY org_id"
KEEP: LiteralString = (
    "INSERT INTO hub.core_pull_next AS n (pull_id, org_id, wgs, work, outside, changed_at)"
    " SELECT p.id, p.org_id, ARRAY(SELECT w.wg::uuid FROM jsonb_array_elements_text(v.value -> 'wgs') AS w(wg)),"
    " v.value -> 'work', v.value -> 'outside', %(now)s"
    " FROM jsonb_each(%(rows)s) AS v JOIN hub.core_pull p ON p.id = v.key::uuid ORDER BY p.id"
    " ON CONFLICT (pull_id) DO UPDATE SET wgs = EXCLUDED.wgs, work = EXCLUDED.work, outside = EXCLUDED.outside,"
    " changed_at = EXCLUDED.changed_at"
    " WHERE (n.wgs, n.work, n.outside) IS DISTINCT FROM (EXCLUDED.wgs, EXCLUDED.work, EXCLUDED.outside)"
    " RETURNING n.pull_id, n.org_id"
)
"""The answers of a page, each written only when it changed; in the order of their IDs, so two hubs never wait for each
other in a circle."""


def keep(connection: Connection, pulls: Sequence[UUID], now: datetime, *, records: bool) -> dict[UUID, UUID]:
    """Work out and store the answers and the facts of `pulls` as they stand at `now`; the organization of each pull
    request of which something changed, by its ID. `records` is the switch `records_decide` (`review_source.params`).
    The caller holds the lock of their organizations and gives one snapshot (`_written`)."""
    facts = shown.facts(connection, pulls, records=records)
    found = nextstep.read(connection, facts, now)
    rows = {
        str(ident): {"wgs": [str(wg) for wg in answer.wgs], "work": answer.work, "outside": answer.outside}
        for ident, answer in found.items()
    }
    actors = {
        ident: nextstep.actor(
            found[ident].work, ready=item.ready, release=item.release, task=item.task is not None
        )
        for ident, item in facts.items()
    }
    changed: dict[UUID, UUID] = dict(connection.execute(KEEP, {"rows": Jsonb(rows), "now": now}).fetchall())
    return {**changed, **shown.store(connection, facts, actors, now)}


def _lost(error: Exception) -> bool:
    """Whether the connection broke or none is to be had, so no other page can be worked out either. An operational
    error is that without a state of the server, with one of the class 08 or with one of `GONE`; a deadlock, a lock or
    a statement that timed out concerns its own page alone."""
    if not isinstance(error, psycopg.OperationalError):
        return False
    return error.sqlstate is None or error.sqlstate.startswith("08") or error.sqlstate in GONE


def _written[T](context: Any, orgs: Collection[UUID], work: Callable[[Connection], T]) -> T:
    """`work` in one transaction that reads one snapshot and holds the figures of `orgs` (`shown.lock`) before it reads
    anything. The snapshot is the one of its first statement, that lock: a writer that waited for it still sees the
    rows of before, and PostgreSQL refuses to write over what the other one stored meanwhile. Then it runs again with a
    new snapshot, so the older facts are never stored."""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with transaction(context.pool) as connection:
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                connection.execute(overview.NO_JIT)  # the statements probe per task, never compiled (ADR-1191 V47)
                shown.lock(connection, orgs)
                return work(connection)
        except psycopg.errors.SerializationFailure:
            if attempt == ATTEMPTS:
                raise
    raise AssertionError  # every attempt returned or raised


def _page(context: Any, pulls: Mapping[UUID, UUID]) -> tuple[dict[UUID, UUID], set[UUID]]:
    """One page in a transaction of its own (module docstring): `pulls` are the organizations of its pull requests, by
    their ID. What `keep` answers, and the organizations of the pull requests that could not be worked out."""
    records = context.config.features.enabled(features.RECORDS_DECIDE)
    orgs, idents = set(pulls.values()), list(pulls)
    try:
        return _written(context, orgs, lambda found: keep(found, idents, context.clock(), records=records)), set()
    except Exception as error:
        if _lost(error):
            raise  # the database, not a pull request: the next pass tries again
        LOG.exception("coordinator.next_steps failed for %d pull requests from %s on", len(pulls), next(iter(pulls)))
        if len(pulls) == 1 or isinstance(error, psycopg.OperationalError):
            return {}, orgs  # a lock or a time limit: the page waits for the next pass, not 50 more such statements
        found: dict[UUID, UUID] = {}
        failed: set[UUID] = set()
        for pull, org in pulls.items():
            one, without = _page(context, {pull: org})
            found, failed = {**found, **one}, failed | without
        return found, failed


def _settle(context: Any, org: UUID, *, checked: bool) -> None:
    """The end of the pass for one organization (`shown.settle`), in a transaction of its own."""
    try:
        changed = _written(
            context, [org], lambda connection: shown.settle(connection, org, context.clock(), checked=checked)
        )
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
    failed: set[UUID] = set()
    for start in range(0, len(pulls), PAGE):
        found, without = _page(context, dict(pulls[start : start + PAGE]))
        frames.send(found.values())
        changed |= set(found)
        failed |= without
    for org in orgs:
        _settle(context, org, checked=org not in failed)
    return len(changed)


JOB = Job("coordinator.next_steps", INTERVAL_SECONDS, run_job)
