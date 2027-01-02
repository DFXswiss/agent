"""The main command `agent-hub` / `python -m agent_hub`: discovered subcommands, `serve`, configuration errors."""

from __future__ import annotations

import gc
import logging
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn

from agent_hub import app as app_module
from agent_hub import cli
from agent_hub.config import load_config
from agent_hub.coordinator import passes
from agent_hub.http import timing
from agent_hub.mirror import duty
from agent_hub.mirror import server as mirror_server
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import TEST_HUB_SEED, HubDatabase, hub_environ

HUB_VARIABLES = ("AGENT_HUB_",)
NOT_PRODUCTION = "agent-hub: dfx_app.disabled reason=not_production ignored=none\n"
"""The start line of every hub outside production (ADR-1759 section 0, `agent_hub.dfx_app.boundary.start_line`): the
test hub's origin is no production origin, and it sets none of the real DFX access settings."""


def free_port(offset: int) -> int:
    """A port of this work package's range when it is set, else a free ephemeral port."""
    base = os.environ.get("WP_PORT_BASE")
    if base:
        return int(base) + offset
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@pytest.fixture(autouse=True)
def kept_loggers() -> Iterator[None]:
    """A hub started in this process applies its log configuration (`cli.log_config`) to the loggers it names - the
    placement logger at INFO with a handler of its own among them. Each test leaves them as it found them, so a later
    test in the same process captures only what it asks for."""
    names = sorted(cli.log_config()["loggers"])
    kept: dict[str, tuple[int, list[logging.Handler], bool, bool]] = {}
    for name in names:
        logger = logging.getLogger(name)
        kept[name] = (logger.level, list(logger.handlers), logger.propagate, logger.disabled)
    yield
    for name, (level, handlers, propagate, disabled) in kept.items():
        logger = logging.getLogger(name)
        logger.setLevel(level)
        logger.handlers[:] = handlers
        logger.propagate = propagate
        logger.disabled = disabled


