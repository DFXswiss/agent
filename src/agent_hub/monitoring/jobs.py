"""Background jobs of the monitoring area (ADR-027 section 4): the 5-minute rollup with the retention
(`agent_hub.monitoring.rollup`), the steps of the fleet's charts (`agent_hub.platform.fleet_steps`, ADR-3035), the
`metrics` frames every 15 s (`agent_hub.monitoring.stream`) and the fold of the open sessions' counts every 10 s
(`agent_hub.monitoring.read.fold_session_counts`, V57)."""

from __future__ import annotations

from typing import Any

from agent_hub.jobs import Job
from agent_hub.monitoring.read import SESSION_COUNTS_SECONDS, fold_session_counts
from agent_hub.monitoring.rollup import BUCKET_SECONDS, RollupPass, roll_up
from agent_hub.monitoring.stream import FRAME_SECONDS, publish_metrics
from agent_hub.platform import fleet_steps


def run_rollup(context: Any) -> RollupPass:
    """One rollup and retention pass on the hub clock."""
    with context.pool.connection() as connection:
        return roll_up(connection, context.clock())


def run_fleet_steps(context: Any) -> fleet_steps.FleetPass:
    """One pass of the steps of the fleet's charts on the hub clock, after the rollup pass of the same interval has
    had its start (`fleet_steps.run`; the pass recomputes its last hour, so the order of the two does not matter)."""
    with context.pool.connection() as connection:
        return fleet_steps.run(connection, context.clock())


def run_session_counts(context: Any) -> int:
    """One fold of the open sessions' delta rows into their totals (`agent_hub.monitoring.read.fold_session_counts`)."""
    with context.pool.connection() as connection:
        return fold_session_counts(connection)


JOBS = [
    Job("monitoring.rollup", float(BUCKET_SECONDS), run_rollup, initial_delay_seconds=30.0),
    Job("monitoring.fleet_steps", fleet_steps.PASS_SECONDS, run_fleet_steps, initial_delay_seconds=60.0),
    Job("monitoring.session_counts", SESSION_COUNTS_SECONDS, run_session_counts),
    Job("monitoring.metrics_frames", FRAME_SECONDS, publish_metrics, initial_delay_seconds=FRAME_SECONDS),
]
