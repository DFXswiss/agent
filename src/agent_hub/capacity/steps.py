"""The steps of one round of the job `capacity.rebalance` (ADR-1191, rule E-87; ML-14 of ADR-2020).

Every step - the clearing of one unanswered mark, the queue rule for one stuck start, the release of one main session
on a short device, one balancing move - runs in a transaction of its own (`Steps.run`) and takes the global audit lock
only with a try (`audit.chain.try_audit_lock`), so no statement of the job waits for another transaction. While
another transaction holds the lock the step is rolled back (`AuditHeld`) and tried again in a new transaction after
`RETRY_PAUSE_SECONDS`, for at most `STEP_RETRY_SECONDS` per step and `ROUND_RETRY_SECONDS` for all steps of the round
together; the pause is no statement and holds no lock or connection. A step that still finds the lock held is skipped
- counted per kind (`SKIPPED`, the log line `metric agent_capacity_rebalance_skipped_total step=<kind>`) - and the
round goes on with the next item; the next round, `rebalance.INTERVAL_SECONDS` later, takes it again. So a hold of the
audit lock up to about a second never costs a step its round, a longer one costs it only that round, and the round
ends within `ROUND_RETRY_SECONDS` plus its own statements, well inside the job's interval.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import psycopg

from agent_hub.audit.chain import AuditHeld
from agent_hub.db.pool import transaction
from agent_hub.sessions.effects import Effects

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.capacity")
METRIC = "agent_capacity_rebalance_skipped_total"
RETRY_PAUSE_SECONDS = 0.010
"""The pause before a step whose audit lock was held is tried again (module docstring)."""
STEP_RETRY_SECONDS = 1.0
"""How long one step is tried again at most: about twice the holds of the audit lock the timing test makes."""
ROUND_RETRY_SECONDS = 5.0
"""How long all steps of one round are tried again together at most: a third of the job's interval of 15 s."""
SKIPPED: Counter[str] = Counter()
"""The steps skipped in this process since its start, per kind (module docstring)."""
_lock = threading.Lock()


@dataclass
class Steps:
    """The steps of one round (module docstring): `deadline` ends the round's retries (`time.monotonic`)."""

    pool: Any
    deadline: float
    skipped: Counter[str] = field(default_factory=Counter)
    """The steps of this round that were skipped, per kind."""

    @classmethod
    def round(cls, pool: Any) -> Steps:
        """The steps of a round that begins now."""
        return cls(pool, time.monotonic() + ROUND_RETRY_SECONDS)

    def run[T](self, kind: str, work: Callable[[Connection, Effects], T], default: T) -> T:
        """`work` in a transaction of its own, its effects sent after the commit; again in a new transaction while the
        audit lock is held (`AuditHeld`), within the step's and the round's retry time; `default` for a step skipped."""
        until = min(time.monotonic() + STEP_RETRY_SECONDS, self.deadline)
        while True:
            effects = Effects()
            try:
                with transaction(self.pool) as connection:
                    found = work(connection, effects)
            except AuditHeld:
                if time.monotonic() + RETRY_PAUSE_SECONDS > until:
                    self._skip(kind)
                    return default
                time.sleep(RETRY_PAUSE_SECONDS)
                continue
            effects.flush()
            return found

    def _skip(self, kind: str) -> None:
        self.skipped[kind] += 1
        with _lock:
            SKIPPED[kind] += 1
        LOG.info("metric %s step=%s", METRIC, kind)
