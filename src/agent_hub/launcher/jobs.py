"""The job of the launcher's order queue (ADR-2020 section 4, ML-03): `launcher.expire`, every
`EXPIRE_INTERVAL_SECONDS`, ends the queued orders whose time to begin passed more than `orders.RESULT_GRACE_S` ago
(`orders.expire`), in batches of `orders.SWEEP_LIMIT` per transaction, at most `ROUNDS` batches per pass, each batch
locked with `SKIP LOCKED`, so it never waits for a request's row (ADR-1191 section 3), and its audit rows never wait
for the global audit lock either (`orders._record`: appended at once while the lock is free, else stored to wait for
their place). Nothing runs while the feature `vm_launcher` is off."""

from __future__ import annotations

import logging
from typing import Any

from agent_hub.features import VM_LAUNCHER
from agent_hub.jobs import Job

from . import orders

LOG = logging.getLogger("agent_hub.launcher")
EXPIRE_INTERVAL_SECONDS = 60.0
ROUNDS = 10
"""Batches of one pass at most; the rest waits for the next pass."""


def expire(context: Any) -> int:
    """One pass; the number of orders it ended (logged when there were some)."""
    if not context.config.features.enabled(VM_LAUNCHER):
        return 0
    total = 0
    for _ in range(ROUNDS):
        with context.pool.connection() as connection, connection.transaction():
            ended = orders.expire(connection, context.clock())
        total += len(ended)
        if len(ended) < orders.SWEEP_LIMIT:
            break
    if total:
        LOG.info("launcher.expire ended=%d", total)
    return total


JOBS = (Job("launcher.expire", EXPIRE_INTERVAL_SECONDS, expire),)
