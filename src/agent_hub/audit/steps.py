"""The audited steps of a job that waits for no lock another transaction holds (ADR-1191 section 3).

Every audited write of the hub holds the global audit lock to its commit, so a job that waits for it has statements as
long as the holds of all others, and it stands in the queue before the requests. Each step of such a job runs in a
transaction of its own (`Steps.run`) inside `agent_hub.audit.chain.trying_audit_lock`: whatever it calls only tries the
lock. While another transaction holds it the step is rolled back (`AuditHeld`) and tried again after
`RETRY_PAUSE_SECONDS`, for at most `STEP_RETRY_SECONDS` per step and `PASS_RETRY_SECONDS` for all steps of a pass
together; the pause is no statement and holds no lock or connection. A step that still finds the lock held is left to
the job's next pass and counted (the log line `metric agent_audit_steps_held_total job=<name>`), so a step must be one
the next pass finds again. The pattern is that of `agent_hub.capacity.steps`.

A step reads what it can before its first audited write, so it holds the lock only from there to its commit, and a job
first asks without the lock whether there is anything to write at all."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import psycopg

from agent_hub.audit.chain import AuditHeld, trying_audit_lock
from agent_hub.db.pool import transaction

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.audit")
METRIC = "agent_audit_steps_held_total"
RETRY_PAUSE_SECONDS = 0.010
"""The pause before a step whose audit lock was held is tried again (as `operations.expire`)."""
STEP_RETRY_SECONDS = 1.0
"""How long one step is tried again at most: longer than the longest wait for the lock measured in production (928 ms,
2026-12-27)."""
PASS_RETRY_SECONDS = 10.0
"""How long all steps of one pass are tried again together at most: a sixth of the interval of the jobs that use it."""


@dataclass
class Steps:
    """The steps of one pass of the job `job` (module docstring)."""

    pool: Any
    job: str
    deadline: float = field(default_factory=lambda: time.monotonic() + PASS_RETRY_SECONDS)
    """When the pass stops trying again (`time.monotonic`); after it each step tries once."""
    held: int = 0
    """The steps of this pass left to the next one."""

    def run[T](self, work: Callable[[Connection], T], default: T) -> T:
        """`work` in a transaction of its own that only tries the audit lock; `default` for a step left to the next
        pass. What `work` sends after the commit it must build anew in each call."""
        until = min(time.monotonic() + STEP_RETRY_SECONDS, self.deadline)
        while True:
            try:
                with transaction(self.pool) as connection, trying_audit_lock(connection):
                    return work(connection)
            except AuditHeld:
                if time.monotonic() + RETRY_PAUSE_SECONDS > until:
                    self.held += 1
                    LOG.info("metric %s job=%s", METRIC, self.job)
                    return default
            time.sleep(RETRY_PAUSE_SECONDS)
