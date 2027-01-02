"""The mirror process: `python -m agent_hub.mirror.server` (ADR-4716 section 2).

It runs the lane jobs (`agent_hub.mirror.LANE_JOBS`) apart from the hub, from the hub's image and with the hub's
environment (`AGENT_HUB_*`, `agent_hub.config.load_config`), so both read the same configuration and switches.
It serves no request of the Agent API; without it the hub runs the same jobs itself (`agent_hub.mirror.standin`).

- **Address**: `AGENT_MIRROR_HOST` (default `127.0.0.1`) and `AGENT_MIRROR_PORT` (default 8791), only for
  `GET /health`.
- **Health**: 200 while the duties were looked at within `LOOK_SECONDS` and no pass runs longer than its bound
  (`STUCK_SECONDS`), else 503; the JSON body names the state, the jobs this process runs and how long each pass has run.
  The state is `active` with a duty, `standby` beside another mirror process, and `waiting` while the one App is not
  verified: before the first verification and after a refusal.
- **When it takes over**: at once without the settings of the one App of DFX Agent, else once the App is verified in
  this process (`ready`), so a process that cannot read GitHub never takes the jobs from the hub; when the App is
  refused later, it gives them back (`agent_hub.mirror.duty`).
- **Its own work**: it verifies the one App (`keep_verified`), writes what its GitHub clients measured
  (`github_budgets.jobs.flush_hub_meter`), and writes `agent_hub_mirror.prom` (`write_textfile`) beside the hub's file,
  the last one only while it has the duty of the reconciliation (`FILE_DUTY`): two processes overlap at a release, and
  the one on standby would replace the counters of the one that works. Each write proves that duty at the database
  under the lock `WRITER`, so a process that lost it replaces nothing of the next holder (`Mirror.textfile`).
- **Its end**: SIGTERM and SIGINT halt the lanes, wait up to `STOP_SECONDS` for the running passes and give the duties
  back; the exit code is 0. A pass beyond its bound cannot be ended from outside its thread, so the process ends itself
  with `EXIT_STUCK`: its locks fall free, the hub or a second mirror process takes over, and the container's restart
  policy starts it again. Exit code 2 is a wrong configuration, 3 a failed start (no database), as the hub's.
"""

from __future__ import annotations

import json
import logging
import logging.config
import os
import signal
import sys
import threading
import time
from collections.abc import Callable, Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from agent_hub import github_calls, signals
from agent_hub.app import configure_registries
from agent_hub.cli import EXIT_CONFIG, EXIT_START_FAILED, SWITCH_INTERVAL_S, log_config
from agent_hub.clock import system_clock
from agent_hub.config import ConfigError, HubConfig, load_config
from agent_hub.db.pool import HubPool, transaction
from agent_hub.deliveryledger import ledger
from agent_hub.dfx_app import boundary, shared, socket_key
from agent_hub.dfx_app import jobs as app_jobs
from agent_hub.github_budgets import hub_meter
from agent_hub.github_budgets import jobs as budget_jobs
from agent_hub.http import timing
from agent_hub.http.context import HubContext
from agent_hub.http.limits import RateLimiter
from agent_hub.http.readlog import ReadLog
from agent_hub.jobs import Job, check_jobs
from agent_hub.mirror import duty
from agent_hub.mirror.duty import Duty
from agent_hub.mirror.lane import Lane
from agent_hub.mirror.link import Link
from agent_hub.mirror.standin import apart, lane_pool
from agent_hub.pulls import etag_figures, github_app, reconciler
from agent_hub.pulls import metrics as pull_metrics
from agent_hub.registry import JOBS, concat_sequences
from agent_hub.scheduler import settings
from agent_hub.storage import textfile

