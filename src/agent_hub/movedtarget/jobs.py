"""The job of the moved-target check (ADR-497; ADR-1316 P9, decision D-5): `movedtarget.decide`, every
`DECIDE_INTERVAL_SECONDS`, decides at most `DECIDE_LIMIT` undecided cases, oldest first after the last case of the pass
before (`store.undecided` with the cursor `_after`, as `openpulls.sweep` goes on after its last pull request), each in
a transaction of its own (`store.decide`), so it holds nothing a request needs longer than one decision (ADR-1191
section 3). A full pass goes on after its last case; a shorter one reached the end, so the next starts at the first
again. So cases that wait for the hub's pull request state (`store.UNKNOWN`) and stay undecided never hold up newer
ones, however many they are. An answer it orders is told to the session's device after the commit (the hint
`notice_now`, ADR-1316 P4). A case whose decision fails is logged with its ID and rolled back; the pass goes on with
the next one, and a later pass takes it again.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.sessions.effects import Effects

from . import store

LOG = logging.getLogger("agent_hub.movedtarget")
DECIDE_INTERVAL_SECONDS = 30.0
DECIDE_LIMIT = 200
_after: list[tuple[datetime, UUID]] = [store.FIRST]
"""The last case of the pass before: the next pass goes on after it. A position of this process only, never a fact: a
new process starts at the first case."""


def decide_pass(context: Any) -> dict[str, int]:
    """One pass (module docstring); the number of decisions per event or reason."""
    now = context.clock()
    with transaction(context.pool) as connection:
        cases = store.undecided(connection, now, DECIDE_LIMIT, _after[0])
    _after[0] = (cases[-1].at, cases[-1].id) if len(cases) == DECIDE_LIMIT else store.FIRST
    counted: dict[str, int] = {}
    for case in cases:
        effects = Effects()
        try:
            with transaction(context.pool) as connection:
                decided = store.decide(connection, case, now)
        except Exception:  # one case's failure never stops the others
            LOG.exception("movedtarget.decide case=%s failed", case.id)
            continue
        if decided.event == store.ORDERED and decided.device is not None:
            effects.hint(decided.device, NOTICE_HINT, {})
        effects.flush()
        key = decided.event if decided.event == store.ORDERED else (decided.reason or "none")
        counted[key] = counted.get(key, 0) + 1
    if counted:
        LOG.info("movedtarget.decide %s", " ".join(f"{key}={count}" for key, count in sorted(counted.items())))
    return counted


JOBS = (Job("movedtarget.decide", DECIDE_INTERVAL_SECONDS, decide_pass),)
