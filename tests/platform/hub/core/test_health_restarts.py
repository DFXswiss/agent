"""The job `health.restarts` (`agent_hub.health.restarts`, task 01a29f27): the hub records its own starts and orderly
stops in `hub.hub_start`, reads the container's cgroup v2 `memory.events`, writes the line `hub.start` and serves the
counts from memory in `GET /v1/platform/fleet` and `agent_hub.prom`."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool
from starlette.testclient import TestClient

from agent_hub import __version__, cli
from agent_hub.app import create_app
from agent_hub.config import HubConfig
from agent_hub.health import jobs as health_jobs
from agent_hub.health import restarts
from agent_hub.jobs import Job, JobRunner
from agent_hub.storage import textfile
from agent_hub.storage.sizes import Sizes
from tests.platform.hub.conftest import FixedClock

NOW = datetime(2026, 12, 22, 20, 0, tzinfo=UTC)
COMMIT = "a" * 40
EVENTS = "low 0\nhigh 0\nmax 288\noom 15\noom_kill 1\noom_group_kill 0\n"


class OnePool:
    """The pool of the context: every borrower gets the one writer connection of the test."""

    def __init__(self, connection: psycopg.Connection[Any]) -> None:
        self._connection = connection

    @contextlib.contextmanager
    def connection(self, timeout: float | None = None) -> Iterator[psycopg.Connection[Any]]:
        yield self._connection


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def context_of(writer: psycopg.Connection[Any], clock: Clock, commit: str = COMMIT) -> SimpleNamespace:
    return SimpleNamespace(pool=OnePool(writer), clock=clock, config=SimpleNamespace(commit=commit))


def events_file(tmp_path: Path, text: str = EVENTS) -> str:
    path = tmp_path / "memory.events"
    path.write_text(text, encoding="ascii")
    return str(path)


@pytest.fixture
def lines(caplog: pytest.LogCaptureFixture) -> Iterator[pytest.LogCaptureFixture]:
    """The records of the logger `agent_hub.restarts`, also while the served hub's log configuration keeps them from
    the root logger (`propagate` false)."""
    logger = logging.getLogger(restarts.LOGGER)
    level = logger.level
    logger.addHandler(caplog.handler)
    logger.setLevel(logging.INFO)
    try:
        yield caplog
    finally:
        logger.removeHandler(caplog.handler)
        logger.setLevel(level)


def started() -> bool:
    return restarts.STATE.started


def events_of(state: restarts.State) -> dict[str, int] | None:
    return state.events


def rows(writer: psycopg.Connection[Any]) -> list[tuple[Any, ...]]:
    return writer.execute(
        "SELECT kind, at, version, commit_sha, clean, oom_kill FROM hub.hub_start ORDER BY at, kind"
    ).fetchall()


# --- memory.events -------------------------------------------------------------------------------------------------


def test_memory_events_are_read_from_a_cgroup_v2_file(tmp_path: Path) -> None:
    """The three fields the hub keeps, whatever else the file holds (`oom_group_kill`, `low`, `high`)."""
    assert restarts.read_events(events_file(tmp_path)) == {"max": 288, "oom": 15, "oom_kill": 1}


@pytest.mark.parametrize(
    "text",
    [
        "",  # empty
        "max 1\noom 2\n",  # a field missing
        "max 1\noom 2\noom_kill -1\n",  # no count
        "max 1\noom two\noom_kill 3\n",  # no count
        "max 1 2\noom 2\noom_kill 3\n",  # a line of three words
        "max 1\noom 2\noom_kill 3\n" + "x" * restarts.MAX_EVENTS_BYTES,  # longer than such a file
    ],
)
def test_a_malformed_memory_events_file_reads_as_none(tmp_path: Path, text: str) -> None:
    assert restarts.read_events(events_file(tmp_path, text)) is None


def test_an_absent_or_unreadable_memory_events_file_reads_as_none(tmp_path: Path) -> None:
    """No cgroup v2 (macOS, a host without the file): None, no error; bytes that are no ASCII as well."""
    assert restarts.read_events(str(tmp_path / "missing")) is None
    assert restarts.read_events(str(tmp_path)) is None  # a directory
    binary = tmp_path / "binary"
    binary.write_bytes(b"max 1\noom 2\noom_kill \xff\n")
    assert restarts.read_events(str(binary)) is None


# --- the counts and the warning --------------------------------------------------------------------------------------


def test_the_counts_of_the_windows() -> None:
    """Newest first; a start older than 24 hours counts in no window, only `False` counts as unclean."""
    starts = [
        (NOW, False),
        (NOW - timedelta(minutes=59), True),
        (NOW - timedelta(minutes=61), False),
        (NOW - timedelta(hours=23), None),
        (NOW - timedelta(hours=25), False),
    ]
    assert restarts.count(starts, NOW) == restarts.Counts(starts_1h=2, starts_24h=4, unclean_24h=2, last_start=NOW)
    assert restarts.count([], NOW) is None


@pytest.mark.parametrize(
    ("starts_1h", "clean", "oom_kill", "warning"),
    [
        (1, True, 0, False),
        (1, None, None, False),  # the first start of the database, memory.events not read
        (2, True, 0, False),
        (3, True, 0, True),  # the third start within an hour
        (1, False, 0, True),  # the process before ended without its stop
        (1, True, 1, True),  # a kill for memory in the container
    ],
)
def test_the_warning_threshold(starts_1h: int, clean: bool | None, oom_kill: int | None, warning: bool) -> None:
    counts = restarts.Counts(starts_1h=starts_1h, starts_24h=starts_1h, unclean_24h=0, last_start=NOW)
    assert restarts.warns(counts, clean, oom_kill) is warning


# --- the record ------------------------------------------------------------------------------------------------------


def test_starts_and_stops_are_recorded_and_counted(
    writer: psycopg.Connection[Any], tmp_path: Path, lines: pytest.LogCaptureFixture
) -> None:
    """The first start is `first`; after an orderly stop the next is clean; a start without a stop before it is not,
    and writes a warning; the line names the counts, the rows the version, the commit and `oom_kill`."""
    caplog = lines
    clock = Clock(NOW)
    context = context_of(writer, clock)
    path = events_file(tmp_path, "max 0\noom 0\noom_kill 0\n")

    first = restarts.State()
    assert restarts.refresh(context, state=first, path=path) is True
    assert caplog.records[-1].levelno == logging.INFO
    assert caplog.records[-1].getMessage() == "hub.start oom_kill=0 starts_1h=1 starts_24h=1 unclean_24h=0 clean=first"
    clock.now = NOW + timedelta(minutes=10)
    assert restarts.record_stop(context, state=first) is True
    assert restarts.record_stop(context, state=first) is False  # once per recorded start

    clock.now = NOW + timedelta(minutes=11)
    second = restarts.State()
    restarts.record_start(context, state=second, path=path)
    assert caplog.records[-1].getMessage() == "hub.start oom_kill=0 starts_1h=2 starts_24h=2 unclean_24h=0 clean=yes"
    assert caplog.records[-1].levelno == logging.INFO

    clock.now = NOW + timedelta(minutes=20)  # the second process was killed: no stop
    third = restarts.State()
    counts = restarts.record_start(context, state=third, path=str(tmp_path / "missing"))
    assert counts == restarts.Counts(starts_1h=3, starts_24h=3, unclean_24h=1, last_start=clock.now)
    assert caplog.records[-1].levelno == logging.WARNING
    assert caplog.records[-1].getMessage() == "hub.start oom_kill=- starts_1h=3 starts_24h=3 unclean_24h=1 clean=no"

    assert rows(writer) == [
        ("start", NOW, __version__, COMMIT, None, 0),
        ("stop", NOW + timedelta(minutes=10), __version__, COMMIT, None, None),
        ("start", NOW + timedelta(minutes=11), __version__, COMMIT, True, 0),
        ("start", NOW + timedelta(minutes=20), __version__, COMMIT, False, None),
    ]


def test_a_kill_in_the_container_warns_at_the_start(
    writer: psycopg.Connection[Any], tmp_path: Path, lines: pytest.LogCaptureFixture
) -> None:
    caplog = lines
    restarts.record_start(context_of(writer, Clock(NOW), "unknown"), state=restarts.State(), path=events_file(tmp_path))
    assert caplog.records[-1].levelno == logging.WARNING
    assert caplog.records[-1].getMessage() == "hub.start oom_kill=1 starts_1h=1 starts_24h=1 unclean_24h=0 clean=first"
    assert rows(writer)[0][3:] == ("unknown", None, 1)


def test_the_window_read_is_bounded(
    writer: psycopg.Connection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At most `WINDOW_LIMIT` starts of the last 24 hours, newest first; older starts and stops are not read."""
    context = context_of(writer, Clock(NOW))
    for minutes in (25 * 60, 50, 40, 30):
        restarts.insert(writer, "start", NOW - timedelta(minutes=minutes), COMMIT, clean=False)
    restarts.insert(writer, "stop", NOW - timedelta(minutes=5), COMMIT)
    found = restarts.read_previous(writer, NOW)
    assert found.kind == "stop"
    assert [at for at, _ in found.starts] == [NOW - timedelta(minutes=m) for m in (30, 40, 50)]
    monkeypatch.setattr(restarts, "WINDOW_LIMIT", 2)
    state = restarts.State()
    counts = restarts.record_start(context, state=state, path=str(tmp_path / "missing"))
    assert len(state.starts) == 2
    assert counts is not None
    assert counts.starts_24h == 2