LOG = logging.getLogger("agent_hub.mirror")
HOST = "AGENT_MIRROR_HOST"
PORT = "AGENT_MIRROR_PORT"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8791
EXIT_STUCK = 4
STOP_SECONDS = 20.0
"""How long a stop waits for the running passes; the container's grace period is longer (runbook hub-operation.md)."""
WATCH_SECONDS = 1.0
LOOK_SECONDS = 15.0
"""The oldest look at the duties of a healthy process: as long as the database keeps a silent session of it
(`duty.IDLE_SECONDS`)."""
STUCK_SECONDS = {"ghmirror.project": 120.0, "github_budgets.fold": 120.0}
STUCK_DEFAULT_SECONDS = 600.0
"""The longest pass of a lane job: a projector's pass takes at most `projector.PASS_LIMIT` deliveries and the fold stops
after `FOLD_PASS_S`; the other three wait for GitHub, the ledger's pass by its own deadline within its lease, and the
reconciliation of a repository by the timeouts of its requests."""
VERIFY_LOOK_SECONDS = 20.0
VERIFY_AGAIN_SECONDS = 480.0
"""How long a verification of the one App is kept before it is renewed: within `provider.VERIFY_SECONDS` (600), so no
read of the jobs has to verify first, and less often than the hub's own job, which also decides on a new grant."""
VERIFY_RETRY_SECONDS = app_jobs.INTERVAL_SECONDS
"""The wait after a verification that failed, as the hub's own job waits: a refused App is not asked for more often."""
TEXTFILE_SECONDS = 60.0
LEARN_SECONDS = 5.0
"""How long the first verification waits for the quota the others know: `link.ANSWER_SECONDS` and the connect; without a
database it goes on, since a request to GitHub is then the smaller harm than a process that never gets ready."""
FILE_NAME = "agent_hub_mirror.prom"
FILE_DUTY = reconciler.NAME
"""The job whose duty makes a process the writer of the file: the lane that sends most requests to GitHub."""
WRITER = 999
"""The key, in the class of `duty.LOCK_CLASS`, a process holds while it writes the file; no key of a job is as high."""
WRITES = "SELECT pg_catalog.pg_try_advisory_xact_lock(%s, %s)"
"""Take the lock of a class and a key until the transaction ends, without waiting; whether it was free."""
HOLDS = (
    "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_locks l WHERE l.locktype = 'advisory' AND l.classid = %s"
    " AND l.objid = %s AND l.objsubid = 2 AND l.granted AND l.mode = 'ExclusiveLock' AND l.pid = %s"
    " AND l.database = (SELECT d.oid FROM pg_catalog.pg_database d WHERE d.datname = pg_catalog.current_database()))"
)
"""Whether the session of a backend holds the lock of a class and a key of this database now."""
REQUESTS = "agent_hub_request"
"""The start of the names of every series about requests (`timing.prom_lines`)."""


class _Verified:
    """When this process verified the one App last and when that failed since (monotonic), None without."""

    at: float | None = None
    failed_at: float | None = None


def keep_verified(context: Any, *, timer: Callable[[], float] = time.monotonic) -> bool:
    """One look at the one App of DFX Agent: build and verify its provider while it is not ready, and again after
    `VERIFY_AGAIN_SECONDS`, but not within `VERIFY_RETRY_SECONDS` of a failure; whether it tried."""
    if _Verified.failed_at is not None and timer() - _Verified.failed_at < VERIFY_RETRY_SECONDS:
        return False
    provider = shared.current()
    if (
        provider is not None
        and provider.ready()
        and _Verified.at is not None
        and timer() - _Verified.at < VERIFY_AGAIN_SECONDS
    ):
        return False
    if app_jobs.verified(context) is None:
        _Verified.failed_at = timer()
    else:
        _Verified.at, _Verified.failed_at = timer(), None
    return True


def ready(config: Any) -> bool:
    """Whether this process can run the jobs: without the settings of the one App at once, else once it is verified
    (module docstring)."""
    if config.dfx_app is None or config.core_repos_org is None or not boundary.production(config.public.origin):
        return True
    provider = shared.current()
    return provider is not None and provider.ready()


def render(wall: float, hooks: frozenset[str], found: timing.Snapshot) -> str:
    """The body of `agent_hub_mirror.prom`: the counters this process keeps in its memory and the durations of its
    statements by job (`found`), each with the label `process="mirror"`, so they stay apart from the hub's own series of
    the same names. The series of requests are left out: this process answers none of the Agent API."""
    lines = [
        *(line for line in timing.prom_lines(found) if REQUESTS not in line.partition("{")[0]),
        *github_calls.CALLS.lines(),
        *etag_figures.lines(github_app.kept_by_client()),
        *pull_metrics.READ_FAILURES.lines(),
        *ledger.STATS.lines(hooks),
    ]
    written = [
        "# HELP agent_hub_mirror_textfile_timestamp_seconds Unix time the mirror process wrote this file.",
        "# TYPE agent_hub_mirror_textfile_timestamp_seconds gauge",
        f"agent_hub_mirror_textfile_timestamp_seconds {round(wall, 3)}",
    ]
    return "\n".join([*written, *(labelled(line) for line in lines)]) + "\n"


