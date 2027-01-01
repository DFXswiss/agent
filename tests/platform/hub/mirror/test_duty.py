"""Which process runs each lane job (ADR-4716 section 3, `agent_hub.mirror.duty`), on a real PostgreSQL.

Each `Duty` stands for one process: it has a connection of its own, and everything it knows of the others comes from the
database."""

from __future__ import annotations

import threading
import time
from typing import Any

import psycopg
import pytest

from agent_hub.config import HubConfig
from agent_hub.jobs import Job
from agent_hub.mirror import LANE_JOBS, duty
from agent_hub.mirror.duty import HUB, LOCK_CLASS, MIRROR, Duty
from agent_hub.mirror.lane import Lane
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.mirror.support import Runs, started, until

ALL = frozenset(LANE_JOBS)


def of(config: HubConfig, role: str, lanes: list[Lane], **options: Any) -> Duty:
    return Duty(role, lanes, config.database.connect_kwargs(), **options)


def end_session(database: HubDatabase, pid: int | None) -> None:
    """End a backend as the end of its process does."""
    with database.admin() as admin:
        admin.execute("SELECT pg_terminate_backend(%s)", (pid,))


def test_every_lane_job_has_a_key_of_its_own() -> None:
    keys = [duty.key_of(name) for name in LANE_JOBS]
    assert len(set(keys)) == len(LANE_JOBS)
    assert duty.PRESENT not in keys


def test_the_hub_runs_the_jobs_alone_and_leaves_them_to_a_mirror_process_and_takes_them_back(
    hub_config: HubConfig, writer: psycopg.Connection[Any]
) -> None:
    runs = Runs()
    hub = of(hub_config, HUB, runs.lanes(HUB))
    mirror = of(hub_config, MIRROR, runs.lanes(MIRROR))
    with started(hub):
        until(lambda: runs.of(HUB) == ALL)
        assert hub.held == ALL
        assert not duty.mirror_present(writer)
        mirror.start()
        until(lambda: mirror.held == ALL)
        until(lambda: hub.held == frozenset())
        assert duty.mirror_present(writer)
        seen = len(runs.seen)
        until(lambda: len(runs.seen) > seen + 20)
        assert runs.since(seen) == {MIRROR}
        assert mirror.stop(5)
        until(lambda: hub.held == ALL)
        assert not duty.mirror_present(writer)
        seen = len(runs.seen)
        until(lambda: len(runs.seen) > seen + 20)
        assert runs.since(seen) == {HUB}


def test_a_second_mirror_process_takes_over_at_a_release_and_the_hub_does_not_step_in(hub_config: HubConfig) -> None:
    runs = Runs()
    hub = of(hub_config, HUB, runs.lanes(HUB))
    first = of(hub_config, MIRROR, runs.lanes("first"))
    second = of(hub_config, MIRROR, runs.lanes("second"))
    with started(first):
        until(lambda: first.held == ALL)
        with started(hub, second):
            until(lambda: second.present)
            assert second.held == frozenset()
            seen = len(runs.seen)
            assert first.stop(5)
            until(lambda: second.held == ALL)
            until(lambda: runs.of("second") == ALL)
            assert HUB not in runs.since(seen)
            assert hub.held == frozenset()


def test_a_killed_mirror_process_loses_its_duties_and_the_hub_takes_them_within_seconds(
    hub_config: HubConfig, scene_db: HubDatabase
) -> None:
    """The end of the process ends its session, and with it the locks; nothing of the process itself runs any more."""
    runs = Runs()
    hub = of(hub_config, HUB, runs.lanes(HUB))
    refused = threading.Event()

    def connect(**options: Any) -> psycopg.Connection[Any]:
        if refused.is_set():
            raise psycopg.OperationalError("the process is gone")
        return psycopg.connect(**options)

    mirror = of(hub_config, MIRROR, runs.lanes(MIRROR), connect=connect)
    with started(mirror, hub):
        until(lambda: mirror.held == ALL)
        until(lambda: hub.held == frozenset())
        refused.set()
        end_session(scene_db, mirror.pid)
        assert until(lambda: hub.held == ALL) < 5
        until(lambda: mirror.held == frozenset())
        assert (mirror.present, mirror.pid) == (False, None)
        assert not any(lane.on for lane in mirror.lanes)
        refused.clear()  # the process starts again
        until(lambda: mirror.held == ALL)
        until(lambda: hub.held == frozenset())


