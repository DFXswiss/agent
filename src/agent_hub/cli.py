"""The main command `agent-hub` / `python -m agent_hub` (00-overview.md sections 5.1 and 7).

Without a subcommand, and with `serve`, it runs the hub with the configuration of 03-api.md section 2 (uvicorn on
`AGENT_HUB_HOST:AGENT_HUB_PORT`, lifespan required, no proxy headers trusted). Further subcommands are discovered:
every `agent_hub/<area>/cli.py` defines `register(subparsers)`, adds its parser and sets `handler(args) -> exit code`
(e.g. `agent-hub migrate` of the database area). Exit codes: 0 stopped, 2 configuration error (the message names the
variable, never its value), 3 the start failed (uvicorn's code, e.g. no database within the pool timeout). On SIGTERM
or SIGINT the hub shuts down in order and exits with 0: it first closes its live channels (every browser stream gets
`resync {hub_restart}` and ends, every device socket is closed with 1012; otherwise uvicorn would wait for the open
streams forever), then uvicorn finishes the open requests and runs the lifespan shutdown (jobs stopped, read log
written, pool closed). Unlike plain uvicorn, `HubServer` does not re-raise the signal after the orderly shutdown, so
supervisors see a clean exit instead of -15. While it serves, its event loop's default executor counts the waits for a
worker thread (`agent_hub.http.timing.TimedExecutor`), a watch thread writes the stall of the loop and the load
(`agent_hub.http.loadwatch`), and another keeps which work holds a lock others wait for (`agent_hub.db.lockwatch`).

Idle connections (KOR-18): the server keeps an idle HTTP connection for `KEEP_ALIVE_S` (uvicorn's default is 5 s).
The side that closes an idle connection first must be the client, otherwise a request sent at that moment is lost.
The runner reuses a connection for at most 2 s, browsers repeat such a request themselves, and a reverse proxy in front
must reuse its upstream connections for less than `KEEP_ALIVE_S` (cloudflared's default is 90 s, nginx's 60 s; see
the hub operation runbook).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import copy
import logging
import os
import socket
import sys
import threading
from collections.abc import Callable, Generator, Sequence
from typing import Any

import psycopg
import uvicorn
from fastapi import FastAPI
from uvicorn.config import LOGGING_CONFIG

from agent_hub import __version__, github_access
from agent_hub.app import Pool, create_app
from agent_hub.config import ConfigError, HubConfig, load_config
from agent_hub.db.lockwatch import LockWatch
from agent_hub.device.rehearsal import LOGGER as CONNECTIONS_LOGGER
from agent_hub.health.memory import LOGGER as MEMORY_LOGGER
from agent_hub.health.restarts import LOGGER as RESTART_LOGGER
from agent_hub.http import timing
from agent_hub.http.loadwatch import LoadWatch
from agent_hub.http.timing import LOGGER as TIMING_LOGGER
from agent_hub.registry import CLI, callables
from agent_hub.storage import blobs
from agent_hub.stream.service import close_streams

EXIT_CONFIG = 2
EXIT_START_FAILED = 3
KEEP_ALIVE_S = 120
"""Seconds an idle connection is kept: well above every client's idle time (runner 2 s, proxies 60-90 s)."""
SWITCH_INTERVAL_S = 0.0002
"""`sys.setswitchinterval` of the served hub (CPython default 5 ms): a worker thread gives the interpreter lock up at
every round trip to the database and waited up to the whole interval for it while another thread computed, with its
connection lent all the while (ADR-414, the same value as the runner's `lifecycle.SWITCH_INTERVAL_S` and the guest's
`control.SWITCH_SECONDS`)."""
# Called with the server before it runs (embedding, tests that stop it through `should_exit`).
SERVER_OBSERVERS: list[Callable[[uvicorn.Server], object]] = []


