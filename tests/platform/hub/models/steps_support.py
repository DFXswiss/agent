"""The jobs that complete the step tables, run to their end in a test: the backfill
(`agent_hub.subscriptions.steps.fill`), as the hub's job `subscriptions.fill_steps` does after a deploy - its cursor
entered as the job's first pass enters it, then one step after the other, each in its own transaction, until nothing is
left (without the job's pauses) - and the steps a request left after a gap (`steps.fill_gap`), as the job
`subscriptions.fill_gaps` writes them within seconds."""

from __future__ import annotations

from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.subscriptions import steps

_STEP = "s.since + make_interval(secs => s.step * (e.k - 1)) AS ts"
RECORD_STEPS = (
    f"(SELECT s.credential_id, s.step, {_STEP}, s.owner_id, e.at, e.general, e.fable, s.xmin::text AS version"
    " FROM hub.subscription_course s CROSS JOIN LATERAL unnest(s.at, s.general, s.fable) WITH ORDINALITY"
    " AS e(at, general, fable, k) WHERE e.at IS NOT NULL)"
)
"""The step rows of the records, one per element with a value of their packed rows (migration
20261226203500_subscription_course), in the columns of the former `hub.subscription_step` and the version (`xmin`)
of the packed row that holds it."""
FILE_STEPS = (
    f"(SELECT s.device_id, s.label, s.step, {_STEP}, e.at, e.read, e.general, e.fable, s.xmin::text AS version"
    " FROM hub.operator_course s CROSS JOIN LATERAL unnest(s.at, s.read, s.general, s.fable) WITH ORDINALITY"
    " AS e(at, read, general, fable, k) WHERE e.at IS NOT NULL)"
)
"""The same of the token files (the former `hub.operator_step`)."""


def drained(hub: Any) -> int:
    """Run `steps.fill_gap` until no gap is left; the rows it wrote."""
    written = 0
    while True:
        with transaction(hub.pool) as connection:
            found = steps.fill_gap(connection)
        if found is None:
            return written
        written += found


def filled(hub: Any) -> int:
    """Run the backfill on the hub's clock until it is done, then the gaps; the rows they wrote."""
    now = hub.clock()
    with transaction(hub.pool) as connection:
        connection.execute("INSERT INTO hub.subscription_step_fill (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
    written = 0
    while True:
        with transaction(hub.pool) as connection:
            found = steps.fill(connection, now)
        if found is None:
            return written + drained(hub)
        written += found