def test_the_index_serves_the_reads(writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]) -> None:
    """Both reads of a start use the index `hub_start_at` once the table holds years of starts."""
    writer.execute(
        "INSERT INTO hub.hub_start (id, kind, at, version, commit_sha)"
        " SELECT gen_random_uuid(), 'stop', %s - n * interval '1 hour', 'x', 'unknown'"
        " FROM generate_series(1, 5000) n",
        (NOW,),
    )
    owner.execute("ANALYZE hub.hub_start")
    for query, params in (
        ("SELECT kind FROM hub.hub_start ORDER BY at DESC LIMIT 1", ()),
        (
            "SELECT at, clean FROM hub.hub_start WHERE kind = 'start' AND at > %s ORDER BY at DESC LIMIT %s",
            (NOW - restarts.WINDOW, restarts.WINDOW_LIMIT),
        ),
    ):
        plan = "\n".join(row[0] for row in writer.execute(f"EXPLAIN {query}", params).fetchall())
        assert "hub_start_at" in plan, plan


def test_later_passes_only_read_the_memory_events(writer: psycopg.Connection[Any], tmp_path: Path) -> None:
    state = restarts.State()
    context = context_of(writer, Clock(NOW))
    assert restarts.refresh(context, state=state, path=str(tmp_path / "missing")) is True
    assert events_of(state) is None
    assert restarts.refresh(context, state=state, path=events_file(tmp_path)) is False
    assert events_of(state) == {"max": 288, "oom": 15, "oom_kill": 1}
    assert len(rows(writer)) == 1