class HubServer(uvicorn.Server):
    """uvicorn's server with the hub's shutdown order and a clean exit after a signal (module docstring), and the watch
    of its load (`serve`)."""

    def __init__(self, config: uvicorn.Config, app: FastAPI) -> None:
        super().__init__(config)
        self.hub_app = app

    async def serve(self, sockets: list[socket.socket] | None = None) -> None:
        """Serve with the hub's default executor (`agent_hub.http.timing.TimedExecutor`, Python's number of worker
        threads for the general lane, as many each for the device lane and the report lane and half as many for the
        start lane) and the watch of the load (`agent_hub.http.loadwatch`) and of the waits in the database
        (`agent_hub.db.lockwatch`) from before the start to after the stop."""
        loop = asyncio.get_running_loop()
        executor = timing.TimedExecutor(timing.default_workers())
        loop.set_default_executor(executor)
        watch = LoadWatch(
            loop,
            loop_thread=threading.get_ident(),
            slow_seconds=timing.SLOW_SECONDS,
            executor=executor,
            pool=self.hub_pool,
            connections=self.http_connections,
        )
        waits = LockWatch(self.watch_connection)
        watch.start()
        waits.start()
        try:
            await super().serve(sockets)
        finally:
            waits.stop()
            watch.stop()

    def hub_pool(self) -> Pool | None:
        """The pool of the running hub; None before its lifespan opened it."""
        context = getattr(self.hub_app.state, "hub", None)
        return getattr(context, "pool", None)

    def watch_connection(self) -> psycopg.Connection[Any] | None:
        """A connection of its own for the watch of the waits (`agent_hub.db.lockwatch`), outside both pools; None
        while the hub has not opened its pool."""
        if self.hub_pool() is None:
            return None
        database = self.hub_app.state.hub.config.database
        return psycopg.connect(**database.connect_kwargs(), autocommit=True, cursor_factory=timing.TimedCursor)

    def http_connections(self) -> int:
        """The HTTP and WebSocket connections the server holds open now."""
        return len(self.server_state.connections)

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        await close_streams(self.hub_app)
        await super().shutdown(sockets)

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None, None, None]:
        with super().capture_signals():
            try:
                yield
            finally:
                self._captured_signals.clear()  # handled by the orderly shutdown: no re-raise


PLACEMENT_LOGGER = "agent_hub.scheduler"
"""The logger of the placement log lines `scheduler.placed` and `scheduler.waiting` (ADR-819 section 11)."""
MIRROR_LOGGER = "agent_hub.mirror"
"""The logger of the lines `mirror duty: role=… took …` of the hub and the mirror process, and of the start and the stop
of the latter (ADR-4716 section 3)."""
COORDINATOR_LOGGER = "agent_hub.coordinator"
"""The logger of the line of each counted pass, `coordinator.sweep pass seconds=…` and `coordinator.step pass seconds=…`
(`agent_hub.coordinator.passes`), and of `coordinator.writes …`."""


