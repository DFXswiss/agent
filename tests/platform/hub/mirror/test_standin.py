"""The lanes of the hub process (ADR-4716 section 3, `agent_hub.mirror.standin`): a filled job runner and a filled pool
of the hub hold up none of them, and the app starts and stops them."""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from agent_hub import app as app_module
from agent_hub.app import create_app
from agent_hub.config import HubConfig
from agent_hub.events import notify
from agent_hub.jobs import Job, check_jobs
from agent_hub.jobs.runner import JobRunner
from agent_hub.mirror import LANE_JOBS, standin
from agent_hub.mirror.lane import THREAD_PREFIX
from agent_hub.mirror.standin import HubJobs, StandIn, apart
from agent_hub.pulls import reader
from agent_hub.registry import JOBS, concat_sequences
from tests.platform.hub.conftest import FixedClock
from tests.platform.hub.mirror.support import Runs, until

ALL = frozenset(LANE_JOBS)
NO_ORG = "00000000-0000-7000-8000-000000000000"
"""An organization no test creates."""


def test_every_lane_job_is_registered_and_no_other_part_of_the_hub_runs_it() -> None:
    jobs = check_jobs(concat_sequences(JOBS))
    others, lanes = apart(jobs)
    assert {job.name for job in lanes} == ALL
    assert not ALL & {job.name for job in others}
    assert len(others) + len(lanes) == len(jobs)


def test_a_filled_job_runner_and_pool_of_the_hub_hold_up_no_lane(hub_config: HubConfig, clock: FixedClock) -> None:
    """Every thread of the job runner waits, each with a connection of the hub's pool in its hand, as while a lock of
    the hub is held; the lanes run on, with their own connections, and the job runner's other job does not."""
    runs = Runs()
    free = threading.Event()
    waiting: list[int] = []
    others: list[int] = []

    def wait(context: Any) -> None:
        with context.pool.connection():
            waiting.append(1)
            free.wait(60)

    def reads(name: str) -> Job:
        def run(context: Any) -> None:
            with context.pool.connection() as connection:
                connection.execute("SELECT 1")
            runs.seen.append(("lane", name))

        return Job(name, 0.02, run)

    threads = JobRunner([], None).workers
    blocked = [Job(f"test.waits_{index}", 3600, wait) for index in range(threads)]
    other = Job("test.other", 0.05, lambda _context: others.append(1))
    app = create_app(hub_config, clock=clock, jobs=[*blocked, other, *map(reads, LANE_JOBS)])
    try:
        with TestClient(app, base_url=hub_config.public.origin) as client:
            until(lambda: len(waiting) == threads)
            # the runner is full from here on: its other job ran until the last thread was taken, and no longer
            seen, ran = len(runs.seen), len(others)
            until(lambda: len(runs.seen) > seen + 200)
            assert runs.of("lane") == ALL
            assert len(others) == ran
            assert client.get("/v1/health").status_code == 200
            assert reader._APART == [True]
            free.set()
    finally:
        free.set()
    assert reader._APART == [False]
    # the lanes ended with the hub
    assert not [thread for thread in threading.enumerate() if thread.name.startswith(THREAD_PREFIX)]


def test_a_hub_that_runs_no_jobs_and_one_without_lane_jobs_open_no_connection_for_them(
    hub_config: HubConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    def none(*_args: Any, **_options: Any) -> None:
        raise AssertionError("no lane is started")

    monkeypatch.setattr(standin, "lane_pool", none)
    runs = Runs()
    jobs = [lane.job for lane in runs.lanes("hub")]
    with TestClient(create_app(hub_config, jobs=jobs, run_jobs=False), base_url=hub_config.public.origin):
        pass
    with TestClient(create_app(hub_config, jobs=[]), base_url=hub_config.public.origin):
        pass
    assert runs.seen == []


def test_a_failed_start_closes_the_connections_of_the_lanes(
    hub_config: HubConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: list[StandIn] = []

    async def failing(*_args: Any) -> None:
        raise RuntimeError("the start failed")

    def kept(*args: Any, **options: Any) -> StandIn:
        made.append(StandIn(*args, **options))
        return made[-1]

    monkeypatch.setattr(standin, "StandIn", kept)
    monkeypatch.setattr(app_module, "_first_requests_prepared", failing)
    jobs = [lane.job for lane in Runs().lanes("hub")]
    with (
        pytest.raises(RuntimeError, match="the start failed"),
        TestClient(create_app(hub_config, jobs=jobs), base_url=hub_config.public.origin),
    ):
        pass
    assert [found.pool.closed for found in made] == [True]


def test_an_event_a_lane_job_stores_leaves_over_the_hub_s_live_bus(hub_config: HubConfig, clock: FixedClock) -> None:
    """The lane's own connections hand the notification of a stored event to the bus of the process, as the hub's pool
    does, so no commit of a lane job holds the server's one lock of notifying commits."""
    ids = {"org_id": NO_ORG, "scope": "org", "scope_id": NO_ORG}
    text = json.dumps({**ids, "scope_seq": 1, "kind": "org.profile", "session": None})
    held: list[bool] = []

    def stores(context: Any) -> None:
        with context.pool.connection() as connection:
            held.append(notify.carried(connection))
            connection.hold([text])

    job = Job(LANE_JOBS[0], 3600, stores)
    with psycopg.connect(**hub_config.database.connect_kwargs(), autocommit=True) as listener:
        listener.execute(f"LISTEN {notify.CHANNEL}")
        with TestClient(create_app(hub_config, clock=clock, jobs=[job]), base_url=hub_config.public.origin):
            until(lambda: held)
            assert held == [True]
            assert [found.payload for found in listener.notifies(timeout=10, stop_after=1)] == [text]


def test_the_runner_of_the_other_jobs_keeps_its_own_kind(hub_config: HubConfig) -> None:
    jobs = [*(lane.job for lane in Runs().lanes("hub")), Job("test.other", 3600, lambda _context: None)]
    runner = HubJobs(jobs, SimpleNamespace(config=hub_config), lanes=False)
    assert isinstance(runner, JobRunner)
    assert runner.stand_in is None