def test_no_pass_records_a_start_once_the_shutdown_began(writer: psycopg.Connection[Any], tmp_path: Path) -> None:
    """A pass of the job that still runs after `stop` records no start for the hub that is stopping; a hub started
    later in the same process (another context) records its own."""
    state = restarts.State()
    stopping = context_of(writer, Clock(NOW))
    assert restarts.stop(stopping, state=state) is False  # its first pass had not run yet
    assert restarts.refresh(stopping, state=state, path=str(tmp_path / "missing")) is False
    assert rows(writer) == []
    later = context_of(writer, Clock(NOW + timedelta(minutes=1)))
    assert restarts.refresh(later, state=state, path=str(tmp_path / "missing")) is True
    assert [row[0] for row in rows(writer)] == ["start"]


class HeldPool(OnePool):
    """A pool whose first borrower waits inside `connection()` until `release` is set: the first pass of the job is
    held in its transaction while the test calls `stop` from another thread."""

    def __init__(self, connection: psycopg.Connection[Any]) -> None:
        super().__init__(connection)
        self.entered = threading.Event()
        self.release = threading.Event()

    @contextlib.contextmanager
    def connection(self, timeout: float | None = None) -> Iterator[psycopg.Connection[Any]]:
        if not self.entered.is_set():
            self.entered.set()
            assert self.release.wait(10)
        with super().connection(timeout) as connection:
            yield connection


