"""The backfill of the step tables run to its end in a test (`agent_hub.subscriptions.steps.fill`), as the hub's job
`subscriptions.fill_steps` does after a deploy: its cursor entered as the job's first pass enters it, then one step
after the other, each in its own transaction, until nothing is left (without the job's pauses)."""

from __future__ import annotations

from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.subscriptions import steps


def filled(hub: Any) -> int:
    """Run the backfill on the hub's clock until it is done; the rows it wrote."""
    now = hub.clock()
    with transaction(hub.pool) as connection:
        connection.execute("INSERT INTO hub.subscription_step_fill (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
    written = 0
    while True:
        with transaction(hub.pool) as connection:
            found = steps.fill(connection, now)
        if found is None:
            return written
        written += found
