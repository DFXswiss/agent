"""The job of the guard of open pull requests (ADR-1517): `openpulls.sweep`, every `SWEEP_INTERVAL_SECONDS` while the
switch `open_pull_guard` is on, decides at most `SWEEP_LIMIT` open pull requests per pass (`store.candidates`, going on
after the last one of the pass before), each in a transaction of its own (`store.step`), so it holds no row a request
needs longer than one decision (ADR-1191 section 3). A notice is told to the device of its session after the commit
(the hint `notice_now`, ADR-1316 P4); a started session is placed by the scheduler, whose hint the start sends. A pull
request whose decision fails is logged with its repository and number and its transaction rolled back; the pass goes
on with the next one. While the switch `pull_supervision` is also on, a head the supervision of ADR-1490 woke or
escalated is left to it (rule 5 of `store`).
A decision waits for a lock only for a moment, also for the audit lock an order needs: one left over is rolled back
whole and comes first in a pass that follows soon (`agent_hub.jobs.turns`, ADR-4716 section 7).
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.features import OPEN_PULL_GUARD, PULL_SUPERVISION, RECORDS_DECIDE
from agent_hub.jobs import Job
from agent_hub.jobs.turns import REFUSED, Turns, bound
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.records import kinds
from agent_hub.sessions.effects import Effects

from . import store, wakes

LOG = logging.getLogger("agent_hub.openpulls")
SWEEP_INTERVAL_SECONDS = 60.0
SWEEP_LIMIT = 500
_after: list[tuple[UUID, int]] = [store.FIRST]
"""The last pull request of the pass before: the next pass goes on after it. A position of this process only, never a
fact: a new process starts at the first pull request."""
LEFT: Turns[tuple[UUID, int]] = Turns("openpulls.sweep")
"""The pull requests another transaction's lock left over, or a pass that ended early did not reach. Each pass takes
them beside its own, since `_after` has gone on past them."""


def sweep(context: Any) -> dict[str, int]:
    """One pass (module docstring); the number of decisions of each kind (empty while the switch is off)."""
    if not context.config.features.enabled(OPEN_PULL_GUARD):
        return {}
    now = context.clock()
    with transaction(context.pool) as connection:
        pulls = store.candidates(connection, SWEEP_LIMIT, _after[0])
    # a full pass goes on after its last pull request; a shorter one reached the end, so the next starts at the first
    _after[0] = pulls[-1] if len(pulls) == SWEEP_LIMIT else store.FIRST
    counted: dict[str, int] = {}
    with LEFT.round() as pass_:
        for repo_id, number in pass_.turns([*LEFT.left(), *pulls]):
            with pass_.step((repo_id, number)) as wait_ms:
                kind = _decide(context, repo_id, number, now, wait_ms)
                if kind is not None:
                    counted[kind] = counted.get(kind, 0) + 1
    told = (store.NOTICE, store.START, store.GAVE_UP, wakes.LIMIT, wakes.UNHEARD)
    ordered = {kind: count for kind, count in counted.items() if kind in told}
    if ordered:
        LOG.info("openpulls.sweep %s", " ".join(f"{kind}={count}" for kind, count in sorted(ordered.items())))
    return counted


def _decide(context: Any, repo_id: UUID, number: int, now: datetime, wait_ms: int) -> str | None:
    """The kind of the decision for one pull request in its own transaction, with what goes out after its commit; None
    for one that failed, which is logged and never stops the others' decisions. A lock held longer than `wait_ms` is
    raised (`LEFT`)."""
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
        LOG.exception("openpulls.sweep repo=%s number=%d failed", repo_id, number)
        return None
    if stepped.device is not None:
        effects.hint(stepped.device, NOTICE_HINT, {})
    effects.flush()
    return stepped.kind


JOBS = (Job("openpulls.sweep", SWEEP_INTERVAL_SECONDS, sweep, wakeable=True),)