def test_a_stop_waits_for_the_start_in_flight(writer: psycopg.Connection[Any], tmp_path: Path) -> None:
    """`stop` during the first pass's transaction waits for its commit (`State.phase`), then writes its row: start,
    then stop, never a start without its stop."""
    state = restarts.State()
    pool = HeldPool(writer)
    context = SimpleNamespace(pool=pool, clock=Clock(NOW), config=SimpleNamespace(commit=COMMIT))
    first = threading.Thread(target=restarts.refresh, args=(context,), kwargs={"state": state, "path": "/missing"})
    first.start()
    assert pool.entered.wait(10)
    stopped: list[bool] = []
    stopping = threading.Thread(target=lambda: stopped.append(restarts.stop(context, state=state)))
    stopping.start()
    stopping.join(0.2)
    assert stopping.is_alive()  # it waits for the start in flight
    pool.release.set()
    first.join(10)
    stopping.join(10)
    assert stopped == [True]
    assert [row[0] for row in rows(writer)] == ["start", "stop"]
    assert restarts.refresh(context, state=state, path=str(tmp_path / "missing")) is False
    assert len(rows(writer)) == 2


def test_a_stop_that_waits_too_long_is_logged_and_never_holds_the_shutdown(
    writer: psycopg.Connection[Any], lines: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(restarts, "STOP_TIMEOUT_SECONDS", 0.05)
    state = restarts.State(started=True)
    context = context_of(writer, Clock(NOW))
    with state.phase:  # a start record that does not end
        assert restarts.stop(context, state=state) is False
    assert lines.records[-1].getMessage() == "hub.stop record skipped: the start record still runs"
    assert lines.records[-1].levelno == logging.ERROR
    assert state.stopping is context
    assert rows(writer) == []


def test_the_orderly_shutdown_of_the_app_writes_the_stop_row_before_the_jobs_stop(
    hub_config: HubConfig,
    clock: FixedClock,
    hub_pool: ConnectionPool[psycopg.Connection[Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The served app: the job `health.restarts` records the start, the orderly shutdown (`app._shutdown_begun`)
    appends the row `stop` before the jobs are stopped (`JobRunner.stop`, which may take up to 10 s); the rows are
    start, then stop."""

    def kinds() -> list[str]:
        with hub_pool.connection() as connection:
            found = connection.execute("SELECT kind FROM hub.hub_start ORDER BY at, kind").fetchall()
        return [str(row[0]) for row in found]

    at_runner_stop: list[list[str]] = []
    original = JobRunner.stop

    async def stop(self: JobRunner, grace_seconds: float = 10.0) -> None:
        at_runner_stop.append(await asyncio.to_thread(kinds))
        await original(self, grace_seconds)

    monkeypatch.setattr(JobRunner, "stop", stop)
    restarts.STATE.reset()
    try:
        job = Job("health.restarts", 60.0, restarts.refresh)
        app = create_app(hub_config, pool=hub_pool, clock=clock, jobs=[job])
        with TestClient(app, base_url=hub_config.public.origin):
            deadline = time.monotonic() + 30
            while not started() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert started()
        assert not started()
        assert at_runner_stop == [["start", "stop"]]
        assert kinds() == ["start", "stop"]
    finally:
        restarts.STATE.reset()


def test_a_stop_without_a_recorded_start_writes_nothing(writer: psycopg.Connection[Any]) -> None:
    assert restarts.stop(context_of(writer, Clock(NOW)), state=restarts.State()) is False
    assert rows(writer) == []


def test_a_failed_stop_is_logged_and_never_raised(lines: pytest.LogCaptureFixture) -> None:
    caplog = lines

    class Broken:
        def connection(self, timeout: float | None = None) -> Any:
            assert timeout == restarts.STOP_TIMEOUT_SECONDS
            raise psycopg.OperationalError("gone")

    state = restarts.State(started=True)
    context = SimpleNamespace(pool=Broken(), clock=Clock(NOW), config=SimpleNamespace(commit=COMMIT))
    assert restarts.stop(context, state=state) is False
    assert caplog.records[-1].getMessage() == "hub.stop record failed"
    assert caplog.records[-1].levelno == logging.ERROR


# --- what is served --------------------------------------------------------------------------------------------------


def test_the_fleet_answer_and_the_textfile_count_from_memory() -> None:
    state = restarts.State()
    assert state.served(NOW) is None
    assert restarts.prom_lines(state, NOW) == []
    state.starts = ((NOW, False), (NOW - timedelta(hours=2), None))
    state.started = True
    assert state.served(NOW + timedelta(minutes=30)) == {
        "last_start": "2026-12-22T20:00:00.000Z",
        "starts_1h": 1,
        "starts_24h": 2,
        "unclean_24h": 1,
        "oom_kill": None,
    }
    assert restarts.prom_lines(state, NOW) == [
        "# HELP agent_hub_starts Starts of the hub process in the window, this one included.",
        "# TYPE agent_hub_starts gauge",
        'agent_hub_starts{window="1h"} 1',
        'agent_hub_starts{window="24h"} 2',
        "# HELP agent_hub_unclean_starts Starts in the window whose process before ended without its orderly stop.",
        "# TYPE agent_hub_unclean_starts gauge",
        'agent_hub_unclean_starts{window="24h"} 1',
    ]
    state.events = {"max": 3, "oom": 2, "oom_kill": 1}
    assert state.served(NOW)["oom_kill"] == 1  # type: ignore[index]
    lines = restarts.prom_lines(state, NOW)
    assert lines[-4:] == [
        "# TYPE agent_hub_memory_events_total counter",
        'agent_hub_memory_events_total{event="max"} 3',
        'agent_hub_memory_events_total{event="oom"} 2',
        'agent_hub_memory_events_total{event="oom_kill"} 1',
    ]
    body = textfile.render(Sizes(database=1, tables=()), 1, 0.0, starts=lines)
    assert 'agent_hub_unclean_starts{window="24h"} 1\n' in body
    state.reset()
    fresh = restarts.State()
    assert (state.starts, events_of(state), state.started) == (fresh.starts, fresh.events, fresh.started)


# --- registration ----------------------------------------------------------------------------------------------------


def test_the_job_and_the_logger_are_registered() -> None:
    found = {job.name: job for job in health_jobs.JOBS}["health.restarts"]
    assert (found.interval_seconds, found.initial_delay_seconds, found.at_start) == (
        restarts.REFRESH_SECONDS,
        0.0,
        False,
    )
    assert found.run is restarts.refresh
    settings = cli.log_config()
    assert restarts.LOGGER == "agent_hub.restarts"
    assert settings["loggers"][restarts.LOGGER] == {"handlers": ["default"], "level": "INFO", "propagate": False}
