"""U-HUB-monitoring-frames (timing, rule E-87, ADR-1191 sections 1 and 6): the job `monitoring.metrics_frames`
(`agent_hub.monitoring.stream.publish_metrics`) on the `listed` estate of `test_overview_workvm_timing` - 2,200 work
VMs sampled within the last 30 s, each with 60 raw samples of the 15-minute grace, beside 20,000 ended sessions and
5,000 older work VMs - every statement of every run within the maximum.

The job runs every 15 s in a worker thread of every hub process (`agent_hub.jobs.runner`), beside the requests of that
process. Its statements used to read the raw samples: the newest sample of every entity of the last 30 s by a `DISTINCT
ON` over every sample of that window, and the session of each work VM by a `DISTINCT ON` over every raw sample of each
work VM. On a 1-core work VM with PostgreSQL 16 the second took 59 to 73 ms alone and 110 to 200 ms beside a request,
and a run of the job 104 to 148 ms. Now the keys of the fresh entities come from `hub.metric_latest`
(`stream.FRESH_KEYS`), `stream.FRESH` reads their samples by those keys, and `stream.WORKVM_AUDIENCE` the session of
each work VM by the primary key of `hub.metric_latest`.

Measured by the hub's own timing (`agent_hub.http.timing.TIMINGS`, per statement shape, owner = the job): `RUNS` runs
one after another; printed per statement shape its runs, largest and median, and the largest run of the job. The
statement budget of the test run fails the test on any one statement over the maximum; this test asserts it again for
the job's own statements. No percentile and no average decides.

`test_the_overview_stays_within_the_maximum_while_the_frames_are_built` (#2155): `PAIRS` (30) requests of
`GET /v1/monitoring/overview`, each started together with one run of the job in a worker thread, measured at the hub
(`HubTime`); every single request must stay within the maximum. An unsliced run that overlapped the request pushed it to
101.2 ms (4 of 30 over) and in another measurement to 134.5 to 179.7 ms on one core; the job now works in slices of
`stream.SLICE` entities with a pause of `stream.YIELD` times each slice's own time. On a faster machine an unsliced run
can stay within the bound as well, so the pause itself is pinned by `test_stream.py`."""

from __future__ import annotations

import statistics
import threading
import time
from typing import Any

import psycopg
import pytest

from agent_hub.http import maximum, timing
from agent_hub.monitoring import stream
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.monitoring.test_overview_workvm_timing import (
    KEPT_VMS,
    ROUTE,
    RUNNING_VMS,
    SESSIONS,
    STOPPED_VMS,
    TABLES,
    _estate,
)
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime
from tests.platform.hub.tasks.support import Desk

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every statement within the maximum, each single one."""
JOB = "monitoring.metrics_frames"
RUNS = 10


@pytest.mark.timing
@pytest.mark.timeout(1200)
def test_every_statement_of_the_metrics_frames_stays_within_the_maximum(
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

    def statement(owner_name: str, shape: timing.Shape, seconds: float, *limit: float) -> None:
        record(owner_name, shape, seconds, *limit)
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


PAIRS = 30


@pytest.mark.timing
@pytest.mark.timeout(1200)
def test_the_overview_stays_within_the_maximum_while_the_frames_are_built(
    world: World,
    fleet: Fleet,
    migrated_db: HubDatabase,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#2155: `PAIRS` requests of `GET /v1/monitoring/overview`, each started together with one run of the job in a
    worker thread, as the job runner starts it (the worst case of the schedule: a run every 15 s that overlaps a
    request); every request within the maximum at the hub (`HubTime`). Printed: the overview alone, every paired
    request, and the job's runs."""
    desk = Desk(org_device_scene(world))
    _estate(desk, owner, SESSIONS)
    quiet(migrated_db, *TABLES)
    context = desk.hub.app.state.hub
    browser = desk.scene.writer.browser
    stack = desk.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(desk.hub.app, "middleware_stack", hub_time)

    def overview() -> float:
        response = browser.get(ROUTE, params={"org": desk.org})
        assert response.status_code == 200, response.text
        return hub_time.seconds[-1]

    overview()  # the cold request is the overview's own test
    alone = [overview() for _ in range(PAIRS)]
    paired: list[float] = []
    jobs: list[float] = []

    def run(started: threading.Event) -> None:
        started.set()
        begun = time.perf_counter()
        with timing.attributed(JOB):
            stream.publish_metrics(context)
        jobs.append(time.perf_counter() - begun)

    for _ in range(PAIRS):
        started = threading.Event()
        worker = threading.Thread(target=run, args=(started,), daemon=True)
        worker.start()
        started.wait()
        paired.append(overview())
        worker.join()
    lines = [
        f"overview alone: largest {max(alone) * 1000:.1f} ms, median {statistics.median(alone) * 1000:.1f} ms",
        f"overview beside a run: largest {max(paired) * 1000:.1f} ms, median {statistics.median(paired) * 1000:.1f} ms,"
        f" {sum(value > BOUND for value in paired)} of {PAIRS} over the maximum;"
        f" every request ms {[round(value * 1000, 1) for value in paired]}",
        f"runs of the job: largest {max(jobs) * 1000:.1f} ms, median {statistics.median(jobs) * 1000:.1f} ms",
    ]
    print("\n".join(lines))
    assert max(paired) <= BOUND, "\n".join(lines)