def labelled(line: str) -> str:
    """A line of the text format with the label `process="mirror"` added first; a comment stays as it is."""
    if line.startswith("#"):
        return line
    name, brace, rest = line.partition("{")
    if brace:
        return f'{name}{{process="mirror",{rest}'
    name, _, value = line.partition(" ")
    return f'{name}{{process="mirror"}} {value}'


def write_textfile(context: Any) -> bool:
    """Write `agent_hub_mirror.prom` into the hub's textfile directory; False without one."""
    directory = context.config.textfile_dir
    if directory is None:
        return False
    body = render(time.time(), ledger.current_hooks(context.config), timing.TIMINGS.snapshot(interval=True))
    textfile.write_atomic(directory, body, name=FILE_NAME)
    timing.TIMINGS.written()  # as the hub's file (`textfile.write`): the longest durations begin anew
    return True


class Mirror:
    """The running mirror process (module docstring)."""

    def __init__(self, config: HubConfig, *, jobs: list[Job] | None = None, pool: HubPool | None = None) -> None:
        self.config = config
        self.pool = lane_pool(config, "agent-hub-mirror") if pool is None else pool
        socket_key.resume()  # the App's key may be read, also after a stop of an earlier start in this process
        # without `github_tokens`: this process merges nothing, so it holds no source of the merge writer's tokens
        self.context = HubContext(
            config=config,
            pool=self.pool,
            clock=system_clock,
            signer=config.signer(),
            resolvers={},
            limiter=RateLimiter(system_clock),
            read_log=ReadLog(self.pool),
        )
        lane_jobs = apart(check_jobs(concat_sequences(JOBS)))[1] if jobs is None else jobs
        self.link = Link(self.context, duty.MIRROR)
        own = (
            Job("mirror.verify", VERIFY_LOOK_SECONDS, self.verify),
            Job("mirror.hub_meter", hub_meter.FLUSH_SECONDS, budget_jobs.flush_hub_meter),
            Job("mirror.textfile", TEXTFILE_SECONDS, self.textfile),
        )
        self.own = [Lane(job, self.context) for job in own]
        """What this process does for itself, whoever holds the duties."""
        self.duty = Duty(
            duty.MIRROR,
            [Lane(job, self.context) for job in lane_jobs],
            config.database.connect_kwargs(),
            ready=lambda: ready(config),
            on_message=self.link.take,
            on_connected=self.link.connected,
            on_tick=self.link.tick,
        )

    def verify(self, context: Any) -> bool:
        """`keep_verified`, the first time once the other processes named the quota they know (`Link.learned`)."""
        self.link.learned.wait(LEARN_SECONDS)
        return keep_verified(context)

    def textfile(self, context: Any) -> bool:
        """`write_textfile` while this process has the duty `FILE_DUTY`; whether it wrote. One session of the database
        holds that duty at a time, so a standby never replaces the counters of the process that works.

        What this process remembers of its duty (`Duty.held`) may be older than the database, and the duty may pass
        while the file is written. So the write runs inside a transaction that holds the lock `WRITER` and has asked the
        database whether the session of this process's duty holds `FILE_DUTY` now. Two writes never overlap, and each
        was proven inside its own turn, so the writes follow each other as the holders did: a process that lost the
        duty ends its write before the next holder begins one, and begins none after it. A taken lock is not waited
        for: the other process is writing, and this one writes at its next pass.

        The backend is named by its number, which the server gives to another session once this one ended; that a
        session of the other process's duty gets the same number before this process has seen its loss is not ruled
        out and not expected."""
        pid = self.duty.pid  # before `held`: a new session of the duty has another number, and the database says no
        if pid is None or FILE_DUTY not in self.duty.held:
            return False
        with transaction(context.pool) as connection:
            proven = (WRITES, (duty.LOCK_CLASS, WRITER)), (HOLDS, (duty.LOCK_CLASS, duty.key_of(FILE_DUTY), pid))
            for statement, values in proven:  # in this order: the duty is asked for under the lock
                row = connection.execute(statement, values).fetchone()
                if row is None or not row[0]:
                    return False
            return write_textfile(context)

    def start(self) -> None:
        settings.bind(self.config)
        reconciler.scope_kept(True)
        self.link.attach()
        for lane in self.own:
            lane.begin()
        self.duty.start()

    def stop(self) -> bool:
        """The orderly end; whether every pass of a lane job ended in time."""
        socket_key.stop()  # a pending key delivery ends now, not at its deadline (ADR-1759 section 5)
        ended = self.duty.stop(STOP_SECONDS)
        for lane in self.own:
            lane.stop(1.0)
        self.link.detach()
        reconciler.scope_kept(False)
        reconciler.reset()
        self.pool.close()
        return ended

    def stuck(self) -> list[str]:
        """The lane jobs whose running pass is beyond its bound."""
        return [
            lane.job.name
            for lane in self.duty.lanes
            if lane.running_for() > STUCK_SECONDS.get(lane.job.name, STUCK_DEFAULT_SECONDS)
        ]

    def health(self) -> tuple[int, dict[str, Any]]:
        """The answer of `GET /health`, from memory."""
        looked = time.monotonic() - self.duty.looked_at
        stuck = self.stuck()
        held = self.duty.held
        state = "active" if held else "standby" if self.duty.present else "waiting"
        body = {
            "status": state,
            "looked_seconds": round(looked, 1),
            "stuck": stuck,
            "jobs": {
                lane.job.name: {"duty": lane.job.name in held, "pass_seconds": round(lane.running_for(), 1)}
                for lane in self.duty.lanes
            },
        }
        return (503 if stuck or looked > LOOK_SECONDS else 200), body


