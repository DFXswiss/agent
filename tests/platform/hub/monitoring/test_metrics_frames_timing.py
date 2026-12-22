"""U-HUB-monitoring-frames (timing, rule E-87, ADR-1191 sections 1 and 6): the job `monitoring.metrics_frames`
(`agent_hub.monitoring.stream.publish_metrics`) on the `listed` estate of `test_overview_workvm_timing` - 2,200 work
VMs sampled within the last 30 s, each with 60 raw samples of the 15-minute grace, beside 20,000 ended sessions and
5,000 older work VMs - every statement of every run within 100 ms.

The job runs every 15 s in a worker thread of every hub process (`agent_hub.jobs.runner`), beside the requests of that
process. Its statements used to read the raw samples: the newest sample of every entity of the last 30 s by a `DISTINCT
ON` over every sample of that window, and the session of each work VM by a `DISTINCT ON` over every raw sample of each
work VM. On a 1-core work VM with PostgreSQL 16 the second took 59 to 73 ms alone and 110 to 200 ms beside a request,
and a run of the job 104 to 148 ms. Now both read `hub.metric_latest` (`stream.FRESH`, `stream.WORKVM_AUDIENCE`).

Measured by the hub's own timing (`agent_hub.http.timing.TIMINGS`, per statement shape, owner = the job): `RUNS` runs
one after another; printed per statement shape its runs, largest and median, and the largest run of the job. The
statement budget of the test run fails the test on any one statement over 100 ms; this test asserts it again for the
job's own statements. No percentile and no average decides."""

from __future__ import annotations

import statistics
import time
from typing import Any

import psycopg
import pytest

from agent_hub.http import timing
from agent_hub.monitoring import stream
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.monitoring.test_overview_workvm_timing import (
    KEPT_VMS,
    RUNNING_VMS,
    SESSIONS,
    STOPPED_VMS,
    TABLES,
    _estate,
)
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.tasks.support import Desk

BOUND = 0.1
"""ADR-1191 section 1: every statement within 100 ms, each single one."""
JOB = "monitoring.metrics_frames"
RUNS = 10


@pytest.mark.timing
@pytest.mark.timeout(1200)
def test_every_statement_of_the_metrics_frames_stays_within_100_ms(
    world: World,
    fleet: Fleet,
    migrated_db: HubDatabase,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk = Desk(org_device_scene(world))
    _estate(desk, owner, SESSIONS)
    quiet(migrated_db, *TABLES)
    context = desk.hub.app.state.hub
    runs: dict[str, list[float]] = {}
    record = timing.TIMINGS.statement

    def statement(owner_name: str, shape: timing.Shape, seconds: float) -> None:
        record(owner_name, shape, seconds)
        if owner_name == f"job {JOB}":  # `timing.Owner.name` of a job
            runs.setdefault(f"{shape.digest} {shape.text}", []).append(seconds)

    monkeypatch.setattr(timing.TIMINGS, "statement", statement)
    jobs: list[float] = []
    published = 0
    for _ in range(RUNS):
        begun = time.perf_counter()
        with timing.attributed(JOB):
            published = stream.publish_metrics(context)
        jobs.append(time.perf_counter() - begun)
    lines = [
        f"metrics frames: {RUNS} runs, largest {max(jobs) * 1000:.1f} ms,"
        f" median {statistics.median(jobs) * 1000:.1f} ms, {published} frames per run"
    ]
    lines.extend(
        f"metrics frames statement: {len(found)} runs, largest {max(found) * 1000:.1f} ms,"
        f" median {statistics.median(found) * 1000:.1f} ms: {shape[:160]}"
        for shape, found in sorted(runs.items(), key=lambda item: -max(item[1]))
    )
    print("\n".join(lines))
    with context.pool.connection() as connection:
        fresh = stream.fresh_samples(connection, context.clock())
    # every work VM of the grace is fresh (its newest sample a few seconds old), each once
    assert sum(kind == "workvm" for kind, _, _ in fresh) == RUNNING_VMS + STOPPED_VMS + KEPT_VMS
    assert runs, "the job's statements were not attributed to it"
    slowest = max(max(found) for found in runs.values())
    assert slowest <= BOUND, "\n".join(lines)