class WithoutQuery(logging.Filter):
    """Cuts the query off uvicorn's own line of a request or a WebSocket, which names the whole request target: a search
    text (`q`, `search`) may name a person, and no text a reader searches for belongs into the log of the process
    (03-api.md section 1; `agent_hub.http.timing` names no query either)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name.startswith("uvicorn") and isinstance(record.args, tuple):
            record.args = tuple(
                arg.partition("?")[0] if isinstance(arg, str) and arg.startswith("/") else arg for arg in record.args
            )
        return True


def log_config() -> dict[str, Any]:
    """uvicorn's logging configuration plus the placement log (ADR-626 §2), the durations of requests and
    statements (`TIMING_LOGGER`, `agent_hub.http.timing`), the passes of `health.memory_release` (`MEMORY_LOGGER`,
    `agent_hub.health.memory`), the line `hub.start` (`RESTART_LOGGER`, `agent_hub.health.restarts`) and the line
    `hub.device_connections` (`CONNECTIONS_LOGGER`, `agent_hub.device.rehearsal`), which process takes and leaves the
    jobs of the webhook mirror (`MIRROR_LOGGER`), and the passes of the coordinator (`COORDINATOR_LOGGER`), all at INFO
    on uvicorn's `default` handler (stderr). The timing, memory, start and connection lines are not passed on to the
    root logger (`propagate` false); the placement, mirror and coordinator lines are. No line of uvicorn names the query
    of a request (`WithoutQuery`)."""
    settings: dict[str, Any] = copy.deepcopy(LOGGING_CONFIG)
    settings["filters"] = {"without_query": {"()": WithoutQuery}}
    for handler in settings["handlers"].values():
        handler["filters"] = ["without_query"]
    settings["loggers"][PLACEMENT_LOGGER] = {"handlers": ["default"], "level": "INFO"}
    settings["loggers"][MIRROR_LOGGER] = {"handlers": ["default"], "level": "INFO"}
    settings["loggers"][COORDINATOR_LOGGER] = {"handlers": ["default"], "level": "INFO"}
    settings["loggers"][TIMING_LOGGER] = {"handlers": ["default"], "level": "INFO", "propagate": False}
    settings["loggers"][MEMORY_LOGGER] = {"handlers": ["default"], "level": "INFO", "propagate": False}
    settings["loggers"][RESTART_LOGGER] = {"handlers": ["default"], "level": "INFO", "propagate": False}
    settings["loggers"][CONNECTIONS_LOGGER] = {"handlers": ["default"], "level": "INFO", "propagate": False}
    return settings


def build_server(config: HubConfig) -> uvicorn.Server:
    """The uvicorn server of the hub app; a request over `AGENT_HUB_SLOW_REQUEST_MS` writes its line `hub.slow`."""
    timing.configure(slow_seconds=config.slow_request_ms / 1000)
    app = create_app(config, freeze_heap=True)
    settings = uvicorn.Config(
        app,
        host=config.bind_host,
        port=config.bind_port,
        lifespan="on",
        proxy_headers=False,
        server_header=False,
        timeout_keep_alive=KEEP_ALIVE_S,
        log_level="info",
        log_config=log_config(),
    )
    return HubServer(settings, app)


def serve(config: HubConfig) -> int:
    """Run the hub until it is stopped; a failed start exits with `EXIT_START_FAILED` (raised by uvicorn)."""
    server = build_server(config)
    for observer in SERVER_OBSERVERS:
        observer(server)
    interval = sys.getswitchinterval()
    sys.setswitchinterval(SWITCH_INTERVAL_S)
    try:
        server.run()
    finally:
        sys.setswitchinterval(interval)
    return 0


def serve_command(_args: argparse.Namespace) -> int:
    try:
        config = load_config(os.environ)
    except ConfigError as error:
        print(f"agent-hub: {error}", file=sys.stderr)
        return EXIT_CONFIG
    unusable = blobs.unusable(config.blob_store_dir)
    if unusable is not None:  # no store, no start: a new piece never falls back to the database (ADR-5846)
        print(f"agent-hub: {unusable}", file=sys.stderr)
        return EXIT_CONFIG
    for name in config.retired:
        reason = "switch_removed" if name == "AGENT_HUB_CAPACITY_MOVE" else "fixed_limit_removed"  # ADR-1284
        print(f"agent-hub: config.ignored name={name} reason={reason}", file=sys.stderr)
    from agent_hub.dfx_app import boundary  # noqa: PLC0415 - the package imports the configuration's names

    disabled = boundary.start_line(config.public.origin, config.real_access_ignored)
    if disabled is not None:  # outside the production hub no real DFX access (ADR-1759 section 0): one line, no value
        print(disabled, file=sys.stderr)
    refused = github_access.start_line(config.github_refused, config.features.environment)
    if refused is not None:  # a credential not provisioned for this hub and organization is not loaded (ADR-1778)
        print(refused, file=sys.stderr)
    return serve(config)


def build_parser() -> argparse.ArgumentParser:
    """The parser with `serve` and every discovered subcommand."""
    parser = argparse.ArgumentParser(prog="agent-hub", description="agent.dfx.swiss platform hub")
    parser.add_argument("--version", action="version", version=f"agent-hub {__version__}")
    subparsers = parser.add_subparsers(dest="command", metavar="command")
    serve_parser = subparsers.add_parser("serve", help="run the hub (the default without a command)")
    serve_parser.set_defaults(handler=serve_command)
    for _area, register in callables(CLI):
        register(subparsers)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse the arguments and run the chosen command."""
    args = build_parser().parse_args(argv)
    handler: Callable[[argparse.Namespace], int] = getattr(args, "handler", serve_command)
    return int(handler(args))
