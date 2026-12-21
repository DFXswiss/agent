"""The jobs of the deploy area (ADR-849 section 7, ADR-027 section 4 `<area>/jobs.py:JOBS`).

`deploy.attention` runs every minute (`INTERVAL_SECONDS`) and derives the attention records of the targets whose
records may have changed without a write to the target (`agent_hub.deploy.attention.sweep`): a request whose
`not_after` passed, a person who no longer reads the target's workgroup, and an open request whose record is missing (a
person who reads the workgroup again, a lost row). Each target has its own short transaction under its row lock; the
`deploy.attention` rows it writes are published after their commit. An unchanged target writes nothing.
"""

from __future__ import annotations

from typing import Any

from agent_hub.deploy import attention
from agent_hub.jobs import Job
from agent_hub.notifications import rules

INTERVAL_SECONDS = 60.0


def sweep(context: Any) -> int:
    """One pass of `deploy.attention` (module docstring); the number of notification rows written."""
    with context.pool.connection() as connection:
        written = attention.sweep(connection, context.clock)
    rules.publish_rows(written, context.pool)
    return len(written)


JOBS = (Job("deploy.attention", INTERVAL_SECONDS, sweep, initial_delay_seconds=20.0),)
