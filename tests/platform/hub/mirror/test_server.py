"""The mirror process `python -m agent_hub.mirror.server` (ADR-4716 section 2): its health, its start and end, its
textfile, and - as a real process - that its crash in the middle of a pass loses no delivery."""

from __future__ import annotations

import http.client
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agent_doubles.github import webhooks as gh
from agent_hub.app import create_app
from agent_hub.cli import EXIT_CONFIG, EXIT_START_FAILED, log_config
from agent_hub.clock import system_clock
from agent_hub.config import ConfigError, HubConfig
from agent_hub.deliveryledger import ledger
from agent_hub.dfx_app import jobs as app_jobs
from agent_hub.dfx_app import shared, socket_key
from agent_hub.http import timing
from agent_hub.jobs import Job, check_jobs
from agent_hub.mirror import LANE_JOBS, duty, server, standin
from agent_hub.mirror.server import EXIT_STUCK, Mirror
from agent_hub.registry import JOBS, concat_sequences
from agent_hub.scheduler import settings
from tests.platform.hub.conftest import HubDatabase, hub_environ
from tests.platform.hub.core.test_cli import free_port
from tests.platform.hub.ghmirror.support import Sent, double, pull, stored
from tests.platform.hub.mirror.support import Runs, started, until

ALL = frozenset(LANE_JOBS)


@pytest.fixture(autouse=True)
def as_found() -> Iterator[None]:
    """The loggers, the signal handlers, the switch interval and what a mirror process keeps in memory, as before."""
    names = sorted(log_config()["loggers"])
    kept = {name: (logging.getLogger(name).level, list(logging.getLogger(name).handlers)) for name in names}
    propagates = {name: logging.getLogger(name).propagate for name in names}
    handlers = {number: signal.getsignal(number) for number in (signal.SIGTERM, signal.SIGINT)}
    interval = sys.getswitchinterval()
    yield
    for name, (level, found) in kept.items():
        logger = logging.getLogger(name)
        logger.setLevel(level)
        logger.handlers[:] = found
        logger.propagate = propagates[name]
    for number, handler in handlers.items():
        signal.signal(number, handler)
    sys.setswitchinterval(interval)
    server._Verified.at = server._Verified.failed_at = None
    shared.configure(None)
    settings.unbind()


def noted(runs: Runs, name: str, interval: float = 0.02) -> list[Job]:
    """The lane jobs as passes that only note that they ran in the process `name`."""
    return [lane.job for lane in runs.lanes(name, interval)]


def asked(port: int, path: str = "/health") -> tuple[int, dict[str, Any]]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", path)
        answer = connection.getresponse()
        return answer.status, json.loads(answer.read())
    finally:
        connection.close()


def test_the_process_runs_the_jobs_says_so_and_ends_in_order(hub_config: HubConfig) -> None:
    """`serve` with its health check on a real port: active with every duty, a second process beside it on standby,
    and 0 at the orderly end, after which the second one is active."""
    runs = Runs()
    first, second = (Mirror(hub_config, jobs=noted(runs, name)) for name in ("first", "second"))
    answers = [ThreadingHTTPServer(("127.0.0.1", 0), server._handler(found)) for found in (first, second)]
    ports = [answer.server_address[1] for answer in answers]
    stops = [threading.Event(), threading.Event()]
    codes: dict[str, int] = {}

    def serving(name: str, index: int) -> threading.Thread:
        found = (first, second)[index]
        thread = threading.Thread(
            target=lambda: codes.update({name: server.serve(found, answers[index], stops[index])}), daemon=True
        )
        thread.start()
        return thread

    one = serving("first", 0)
    until(lambda: asked(ports[0])[1]["status"] == "active")
    status, body = asked(ports[0])
    assert (status, body["stuck"]) == (200, [])
    until(lambda: all(found["duty"] for found in asked(ports[0])[1]["jobs"].values()))
    assert set(body["jobs"]) == ALL
    assert asked(ports[0], "/v1/health") == (404, {"status": "not_found"})
    two = serving("second", 1)
    until(lambda: asked(ports[1])[1]["status"] == "standby")
    assert asked(ports[1])[0] == 200
    stops[0].set()
    one.join(30)
    until(lambda: asked(ports[1])[1]["status"] == "active")
    until(lambda: runs.of("second") == ALL)
    stops[1].set()
    two.join(30)
    assert codes == {"first": 0, "second": 0}