def test_a_process_whose_connection_broke_connects_again_and_keeps_the_jobs_running(
    hub_config: HubConfig, scene_db: HubDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    runs = Runs()
    connected: list[int] = []
    hub = of(hub_config, HUB, runs.lanes(HUB), on_connected=lambda _own: connected.append(1))
    with started(hub):
        until(lambda: hub.held == ALL)
        before = hub.pid
        end_session(scene_db, before)
        until(lambda: hub.pid not in {before, None})
        until(lambda: hub.held == ALL)
        seen = len(runs.seen)
        until(lambda: len(runs.seen) > seen + 10)
    assert len(connected) == 2
    assert "the duties are given up" in caplog.text


def test_a_pass_that_runs_when_its_session_is_lost_ends_by_itself_and_none_follows_it(
    hub_config: HubConfig, scene_db: HubDatabase
) -> None:
    """The locks end with the session, not with the pass: the next holder begins beside it, which every lane job allows
    (ADR-4716 section 3, point 5). The process that lost the duty begins no pass until it holds the duty again."""
    name = LANE_JOBS[3]
    began, free, refused = threading.Event(), threading.Event(), threading.Event()
    passes: list[int] = []

    def long(_context: Any) -> None:
        passes.append(1)
        began.set()
        assert free.wait(30)

    def connect(**options: Any) -> psycopg.Connection[Any]:
        if refused.is_set():
            raise psycopg.OperationalError("the database is gone")
        return psycopg.connect(**options)

    [mirror_lane] = lanes = [Lane(Job(name, 0.02, long), None)]
    mirror = of(hub_config, MIRROR, lanes, connect=connect)
    runs = Runs()
    hub = of(hub_config, HUB, runs.lanes(HUB))
    with started(mirror):
        assert began.wait(30)
        with started(hub):
            refused.set()
            end_session(scene_db, mirror.pid)
            until(lambda: name in runs.of(HUB))
            assert (mirror.held, mirror_lane.on, mirror_lane.busy) == (frozenset(), False, True)
            free.set()
            until(lambda: not mirror_lane.busy)
            seen = len(runs.seen)
            until(lambda: len(runs.seen) > seen + 20)
            assert len(passes) == 1
            refused.clear()
            until(lambda: len(passes) > 1)
            assert mirror.held == {name}


def test_a_mirror_process_that_is_not_ready_takes_nothing_from_the_hub(hub_config: HubConfig) -> None:
    runs = Runs()
    ready = threading.Event()
    hub = of(hub_config, HUB, runs.lanes(HUB))
    looks: list[int] = []
    mirror = of(hub_config, MIRROR, runs.lanes(MIRROR), ready=ready.is_set, on_tick=lambda _own: looks.append(1))
    with started(hub, mirror):
        until(lambda: hub.held == ALL and len(looks) >= 3)
        assert not mirror.present
        assert mirror.held == frozenset()
        ready.set()
        until(lambda: mirror.held == ALL)


def test_a_mirror_process_that_is_ready_no_longer_gives_the_jobs_back_to_the_hub(
    hub_config: HubConfig, writer: psycopg.Connection[Any], caplog: pytest.LogCaptureFixture
) -> None:
    """The hub steps in at once for every job whose pass does not run there, and for that one after its pass. Ready
    again, the mirror process takes over again."""
    name = LANE_JOBS[0]
    ready, began, free = threading.Event(), threading.Event(), threading.Event()
    ready.set()

    def long(_context: Any) -> None:
        began.set()
        assert free.wait(30)

    runs = Runs()
    lanes = [lane for lane in runs.lanes(MIRROR) if lane.job.name != name]
    hub = of(hub_config, HUB, runs.lanes(HUB))
    mirror = of(hub_config, MIRROR, [Lane(Job(name, 0.02, long), None), *lanes], ready=ready.is_set)
    with started(mirror):
        until(lambda: mirror.held == ALL)
        assert began.wait(30)
        with started(hub):
            until(lambda: hub.pid is not None)
            ready.clear()
            until(lambda: hub.held == ALL - {name})
            until(lambda: runs.of(HUB) == ALL - {name})
            until(lambda: not mirror.present and mirror.held == {name})
            assert not duty.mirror_present(writer)
            free.set()
            until(lambda: hub.held == ALL)
            until(lambda: mirror.held == frozenset())
            ready.set()
            until(lambda: mirror.held == ALL)
            until(lambda: hub.held == frozenset())
    assert "is ready no longer" in caplog.text


def test_the_hub_gives_a_duty_back_only_after_its_running_pass(
    hub_config: HubConfig, writer: psycopg.Connection[Any]
) -> None:
    """The mirror process takes over job by job: the one whose pass still runs in the hub begins there once it ended,
    so a handover runs no job in two processes."""
    name = LANE_JOBS[0]
    began, free = threading.Event(), threading.Event()

    def long(_context: Any) -> None:
        began.set()
        assert free.wait(30)

    hub = of(hub_config, HUB, [Lane(Job(name, 0.02, long), None)])
    runs = Runs()
    mirror = of(hub_config, MIRROR, runs.lanes(MIRROR))
    with started(hub):
        assert began.wait(30)
        with started(mirror):
            until(lambda: mirror.held == ALL - {name})
            until(lambda: runs.of(MIRROR) == ALL - {name})
            assert hub.held == {name}
            free.set()
            until(lambda: mirror.held == ALL)
            until(lambda: runs.of(MIRROR) == ALL)
    assert not writer.execute(duty.HELD, (LOCK_CLASS, duty.key_of(name))).fetchone()[0]  # type: ignore[index]


def test_a_message_reaches_the_process_and_a_failing_one_costs_no_duty(
    hub_config: HubConfig, writer: psycopg.Connection[Any], caplog: pytest.LogCaptureFixture
) -> None:
    runs = Runs()
    texts: list[str] = []

    def take(text: str) -> None:
        texts.append(text)
        if text == "broken":
            raise ValueError(text)

    hub = of(hub_config, HUB, runs.lanes(HUB), on_message=take)
    with started(hub):
        until(lambda: hub.held == ALL)
        pid = hub.pid
        for text in ("broken", "whole"):
            writer.execute("SELECT pg_notify(%s, %s)", (duty.CHANNEL, text))
        until(lambda: texts == ["broken", "whole"])
        assert (hub.pid, hub.held) == (pid, ALL)
    assert "was not handled" in caplog.text


@pytest.mark.parametrize("role", [HUB, MIRROR])
def test_a_quiet_holder_keeps_its_session_and_its_duties(
    hub_config: HubConfig, writer: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    """A process that holds every duty has nothing left to take, and no message comes: its session still outlives
    `idle_session_timeout` several times over, with the same backend and the same locks."""
    monkeypatch.setattr(duty, "IDLE_SECONDS", 1)
    monkeypatch.setattr(duty, "TICK_SECONDS", 0.1)
    connected: list[int] = []
    holder = of(hub_config, role, Runs().lanes(role), on_connected=lambda _own: connected.append(1))
    keys = "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND classid = %s AND granted AND pid = %s"
    with started(holder):
        until(lambda: holder.held == ALL)
        pid = holder.pid
        time.sleep(3.5)
        assert (holder.pid, holder.held, len(connected)) == (pid, ALL, 1)
        assert writer.execute(keys, (LOCK_CLASS, pid)).fetchone() == (len(ALL) + (role == MIRROR),)


def test_a_failed_statement_after_a_look_costs_neither_the_session_nor_a_duty(
    hub_config: HubConfig, writer: psycopg.Connection[Any], caplog: pytest.LogCaptureFixture
) -> None:
    """`on_tick` uses the duty's own connection, whose session holds the locks: an error of the database there leaves the
    same backend with every lock, and the jobs run on."""
    runs = Runs()
    connected: list[int] = []
    failed: list[int] = []

    def tick(own: psycopg.Connection[Any]) -> None:
        failed.append(1)
        own.execute("SELECT 1/0")

    mirror = of(hub_config, MIRROR, runs.lanes(MIRROR), on_connected=lambda _own: connected.append(1), on_tick=tick)
    keys = "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND classid = %s AND granted AND pid = %s"
    with started(mirror):
        until(lambda: mirror.held == ALL)
        pid, looks, seen = mirror.pid, len(failed), len(runs.seen)
        until(lambda: len(failed) >= looks + 3)
        assert (mirror.pid, mirror.held, mirror.present, len(connected)) == (pid, ALL, True, 1)
        assert writer.execute(keys, (LOCK_CLASS, pid)).fetchone() == (len(ALL) + 1,)
        until(lambda: len(runs.seen) > seen + 10)
    assert "was not handled" in caplog.text
    assert "the duties are given up" not in caplog.text


def test_a_holder_whose_lock_is_gone_gives_its_duties_up_and_takes_them_again(
    hub_config: HubConfig, caplog: pytest.LogCaptureFixture
) -> None:
    """The look asks the database for the locks, so a session that lives on without them is no holder."""
    loses = threading.Event()
    connections: list[psycopg.Connection[Any]] = []

    def connect(**options: Any) -> psycopg.Connection[Any]:
        connections.append(psycopg.connect(**options))
        return connections[-1]

    def tick(own: psycopg.Connection[Any]) -> None:
        if loses.is_set():
            loses.clear()
            own.execute("SELECT pg_advisory_unlock_all()")

    mirror = of(hub_config, MIRROR, Runs().lanes(MIRROR), connect=connect, on_tick=tick)
    with started(mirror):
        until(lambda: mirror.held == ALL)
        loses.set()
        until(lambda: len(connections) == 2 and mirror.held == ALL)
    assert "no longer holds the locks" in caplog.text


@pytest.mark.parametrize("role", [HUB, MIRROR])
def test_the_session_of_a_silent_process_ends_by_itself(
    hub_config: HubConfig, writer: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    """A stopped or frozen process never looks at its duties again; the database ends its session after `IDLE_SECONDS`,
    so its locks fall free although no connection broke. Here the time between two looks is longer than that."""
    monkeypatch.setattr(duty, "IDLE_SECONDS", 1)
    monkeypatch.setattr(duty, "TICK_SECONDS", 60.0)
    process = of(hub_config, role, Runs().lanes(role))
    with started(process):
        until(lambda: process.held == ALL)
        silent = process.pid
        alive = "SELECT count(*) FROM pg_stat_activity WHERE pid = %s"
        assert until(lambda: writer.execute(alive, (silent,)).fetchone() == (0,)) < 10
        writer.execute("SELECT pg_notify(%s, 'x')", (duty.CHANNEL,))  # ends the long look of the test


def test_a_stop_that_a_pass_outlasts_says_so(hub_config: HubConfig) -> None:
    free = threading.Event()
    began = threading.Event()

    def long(_context: Any) -> None:
        began.set()
        free.wait(30)

    hub = of(hub_config, HUB, [Lane(Job(LANE_JOBS[0], 1, long), None)])
    hub.start()
    assert began.wait(30)
    assert not hub.stop(0.05)
    free.set()
