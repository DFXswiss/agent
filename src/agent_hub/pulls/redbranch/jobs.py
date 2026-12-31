"""The job `pulls.red_branches` (ADR-4679): judges the listed branches from what the hub stores.

An event is the trigger: a pass the announcement of a push, a check or a list woke (`told.announce`) judges the branches
of these repositories alone. Behind it, every `SWEEP_SECONDS` a pass judges every branch the hub follows, because a row
of a list expires, a run gets stuck and a cancelled one stays alone without any event; it also finds what an
announcement lost with a restart.

Each branch is judged in a transaction of its own. One that fails is logged and the pass goes on; the next sweep judges
it again.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.pulls import frames
from agent_hub.pulls.redbranch import store, told

LOG = logging.getLogger("agent_hub.pulls")
SWEEP_SECONDS = 60.0


class Passes:
    """The passes of the hub process, with the time of the last sweep."""

    def __init__(self) -> None:
        self.swept_at: datetime | None = None

    def run(self, context: Any) -> int:
        """One pass (module docstring); the number of branches judged."""
        now = context.clock()
        repos: list[UUID] | None = sorted(told.TOLD.take())
        sweep = self.swept_at is None or now - self.swept_at >= timedelta(seconds=SWEEP_SECONDS)
        changed: set[UUID] = set()
        if sweep:
            self.swept_at, repos = now, None
            with transaction(context.pool) as connection:
                changed |= store.close_unlisted(connection, now)
        with transaction(context.pool) as connection:
            branches = store.followed(connection, repos)
        for branch in branches:
            try:
                with transaction(context.pool) as connection:
                    org = store.step(connection, branch, context.clock())
            except Exception:
                LOG.exception("pulls.red_branches branch=%s not judged", branch)
                continue
            if org is not None:
                changed.add(org)
        if changed:
            frames.send(sorted(changed, key=str))
        return len(branches)


PASSES = Passes()


def run_job(context: Any) -> int:
    return PASSES.run(context)


JOB = Job(told.JOB, SWEEP_SECONDS, run_job, initial_delay_seconds=SWEEP_SECONDS, wakeable=True)