def _handler(mirror: Mirror) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            status, body = mirror.health() if self.path == "/health" else (404, {"status": "not_found"})
            data = json.dumps(body).encode("ascii")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: Any) -> None:
            """No line per health check."""

    return Handler


def address(environ: Mapping[str, str]) -> tuple[str, int]:
    """`AGENT_MIRROR_HOST` and `AGENT_MIRROR_PORT`; a wrong port is a `ConfigError` that names no value."""
    raw = environ.get(PORT) or str(DEFAULT_PORT)
    if not raw.isascii() or not raw.isdigit() or not 1 <= int(raw) <= 65535:
        raise ConfigError(f"{PORT} must be a port between 1 and 65535")
    return environ.get(HOST) or DEFAULT_HOST, int(raw)


def serve(mirror: Mirror, server: ThreadingHTTPServer, stop: threading.Event) -> int:
    """Run until `stop` is set or a pass is stuck; the exit code."""
    threading.Thread(target=server.serve_forever, name="agent-hub-mirror-health", daemon=True).start()
    mirror.start()
    LOG.info("mirror process started")
    try:
        while not stop.wait(WATCH_SECONDS):
            stuck = mirror.stuck()
            if stuck:
                LOG.error("mirror process ends itself: %s runs beyond its bound", ",".join(stuck))
                return EXIT_STUCK
        mirror.stop()
        LOG.info("mirror process stopped")
        return 0
    finally:
        server.shutdown()
        server.server_close()


def main(environ: Mapping[str, str] | None = None) -> int:
    """Start the process from the environment and run it to its end; the exit code (module docstring)."""
    env = os.environ if environ is None else environ
    logging.config.dictConfig(log_config())
    try:
        config = load_config(env)
        host, port = address(env)
    except ConfigError as error:
        print(f"agent-hub-mirror: {error}", file=sys.stderr)
        return EXIT_CONFIG
    signals.configure()
    configure_registries(config)
    try:
        mirror = Mirror(config)
    except Exception:
        LOG.error("mirror process: no database at the start", exc_info=True)
        return EXIT_START_FAILED
    try:
        server = ThreadingHTTPServer((host, port), _handler(mirror))
    except OSError:
        LOG.error("mirror process: the address of the health check is taken", exc_info=True)
        mirror.pool.close()
        return EXIT_START_FAILED
    stop = threading.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda _number, _frame: stop.set())
    sys.setswitchinterval(SWITCH_INTERVAL_S)
    return serve(mirror, server, stop)


if __name__ == "__main__":
    code = main()
    logging.shutdown()
    os._exit(code)  # a stuck pass holds its thread, and no thread of this process has work left that must end
