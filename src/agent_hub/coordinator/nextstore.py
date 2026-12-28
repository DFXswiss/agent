"""The stored next step of every open pull request (ADR-3368, KONZEPT E-101): the job `coordinator.next_steps`.

Every `INTERVAL_SECONDS` it works out what happens next on each open pull request of the central state
(`agent_hub.coordinator.nextstep`) and stores the answer in `hub.core_pull_next`, exactly as the list of every open
pull request shows it (`agent_hub.pulls.every`). The request reads that row and works out nothing. The answer changes
with the coordinator's state, the sessions, the operations, the checks and the merge requests of a pull request, and
with the time alone (a wait whose bound passed), so a pass looks at all of them instead of following each write.

A pass goes through the pull requests in pages of `PAGE`, each in a transaction of its own, so it holds nothing a
request needs for longer than one page (ADR-1191 section 3). It writes a row only when its answer changed, and tells
the browsers of the organization after the commit (the frame `pulls`). A page that fails is taken again one pull
request at a time, so one that cannot be worked out keeps its last answer and holds back no other. A page the database
refused, for example for a deadlock, waits for the next pass, and the pages after it go on; only a lost connection ends
the pass (`_lost`). A pull request that is no longer open keeps its last row: no page lists it, and nothing is deleted.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub import features
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.pulls import every, frames, overview, review_source

from . import nextstep

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.coordinator")
INTERVAL_SECONDS = 5.0
PAGE = 50
GONE = frozenset({"53300", "57P01", "57P02", "57P03"})
"""The states of a server that ends its connections or takes none: too many of them, a shutdown, a crash, a start."""
OPEN: LiteralString = "SELECT id FROM hub.core_pull WHERE state = 'open' ORDER BY id"
READY: LiteralString = (
    "SELECT p.id, "
    + every.RANK
    + " = %(ready)s FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    + every.SHOWN_JOIN
    + " WHERE p.id = ANY(%(ids)s) AND p.state = 'open'"
)
"""The open ones among the pull requests, each with whether the list shows it as `ready`."""
KEEP: LiteralString = (
    "INSERT INTO hub.core_pull_next AS n (pull_id, org_id, wgs, work, outside, changed_at)"
    " SELECT p.id, p.org_id, ARRAY(SELECT w.wg::uuid FROM jsonb_array_elements_text(v.value -> 'wgs') AS w(wg)),"
    " v.value -> 'work', v.value -> 'outside', %(now)s"
    " FROM jsonb_each(%(rows)s) AS v JOIN hub.core_pull p ON p.id = v.key::uuid ORDER BY p.id"
    " ON CONFLICT (pull_id) DO UPDATE SET wgs = EXCLUDED.wgs, work = EXCLUDED.work, outside = EXCLUDED.outside,"
    " changed_at = EXCLUDED.changed_at"
    " WHERE (n.wgs, n.work, n.outside) IS DISTINCT FROM (EXCLUDED.wgs, EXCLUDED.work, EXCLUDED.outside)"
    " RETURNING n.org_id"
)
"""The answers of a page, each written only when it changed; in the order of their IDs, so two hubs never wait for each
other in a circle."""


def keep(connection: Connection, pulls: Sequence[UUID], now: datetime, *, records: bool) -> list[UUID]:
    """Work out and store the answers of `pulls` as they stand at `now`; the organization of each that changed.
    `records` is the switch `records_decide` (`review_source.params`)."""
    connection.execute(overview.NO_JIT)  # the statements probe per task and are never compiled (ADR-1191 V47)
    asked = {"ids": list(pulls), "ready": every.STATES.index("ready") + 1, **review_source.params(records)}
    ready = {ident: bool(shown) for ident, shown in connection.execute(READY, asked)}
    found = nextstep.read(connection, ready, now)
    rows = {
        str(ident): {"wgs": [str(wg) for wg in shown.wgs], "work": shown.work, "outside": shown.outside}
        for ident, shown in found.items()
    }
    return [org for (org,) in connection.execute(KEEP, {"rows": Jsonb(rows), "now": now})]


def _lost(error: Exception) -> bool:
    """Whether the connection broke or none is to be had, so no other page can be worked out either. An operational error
    is that without a state of the server, with one of the class 08 or with one of `GONE`; a deadlock, a lock or a
    statement that timed out concerns its own page alone."""
    if not isinstance(error, psycopg.OperationalError):
        return False
    return error.sqlstate is None or error.sqlstate.startswith("08") or error.sqlstate in GONE


def _page(context: Any, pulls: Sequence[UUID]) -> list[UUID]:
    """One page in a transaction of its own (module docstring); the organization of each answer that changed."""
    records = context.config.features.enabled(features.RECORDS_DECIDE)
    try:
        with transaction(context.pool) as connection:
            return keep(connection, pulls, context.clock(), records=records)
    except Exception as error:
        if _lost(error):
            raise  # the database, not a pull request: the next pass tries again
        LOG.exception("coordinator.next_steps failed for %d pull requests from %s on", len(pulls), pulls[0])
        if len(pulls) == 1 or isinstance(error, psycopg.OperationalError):
            return []  # a lock or a time limit: the page waits for the next pass, instead of 50 more such statements
        return [org for pull in pulls for org in _page(context, [pull])]


def run_job(context: Any) -> int:
    """One pass of the job (module docstring); the number of answers that changed."""
    with transaction(context.pool) as connection:
        pulls = [row[0] for row in connection.execute(OPEN).fetchall()]
    changed: list[UUID] = []
    for start in range(0, len(pulls), PAGE):
        found = _page(context, pulls[start : start + PAGE])
        frames.send(found)
        changed += found
    return len(changed)


JOB = Job("coordinator.next_steps", INTERVAL_SECONDS, run_job)