def test_a_process_that_no_longer_looks_or_whose_pass_is_stuck_is_unhealthy_and_ends_itself(
    hub_config: HubConfig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    free = threading.Event()
    mirror = Mirror(hub_config, jobs=[Job("ghmirror.project", 1, lambda _context: free.wait(60))])
    assert mirror.health()[1]["status"] == "waiting"
    mirror.duty.looked_at = time.monotonic() - server.LOOK_SECONDS - 1
    assert mirror.health()[0] == 503
    monkeypatch.setitem(server.STUCK_SECONDS, "ghmirror.project", 0.2)
    monkeypatch.setattr(server, "WATCH_SECONDS", 0.05)
    found = ThreadingHTTPServer(("127.0.0.1", 0), server._handler(mirror))
    try:
        with caplog.at_level(logging.ERROR, logger="agent_hub.mirror"):
            assert server.serve(mirror, found, threading.Event()) == EXIT_STUCK
        status, body = mirror.health()
        assert (status, body["stuck"]) == (503, ["ghmirror.project"])
        assert "ghmirror.project runs beyond its bound" in caplog.text
    finally:
        free.set()
        assert mirror.stop()


def test_the_address_of_the_health_check() -> None:
    assert server.address({}) == ("127.0.0.1", 8791)
    assert server.address({"AGENT_MIRROR_HOST": "0.0.0.0", "AGENT_MIRROR_PORT": "9000"}) == ("0.0.0.0", 9000)
    for wrong in ("0", "65536", "x", "²"):
        with pytest.raises(ConfigError, match="AGENT_MIRROR_PORT must be a port"):
            server.address({"AGENT_MIRROR_PORT": wrong})


def test_the_start_names_a_wrong_configuration_a_missing_database_and_a_taken_address(
    migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    environ = hub_environ(migrated_db)
    assert server.main({**environ, "AGENT_MIRROR_PORT": "none"}) == EXIT_CONFIG
    assert "agent-hub-mirror: AGENT_MIRROR_PORT" in capsys.readouterr().err
    served: list[Mirror] = []

    def serve(mirror: Mirror, found: ThreadingHTTPServer, _stop: threading.Event) -> int:
        served.append(mirror)
        found.server_close()
        mirror.pool.close()
        return 0

    monkeypatch.setattr(server, "serve", serve)
    assert server.main({**environ, "AGENT_MIRROR_PORT": str(free_port(20))}) == 0
    assert {lane.job.name for lane in served[0].duty.lanes} == ALL  # the registered jobs
    with ThreadingHTTPServer(("127.0.0.1", 0), server._handler(served[0])) as taken:
        port = str(taken.server_address[1])
        monkeypatch.setattr(ThreadingHTTPServer, "allow_reuse_address", False)
        assert server.main({**environ, "AGENT_MIRROR_PORT": port}) == EXIT_START_FAILED
    monkeypatch.setattr(standin, "OPEN_SECONDS", 0.5)
    gone = f"postgresql://writer:{'0' * 64}@127.0.0.1:{free_port(21)}/hub?sslmode=disable"
    assert server.main({**environ, "AGENT_HUB_DATABASE": gone}) == EXIT_START_FAILED


def test_the_process_keeps_its_own_word_of_the_one_app(monkeypatch: pytest.MonkeyPatch) -> None:
    """It verifies at once and then only once the last word grows old: 480 s, less than the provider keeps it. After a
    failure it waits as long as the hub's own job, 300 s, so a refused App is asked for 12 times an hour at most."""
    asked_at: list[float] = []
    now = [100.0]
    ready = [False]
    provider = SimpleNamespace(ready=lambda: ready[0])

    def verified(_context: Any) -> Any:
        asked_at.append(now[0])
        return provider if ready[0] else None

    monkeypatch.setattr(app_jobs, "verified", verified)
    monkeypatch.setattr(shared, "current", lambda: provider)

    def look(at: float) -> bool:
        now[0] = at
        return server.keep_verified(None, timer=lambda: now[0])

    assert server.VERIFY_RETRY_SECONDS == app_jobs.INTERVAL_SECONDS == 300
    assert [at for at in range(100, 3700, 20) if look(at)] == list(range(100, 3700, 300))  # refused for an hour
    assert len(asked_at) == 12
    ready[0] = True
    assert look(3700)
    assert not look(3720)
    assert not look(3700 + server.VERIFY_AGAIN_SECONDS - 1)
    assert look(4180)
    ready[0] = False  # refused since: asked again at the next look, and then after the wait
    assert look(4200)
    assert not look(4220)
    assert look(4500)
    assert asked_at[12:] == [3700, 4180, 4200, 4500]


def test_a_process_whose_app_is_refused_later_gives_the_jobs_back_and_holds_no_token_source(
    hub_config: HubConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    allowed = threading.Event()
    allowed.set()
    monkeypatch.setattr(server, "ready", lambda _config: allowed.is_set())
    runs = Runs()
    socket_key.stop()  # of an earlier start in this process
    mirror = Mirror(hub_config, jobs=noted(runs, "mirror"))
    assert not socket_key._STOPPING.is_set()
    assert mirror.context.github_tokens is None  # it merges nothing
    hub = duty.Duty(duty.HUB, runs.lanes("hub"), hub_config.database.connect_kwargs())
    mirror.start()
    try:
        until(lambda: mirror.duty.held == ALL)
        with started(hub):
            allowed.clear()
            until(lambda: hub.held == ALL)
            until(lambda: mirror.health()[1]["status"] == "waiting")
            assert mirror.health()[0] == 200
    finally:
        assert mirror.stop()
        socket_key.resume()


def test_a_process_that_cannot_read_github_never_takes_the_jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    def config(origin: str, app: object | None) -> SimpleNamespace:
        return SimpleNamespace(dfx_app=app, core_repos_org="org", public=SimpleNamespace(origin=origin))

    prd = "https://agent.dfx.swiss"
    assert server.ready(config(prd, None))
    assert server.ready(config("http://localhost:8788", object()))  # the App is read in production only
    assert not server.ready(config(prd, object()))
    monkeypatch.setattr(shared, "current", lambda: SimpleNamespace(ready=lambda: False))
    assert not server.ready(config(prd, object()))
    monkeypatch.setattr(shared, "current", lambda: SimpleNamespace(ready=lambda: True))
    assert server.ready(config(prd, object()))


def test_its_textfile_lies_beside_the_hub_s_with_a_label_of_its_own(hub_config: HubConfig, tmp_path: Path) -> None:
    assert not server.write_textfile(SimpleNamespace(config=hub_config))
    config = SimpleNamespace(textfile_dir=tmp_path, features=hub_config.features, github_app=None, dfx_app=None)
    context = SimpleNamespace(config=config)
    timings = timing.Timings()
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(ledger, "current_hooks", lambda _config: frozenset())
        patched.setattr(timing, "TIMINGS", timings)
        with (
            timing.attributed("ghmirror.project"),
            psycopg.connect(**hub_config.database.connect_kwargs(), cursor_factory=timing.TimedCursor) as connection,
        ):
            connection.execute("SELECT 4799")
        assert server.write_textfile(context)
        text = (tmp_path / "agent_hub_mirror.prom").read_text(encoding="utf-8")
        assert server.write_textfile(context)
        later = (tmp_path / "agent_hub_mirror.prom").read_text(encoding="utf-8")
    # the statements of a lane job by its name, as in the hub's file; the longest one is that of the interval
    named = 'process="mirror",owner="job ghmirror.project",statement="'
    assert f"\nagent_hub_statements_total{{{named}" in text
    [longest] = [line for line in text.splitlines() if line.startswith("agent_hub_statement_duration_seconds_max{")]
    assert named in longest
    assert float(longest.rsplit(" ", 1)[1]) > 0
    [after] = [line for line in later.splitlines() if line.startswith("agent_hub_statement_duration_seconds_max{")]
    assert float(after.rsplit(" ", 1)[1]) == 0
    assert '\nagent_hub_statement_info{process="mirror",statement="' in text
    assert "agent_hub_request" not in text
    assert "\nagent_hub_mirror_textfile_timestamp_seconds " in text
    samples = [line for line in text.splitlines() if not line.startswith("#")]
    assert all('{process="mirror"' in line for line in samples[1:])
    assert server.labelled("# HELP a_total x") == "# HELP a_total x"
    assert server.labelled('a_total{b="c d"} 3') == 'a_total{process="mirror",b="c d"} 3'
    assert server.labelled("a_total 3") == 'a_total{process="mirror"} 3'


def test_only_the_process_that_works_writes_the_textfile_while_two_overlap(
    hub_config: HubConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A release: the new process starts on standby beside the old one, and takes over when that one stops. The file
    holds the old one's counters until then and the new one's afterwards, never those of the process without a duty."""
    runs = Runs()
    first, second = (Mirror(hub_config, jobs=noted(runs, name)) for name in ("first", "second"))
    names = {id(first.context): "first", id(second.context): "second"}
    file = tmp_path / server.FILE_NAME

    def write(context: Any) -> bool:
        file.write_text(names[id(context)], encoding="utf-8")
        return True

    monkeypatch.setattr(server, "write_textfile", write)
    assert not first.textfile(first.context)  # no duty yet
    first.start()
    try:
        until(lambda: first.duty.held == ALL)
        assert first.textfile(first.context)
        second.start()
        until(lambda: second.duty.present)
        assert not second.textfile(second.context)
        assert file.read_text(encoding="utf-8") == "first"
    finally:
        first.stop()
        try:
            until(lambda: second.duty.held == ALL)
            assert second.textfile(second.context)
            assert not first.textfile(first.context)
            assert file.read_text(encoding="utf-8") == "second"
        finally:
            second.stop()


def test_a_process_that_lost_the_duty_replaces_nothing_of_the_next_holder(
    hub_config: HubConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The duty passes while the old holder writes, and the old holder still remembers it. The new holder begins no
    write before that one ended, so its own file is the later one; afterwards the old holder writes nothing, since the
    database is asked and not its memory."""
    first, second = (Mirror(hub_config, jobs=[]) for _ in range(2))
    names = {id(first.context): "first", id(second.context): "second"}
    file = tmp_path / server.FILE_NAME
    writing, go_on = threading.Event(), threading.Event()
    key = (duty.LOCK_CLASS, duty.key_of(server.FILE_DUTY))

    def write(context: Any) -> bool:
        if names[id(context)] == "first" and not go_on.is_set():
            writing.set()
            assert go_on.wait(30)
        file.write_text(names[id(context)], encoding="utf-8")
        return True

    monkeypatch.setattr(server, "write_textfile", write)
    kwargs = {**hub_config.database.connect_kwargs(), "autocommit": True}
    wrote: list[bool] = []
    try:
        with psycopg.connect(**kwargs) as old, psycopg.connect(**kwargs) as new:
            for mirror, session in ((first, old), (second, new)):  # both remember the duty, of their own session
                mirror.duty.held, mirror.duty.pid = ALL, session.info.backend_pid
            assert old.execute(duty.TRY, key).fetchone() == (True,)
            assert not second.textfile(second.context)  # remembered, and not held at the database
            assert not file.exists()
            slow = threading.Thread(target=lambda: wrote.append(first.textfile(first.context)), daemon=True)
            slow.start()
            assert writing.wait(30)
            old.execute(duty.UNLOCK, key)
            assert new.execute(duty.TRY, key).fetchone() == (True,)
            assert not second.textfile(second.context)  # the old holder has not ended its write
            assert not file.exists()
            go_on.set()
            slow.join(30)
            assert wrote == [True]
            assert second.textfile(second.context)
            assert not first.textfile(first.context)  # it remembers the duty still
            assert file.read_text(encoding="utf-8") == "second"
    finally:
        go_on.set()
        first.pool.close()
        second.pool.close()


def test_the_app_is_verified_only_after_the_others_named_the_quota(
    hub_config: HubConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    learned: list[bool] = []
    mirror = Mirror(hub_config, jobs=[])

    def verified(_context: Any) -> bool:
        learned.append(mirror.link.learned.is_set())
        return True

    monkeypatch.setattr(server, "keep_verified", verified)
    mirror.start()
    try:
        until(lambda: learned)
    finally:
        mirror.stop()
    assert learned[0]


# --- as a real process ---

DELIVERIES = 400


class Process:
    """`python -m agent_hub.mirror.server`, or with `hub` the hub itself, on the test's database."""

    def __init__(self, database: HubDatabase, offset: int, *, hub: bool = False) -> None:
        self.port = free_port(offset)
        environ = {name: value for name, value in os.environ.items() if not name.startswith("AGENT_HUB_")}
        environ.update(hub_environ(database), **{"AGENT_HUB_PORT" if hub else "AGENT_MIRROR_PORT": str(self.port)})
        self.process = subprocess.Popen(
            [sys.executable, "-m", "agent_hub" if hub else "agent_hub.mirror.server"],
            env=environ,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL if hub else subprocess.PIPE,  # nobody reads the hub's log while it runs
            text=True,
        )

    def state(self, path: str = "/health") -> str | None:
        """What the health check at `path` says, None while nothing answers there."""
        try:
            return str(asked(self.port, path)[1].get("status"))
        except OSError:
            return None

    def end(self, number: int) -> tuple[int, str]:
        """Send the signal and wait for the end: the exit code and what the process wrote."""
        self.process.send_signal(number)
        _out, error = self.process.communicate(timeout=30)
        return self.process.returncode, error


def store_some(writer: psycopg.Connection[Any], first: int, count: int) -> int:
    """`count` deliveries, each of a pull request of its own; the last one's `seq`."""
    seq = 0
    for number in range(first, first + count):
        sent = Sent("pull_request", gh.pull_request(double(), pull(number), "opened", 2000 + number))
        seq = stored(writer, sent, system_clock())
    return seq


def position(writer: psycopg.Connection[Any]) -> int:
    row = writer.execute("SELECT seq FROM hub.gh_position WHERE name = 'projector'").fetchone()
    assert row is not None
    return int(row[0])


def projected(writer: psycopg.Connection[Any]) -> tuple[int, int]:
    """The deliveries the projector counted, each once in the transaction that projected it, and the pull requests."""
    counted = writer.execute("SELECT COALESCE(sum(count), 0) FROM hub.gh_count").fetchone()
    pulls = writer.execute("SELECT count(*) FROM hub.gh_pull").fetchone()
    assert counted is not None
    assert pulls is not None
    return int(counted[0]), int(pulls[0])


def test_a_crash_a_release_and_a_restart_of_either_process_lose_no_delivery(
    scene_db: HubDatabase, hub_config: HubConfig, writer: psycopg.Connection[Any]
) -> None:
    """The mirror process is killed in the middle of a pass: the one beside it goes on where the last commit stood.
    That one ends in order: the hub goes on, and answers requests all the time. The hub restarts, with deliveries
    stored meanwhile. Every delivery is projected exactly once."""

    def hub_app() -> FastAPI:
        lanes = standin.apart(check_jobs(concat_sequences(JOBS)))[1]
        return create_app(hub_config, jobs=lanes)

    last = store_some(writer, 1, DELIVERIES)
    first = Process(scene_db, 22)
    second = None
    try:
        until(lambda: position(writer) > 0)
        code, _error = first.end(signal.SIGKILL)
        killed_at = position(writer)
        assert code == -signal.SIGKILL
        assert 0 < killed_at < last, "the kill met no running pass"
        second = Process(scene_db, 23)
        until(lambda: position(writer) == last)
        assert projected(writer) == (DELIVERIES, DELIVERIES)
        assert duty.mirror_present(writer)
        with TestClient(hub_app(), base_url=hub_config.public.origin) as client:
            last = store_some(writer, 1001, 20)
            until(lambda: position(writer) == last)
            assert client.get("/v1/health").status_code == 200
            code, error = second.end(signal.SIGTERM)
            assert (code, "mirror process stopped" in error) == (0, True)
            assert not duty.mirror_present(writer)
            last = store_some(writer, 2001, 20)
            assert client.get("/v1/health").status_code == 200
            took = until(lambda: position(writer) == last)  # the hub took the jobs
            print(f"report=takeover_by_the_hub seconds={took:.2f}")
            assert took < 5
        last = store_some(writer, 3001, 20)  # the hub is down
        time.sleep(1.0)
        assert position(writer) < last
        with TestClient(hub_app(), base_url=hub_config.public.origin):
            until(lambda: position(writer) == last)
    finally:
        for found in (first, second):
            if found is not None and found.process.poll() is None:
                found.end(signal.SIGKILL)
    assert projected(writer) == (DELIVERIES + 60, DELIVERIES + 60)


def test_a_crash_of_the_hub_loses_no_delivery_whichever_process_runs_the_jobs(
    scene_db: HubDatabase, writer: psycopg.Connection[Any]
) -> None:
    """The hub is killed in the middle of a pass it runs itself: a mirror process started afterwards goes on where the
    last commit stood. The hub is killed again beside that process: the jobs run on. Every delivery is projected
    exactly once."""
    last = store_some(writer, 1, DELIVERIES)
    running = [Process(scene_db, 24, hub=True)]
    try:
        until(lambda: position(writer) > 0, 60)
        assert running[0].end(signal.SIGKILL)[0] == -signal.SIGKILL
        killed_at = position(writer)
        assert 0 < killed_at < last, "the kill met no running pass"
        running.append(Process(scene_db, 25))
        until(lambda: position(writer) == last, 60)
        assert projected(writer) == (DELIVERIES, DELIVERIES)
        running.append(Process(scene_db, 26, hub=True))
        until(lambda: running[2].state("/v1/health") is not None, 60)
        assert running[2].end(signal.SIGKILL)[0] == -signal.SIGKILL
        last = store_some(writer, 1001, 20)
        assert until(lambda: position(writer) == last) < 5
        assert running[1].state() == "active"
    finally:
        for found in running:
            if found.process.poll() is None:
                found.end(signal.SIGKILL)
    assert projected(writer) == (DELIVERIES + 20, DELIVERIES + 20)