@pytest.fixture
def clean_environ(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in list(os.environ):
        if name.startswith("AGENT_HUB_") and name != "AGENT_HUB_TEST_POSTGRES":
            monkeypatch.delenv(name)
    return monkeypatch


def set_environ(monkeypatch: pytest.MonkeyPatch, environ: dict[str, str]) -> None:
    for name, value in environ.items():
        monkeypatch.setenv(name, value)


def test_subcommands_are_discovered() -> None:
    parser = cli.build_parser()
    help_text = parser.format_help()
    assert "serve" in help_text
    assert "migrate" in help_text


def test_the_log_configuration_adds_the_placement_log_to_uvicorns() -> None:
    """ADR-626 §2: uvicorn's own loggers stay as uvicorn sets them; the placement logger writes INFO on its handler."""
    settings = cli.log_config()
    assert settings["loggers"][cli.PLACEMENT_LOGGER] == {"handlers": ["default"], "level": "INFO"}
    assert settings["loggers"]["uvicorn.error"] == uvicorn.config.LOGGING_CONFIG["loggers"]["uvicorn.error"]
    assert settings["disable_existing_loggers"] is False
    assert cli.PLACEMENT_LOGGER not in uvicorn.config.LOGGING_CONFIG["loggers"]


def test_the_log_configuration_shows_which_process_takes_the_jobs_of_the_mirror() -> None:
    """ADR-4716 section 3: the hub and the mirror process write each takeover at INFO, under the name they log with."""
    assert cli.log_config()["loggers"][cli.MIRROR_LOGGER] == {"handlers": ["default"], "level": "INFO"}
    assert cli.MIRROR_LOGGER == duty.LOG.name == mirror_server.LOG.name


def test_the_log_configuration_shows_the_passes_of_the_coordinator() -> None:
    """The runbook of the trial judges passes by their lines. Red before: no logger wrote them, because the root logger
    of the served hub lets nothing below WARNING through."""
    assert cli.log_config()["loggers"][cli.COORDINATOR_LOGGER] == {"handlers": ["default"], "level": "INFO"}
    assert passes.LOG.name == cli.COORDINATOR_LOGGER


def test_no_line_of_the_server_names_the_query_of_a_request() -> None:
    """A search text may name a person: uvicorn's own line of a request, and that of a WebSocket, names the path alone;
    every other text of a line stays as it is."""
    settings = cli.log_config()
    assert all(handler["filters"] == ["without_query"] for handler in settings["handlers"].values())
    cut = settings["filters"]["without_query"]["()"]()

    def shown(name: str, text: str, *args: object) -> str:
        record = logging.LogRecord(name, logging.INFO, __file__, 1, text, args, None)
        assert cut.filter(record) is True
        return record.getMessage()

    line = '%s - "%s %s HTTP/%s" %d'
    target = "/v1/platform/fleet?q=Erika%20Muster&part=devices"
    named = shown("uvicorn.access", line, "127.0.0.1:5", "GET", target, "1.1", 200)
    assert named == '127.0.0.1:5 - "GET /v1/platform/fleet HTTP/1.1" 200'
    socket_line = shown("uvicorn.error", '%s - "WebSocket %s" [accepted]', "127.0.0.1:5", "/v1/stream?q=Erika")
    assert socket_line == '127.0.0.1:5 - "WebSocket /v1/stream" [accepted]'
    assert shown("uvicorn.error", "Started server process [%d]", 7) == "Started server process [7]"
    assert shown("agent_hub.scheduler", "%s", "/a?b") == "/a?b"


def test_the_hub_does_not_start_without_its_blob_store(
    clean_environ: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADR-5846: no store, no start - before the database is opened; a new piece never falls back to the database."""
    set_environ(clean_environ, hub_environ(AGENT_HUB_BLOB_STORE_DIR=""))
    assert cli.main(["serve"]) == cli.EXIT_CONFIG
    assert capsys.readouterr().err == (
        "agent-hub: AGENT_HUB_BLOB_STORE_DIR is not set: the hub stores large bytes outside the database (ADR-5846)\n"
    )
    set_environ(clean_environ, hub_environ(AGENT_HUB_BLOB_STORE_DIR=str(tmp_path / "missing")))
    assert cli.main(["serve"]) == cli.EXIT_CONFIG
    assert capsys.readouterr().err == (
        "agent-hub: AGENT_HUB_BLOB_STORE_DIR must be the absolute path of an existing directory\n"
    )

    def read_only(_descriptor: int) -> None:
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(os, "fsync", read_only)
    set_environ(clean_environ, hub_environ(AGENT_HUB_BLOB_STORE_DIR=str(tmp_path)))
    assert cli.main(["serve"]) == cli.EXIT_CONFIG
    error = capsys.readouterr().err
    assert error == "agent-hub: AGENT_HUB_BLOB_STORE_DIR is not a directory the hub can write and sync (OSError)\n"
    assert str(tmp_path) not in error


def test_configuration_error(clean_environ: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    set_environ(clean_environ, hub_environ(AGENT_HUB_SIGNING_KEY="ZZ" + TEST_HUB_SEED[2:]))
    assert cli.main(["serve"]) == cli.EXIT_CONFIG
    error = capsys.readouterr().err
    assert error.startswith("agent-hub: AGENT_HUB_SIGNING_KEY must be")
    assert TEST_HUB_SEED[2:] not in error


def test_a_retired_fixed_limit_is_named_once_and_the_hub_starts(
    clean_environ: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """ADR-075 addendum 2: an older configuration with `AGENT_HUB_VMS_PER_WG` starts; the setting is ignored."""
    set_environ(clean_environ, hub_environ(AGENT_HUB_VMS_PER_WG="100"))
    started: list[Any] = []

    def serve(config: Any) -> int:
        started.append(config)
        return 0

    clean_environ.setattr(cli, "serve", serve)
    assert cli.main(["serve"]) == 0
    assert capsys.readouterr().err == (
        "agent-hub: config.ignored name=AGENT_HUB_VMS_PER_WG reason=fixed_limit_removed\n" + NOT_PRODUCTION
    )
    assert started[0].retired == ("AGENT_HUB_VMS_PER_WG",)


def test_the_removed_switch_of_the_moves_is_named_once_and_the_hub_starts(
    clean_environ: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """ADR-1284: an older configuration with `AGENT_HUB_CAPACITY_MOVE` starts; the switch is gone, the moves are on."""
    set_environ(clean_environ, hub_environ(AGENT_HUB_CAPACITY_MOVE="0"))
    started: list[Any] = []

    def serve(config: Any) -> int:
        started.append(config)
        return 0

    clean_environ.setattr(cli, "serve", serve)
    assert cli.main(["serve"]) == 0
    assert capsys.readouterr().err == (
        "agent-hub: config.ignored name=AGENT_HUB_CAPACITY_MOVE reason=switch_removed\n" + NOT_PRODUCTION
    )
    assert started[0].retired == ("AGENT_HUB_CAPACITY_MOVE",)


def test_owner_database_stops_the_start(clean_environ: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    set_environ(clean_environ, hub_environ(AGENT_HUB_OWNER_DATABASE="postgresql://x"))
    assert cli.main([]) == cli.EXIT_CONFIG
    assert "AGENT_HUB_OWNER_DATABASE must not be set" in capsys.readouterr().err


def test_migrate_is_a_discovered_subcommand(
    clean_environ: pytest.MonkeyPatch, migrated_db: HubDatabase, capsys: pytest.CaptureFixture[str]
) -> None:
    set_environ(clean_environ, migrated_db.migrate_env())
    assert cli.main(["migrate"]) == 0
    assert capsys.readouterr().out.startswith("unchanged ")


def run_in_thread(argv: list[str]) -> tuple[threading.Thread, list[Any]]:
    result: list[Any] = []

    def target() -> None:
        try:
            result.append(cli.main(argv))
        except BaseException as error:  # SystemExit from uvicorn
            result.append(error)

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread, result


IDLE_PROBE_S = 5.5
"""Longer than uvicorn's default idle limit (5 s) that caused the keep-alive race of KOR-18."""


def answered(data: bytes) -> bool:
    """True when `data` holds a complete answer (head and `content-length` bytes of body)."""
    head, found, rest = data.partition(b"\r\n\r\n")
    if not found:
        return False
    lengths = [line.split(b":")[1] for line in head.split(b"\r\n") if line.lower().startswith(b"content-length:")]
    return len(rest) >= int(lengths[0])


def assert_idle_connection_kept(port: int) -> None:
    """Two requests on one connection with an idle pause longer than 5 s: the second is answered."""
    request = b"GET /v1/health HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
    with socket.create_connection(("127.0.0.1", port), timeout=10) as conn:
        for pause in (0.0, IDLE_PROBE_S):
            time.sleep(pause)
            conn.sendall(request)
            answer = b""
            while not answered(answer):
                chunk = conn.recv(65536)
                assert chunk, "the hub closed the idle connection"
                answer += chunk
            assert answer.startswith(b"HTTP/1.1 200")


def test_serve_in_process(
    clean_environ: pytest.MonkeyPatch, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    port = free_port(10)
    set_environ(clean_environ, hub_environ(migrated_db, AGENT_HUB_PORT=str(port)))
    servers: list[uvicorn.Server] = []
    monkeypatch.setattr(cli, "SERVER_OBSERVERS", [servers.append])
    gc.unfreeze()  # what the run froze before this test (`tests/platform/heap.py`): only the hub's own freeze counts
    assert gc.get_freeze_count() < 10_000
    interval = sys.getswitchinterval()
    thread, result = run_in_thread(["serve"])
    deadline = time.monotonic() + 15
    body: dict[str, Any] = {}
    while time.monotonic() < deadline and not body:
        try:
            body = httpx.get(f"http://127.0.0.1:{port}/v1/health", timeout=1).json()
        except httpx.HTTPError:
            time.sleep(0.05)
    assert body.get("ok") is True
    # ADR-414: the served hub runs with the short switch interval; this test process gets its own back at the end
    assert sys.getswitchinterval() == pytest.approx(0.0002)
    response = httpx.get(f"http://127.0.0.1:{port}/v1/config", timeout=10)
    assert response.headers["content-security-policy"].startswith("default-src 'none'")
    assert "server" not in response.headers
    assert servers[0].config.timeout_keep_alive == cli.KEEP_ALIVE_S
    # the served hub's pool and its open connections, as its watch reads them (`agent_hub.http.loadwatch`)
    server = servers[0]
    assert isinstance(server, cli.HubServer)
    assert server.hub_pool() is not None
    assert server.http_connections() >= 0
    # ADR-1300: the served hub froze what its start built (`agent_hub.app.freeze_start_heap`)
    assert gc.get_freeze_count() > 10_000
    # ADR-626 §2: the running hub writes the placement log (INFO) to a handler, not only under pytest's caplog
    placement = logging.getLogger(cli.PLACEMENT_LOGGER)
    assert placement.isEnabledFor(logging.INFO)
    assert placement.handlers
    assert_idle_connection_kept(port)
    servers[0].should_exit = True
    thread.join(15)
    gc.unfreeze()
    assert result == [0]
    assert sys.getswitchinterval() == interval


def test_the_served_hub_takes_the_bound_of_a_slow_request(
    clean_environ: pytest.MonkeyPatch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`AGENT_HUB_SLOW_REQUEST_MS` sets the bound of `hub.slow` and `hub.stall`; before its lifespan the server has no
    pool and no connection."""
    monkeypatch.setattr(timing, "SLOW_SECONDS", timing.SLOW_SECONDS)
    server = cli.build_server(load_config(hub_environ(AGENT_HUB_SLOW_REQUEST_MS="250")))
    assert timing.SLOW_SECONDS == 0.25
    assert isinstance(server, cli.HubServer)
    assert server.hub_pool() is None
    assert server.http_connections() == 0


def test_serve_fails_without_a_database(
    clean_environ: pytest.MonkeyPatch, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    unreachable = free_port(11)
    url = f"postgresql://writer:{'0' * 64}@127.0.0.1:{unreachable}/hub?sslmode=disable"
    set_environ(clean_environ, hub_environ(AGENT_HUB_DATABASE=url, AGENT_HUB_PORT=str(free_port(12))))
    monkeypatch.setattr(app_module, "POOL_OPEN_TIMEOUT_SECONDS", 0.5)
    interval = sys.getswitchinterval()
    thread, result = run_in_thread([])
    thread.join(30)
    [stop] = result
    assert isinstance(stop, SystemExit)
    assert stop.code == cli.EXIT_START_FAILED
    assert sys.getswitchinterval() == interval  # also after a failed start
    assert "0" * 64 not in caplog.text


def test_python_m_agent_hub_starts_and_stops(migrated_db: HubDatabase) -> None:
    port = free_port(13)
    environ = {name: value for name, value in os.environ.items() if not name.startswith("AGENT_HUB_")}
    environ.update(hub_environ(migrated_db, AGENT_HUB_PORT=str(port)))
    process = subprocess.Popen(
        [sys.executable, "-m", "agent_hub"], env=environ, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    try:
        deadline = time.monotonic() + 20
        ok = False
        while time.monotonic() < deadline and not ok:
            try:
                ok = httpx.get(f"http://127.0.0.1:{port}/v1/health", timeout=1).status_code == 200
            except httpx.HTTPError:
                time.sleep(0.1)
        assert ok
        process.send_signal(signal.SIGTERM)
        _, stderr = process.communicate(timeout=20)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    statement_budget.fail_on_slow_statements(stderr)  # every slow statement of the hub process fails the test
    # An orderly shutdown exits with 0 (no re-raise of SIGTERM, ACC-M0 open point).
    assert process.returncode == 0
    assert "Application shutdown complete" in stderr
    # the lines of the requests and of the watch reach the process's standard error (`docker logs`, the log egress)
    assert "hub.request method=GET route=/v1/health kind=plain status=200 " in stderr
    assert "hub.load reason=heartbeat in_flight=" in stderr
    assert TEST_HUB_SEED not in stderr
    assert migrated_db.writer_password not in stderr
