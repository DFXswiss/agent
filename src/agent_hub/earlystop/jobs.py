"""The job of the early-stop check (pull request #2194): `earlystop.decide`, every `DECIDE_INTERVAL_SECONDS` while the
switch `work_through` is on, decides at most `DECIDE_LIMIT` undecided cases, oldest first after the last case of the
pass before (`store.undecided` with the cursor `_after`, as `movedtarget.decide` goes on), each in a transaction of its
own (`store.decide`), so it holds nothing a request needs longer than one decision (ADR-1191 section 3). A continuation
it orders is told to the session's device after the commit (the hint `notice_now`, ADR-1316 P4). A case whose decision
fails is logged with its ID and rolled back; the pass goes on with the next one, and a later pass takes it again. A
case whose session's lock another decision holds (`store.Decided.locked`, ADR-2194 point 17) is neither decided nor
failed and not counted: it stays undecided, and a later pass reads it again (`store.undecided` starts at the first case
once it reached the end). Every pass logs its decisions per event or reason (`earlystop.decide ordered=1 limit=1 ...`);
the audit `session.early_stop` keeps each one. Off, the job reads nothing and writes nothing.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.features import WORK_THROUGH
from agent_hub.jobs import Job
from agent_hub.movedtarget import jobs as moved_jobs
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.sessions.effects import Effects

from . import store

LOG = logging.getLogger("agent_hub.earlystop")
DECIDE_INTERVAL_SECONDS = moved_jobs.DECIDE_INTERVAL_SECONDS
"""The interval of the moved-target check's decisions: the same job, a hub job that decides the cases of a guest's
reports of turn ends (REVIEW.md, "Behavior that differs does not make a different job")."""
DECIDE_LIMIT = moved_jobs.DECIDE_LIMIT
"""The cases one pass decides at most, the moved-target check's bound of the same job."""
_after: list[tuple[datetime, UUID]] = [store.FIRST]
"""The last case of the pass before: the next pass goes on after it. A position of this process only, never a fact: a
new process starts at the first case."""


def decide_pass(context: Any) -> dict[str, int]:
    """One pass (module docstring); the number of decisions per event or reason."""
    switches = context.config.features
    if switches is None or not switches.enabled(WORK_THROUGH):
        return {}
    now = context.clock()
    with transaction(context.pool) as connection:
        cases, _after[0] = store.undecided(connection, now, DECIDE_LIMIT, _after[0])
    counted: dict[str, int] = {}
    for case in cases:
        effects = Effects()
        try:
            with transaction(context.pool) as connection:
                decided = store.decide(connection, case, now)
        except Exception:  # one case's failure never stops the others
            LOG.exception("earlystop.decide case=%s failed", case.id)
            continue
        if decided.locked:
            continue  # another decision of the session holds its lock: still undecided, a later pass reads it again
        if decided.event == store.ORDERED and decided.device is not None:
            effects.hint(decided.device, NOTICE_HINT, {})
        effects.flush()
        key = decided.event if decided.event == store.ORDERED else (decided.reason or "none")
        counted[key] = counted.get(key, 0) + 1
    if counted:
        LOG.info("earlystop.decide %s", " ".join(f"{key}={count}" for key, count in sorted(counted.items())))
    return counted


JOBS = (Job("earlystop.decide", DECIDE_INTERVAL_SECONDS, decide_pass),)
