"""The hub process of a trial: the real app on one database, which a restart ends and builds again.

`HubProcess.open` migrates a database, builds the scene (an organization, a workgroup the hub leads, two devices) on a
first hub, and starts the hub of the trial: the app with the production environment's switches (its public address is
the production one, `ORIGIN`), its GitHub App provider built by the hub's own job `dfx_app.verify`, and every request
to GitHub answered by the stand-in. `restart` ends that app, clears what a process keeps in memory (`memory.Memory`)
and starts it anew on the same database.

No request leaves the process: the transports of `httpx` that reach a network raise while a trial runs. The trial makes
roles and databases only on the throwaway server of `scripts/coordinator_trial_setup.sh` on this machine
(`local_server`); any other address ends it before it connects.
"""

from __future__ import annotations

import dataclasses
import functools
import io
import logging
import os
import tarfile
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import httpx
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from agent_core.record.connection import parse_connection_string
from agent_hub import github_access, github_echo, signals
from agent_hub.automerge import hubfacts, selfmerge
from agent_hub.config import load_config
from agent_hub.coordinator import finish, texts
from agent_hub.coordinator import jobs as coordinator_jobs
from agent_hub.db import pool as db_pool
from agent_hub.device import signals as device_signals
from agent_hub.device import state as device_state
from agent_hub.dfx_app import DfxAppDelivery, shared
from agent_hub.dfx_app.binding import Binding
from agent_hub.http import timing
from agent_hub.jobs import Job, check_jobs
from agent_hub.jobs.runner import spread_offsets
from agent_hub.mergepolicy import engine as merge_engine
from agent_hub.merging import jobs as merging_jobs
from agent_hub.merging.github_writer import AppWriter
from agent_hub.models import access
from agent_hub.orgs import logs
from agent_hub.platform import fleet_store
from agent_hub.pulls import queue as pull_queue
from agent_hub.pulls import ready as pull_ready
from agent_hub.pulls import skips, told
from agent_hub.registry import JOBS, concat_sequences
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.stream import publish
from tests.platform.hub.automerge.test_executor_handover import kept
from tests.platform.hub.conftest import (
    TEST_POSTGRES,
    HubHarness,
    copy_template,
    hub_environ,
    migrated_template,
    own_database,
    start_hub,
)
from tests.platform.hub.contexts.support import merge_account
from tests.platform.hub.coordinator.support import lead
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.dfx_app.support import ACCOUNT_ID, INSTALLATION
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import World
from tests.platform.hub.outbox.support import Outbox
from tests.platform.hub.tasks.support import Desk
from tests.platform.trial.clock import VirtualClock
from tests.platform.trial.driver import Driver
from tests.platform.trial.github import GitHub
from tests.platform.trial.load import AuditLock
from tests.platform.trial.memory import Memory
from tests.platform.trial.where import Builds, Calls, Judged, Statements

ORIGIN = "https://agent.dfx.swiss"
AREAS = (
    "automerge.",
    "autofix.",
    "coordinator.",
    "dfx_app.",
    "earlystop.",
    "failover.",
    "merging.",
    "movedtarget.",
    "openpulls.",
    "prflow.",
    "pulls.",
    "records.",
    "scheduler.",
    "supervision.",
)
"""The jobs of a trial by the start of their name: what leads, reads, decides and merges a pull request, and what
replaces a session that ended."""
DATABASE_CLOCK = """
CREATE SCHEMA trial;
CREATE UNLOGGED TABLE trial.moment (at timestamptz NOT NULL);
INSERT INTO trial.moment VALUES ({start});
CREATE FUNCTION trial.now() RETURNS timestamptz LANGUAGE sql STABLE AS 'SELECT at FROM trial.moment';
GRANT USAGE ON SCHEMA trial TO {writer};
GRANT SELECT, UPDATE ON trial.moment TO {writer};
"""
"""`now()` of the hub's statements in virtual time: some judge the age of what the hub stored by the database's clock
(`agent_hub.prflow.facts`), and against the real time every kept fact of a trial would be weeks old. The connections of
the pool find this function first (`_patched`)."""


SERVER = {"host": "127.0.0.1", "port": "55432"}
"""The throwaway PostgreSQL `scripts/coordinator_trial_setup.sh` starts, the only server a trial connects to."""
NAMED = frozenset({*SERVER, "user", "password", "dbname"})
"""What the connection string may name; everything else (`hostaddr`, `service`, `options`) could lead elsewhere."""
OVERRIDES = (
    "PGHOST",
    "PGHOSTADDR",
    "PGPORT",
    "PGSERVICE",
    "PGSERVICEFILE",
    "PGSYSCONFDIR",
    "PGOPTIONS",
    "PGTARGETSESSIONATTRS",
    "PGLOADBALANCEHOSTS",
)
"""The variables by which libpq takes another server or other settings than the connection string names."""


class NoNetwork(AssertionError):
    """The hub tried to reach a network."""


class NotLocal(AssertionError):
    """The trial was given another PostgreSQL than the throwaway one of its machine."""


def local_server(environ: Mapping[str, str]) -> None:
    """Refuse every PostgreSQL but `SERVER`. It only reads the variables and never repeats the string, which holds a
    password."""
    overrides = [name for name in OVERRIDES if environ.get(name)]
    if overrides:
        raise NotLocal(f"a trial takes no {', '.join(overrides)}: they could name another server")
    try:
        found = conninfo_to_dict(environ.get(TEST_POSTGRES, ""))
    except psycopg.ProgrammingError:
        raise NotLocal(f"{TEST_POSTGRES} is no connection string") from None
    others = sorted(found.keys() - NAMED)
    if others:
        raise NotLocal(f"{TEST_POSTGRES} names {', '.join(others)}, which could lead to another server")
    if {name: str(found.get(name)) for name in SERVER} != SERVER:
        raise NotLocal(f"{TEST_POSTGRES} must name {SERVER['host']}:{SERVER['port']} (coordinator_trial_setup.sh)")


def _no_files() -> bytes:
    """The archive `pulls.skips` reads: it looks for skipped tests only, and the trial has none."""
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz"):
        pass
    return data.getvalue()


SLOW_STATEMENT = "hub.statement "
"""The begin of the hub's line of a statement over its maximum. Its other line, `hub.slow`, is of a whole request, which
the trial judges by the route's own maximum (`invariants.slow`)."""
CAUSES = 4
"""How many exceptions behind the logged one an error names."""
MODES = "hub.task_mode"
"""The table in which the hub keeps what it decided of the pull requests of a task."""


def each(steps: Iterable[Callable[[], object]]) -> None:
    """Take every step, whatever became of those before it, then raise what failed."""
    failed: list[Exception] = []
    for step in steps:
        try:
            step()
        except Exception as error:
            failed.append(error)
    if failed:
        raise ExceptionGroup("the end of the trial's hub failed", failed)


def _raised(error: BaseException) -> str:
    """The exception and those it came from: a package may wrap the refusal of GitHub in an error of its own."""
    found: list[str] = []
    one: BaseException | None = error
    while one is not None and len(found) <= CAUSES:
        found.append(f"{one!r}"[:120])
        one = one.__cause__ or one.__context__
    return " from ".join(found)


class Notes(logging.Handler):
    """The warnings and errors the hub logged, by their first words, with the first full line of each; every error also
    with its time, for the judgement whether a disturbance explains it (`invariants`)."""

    def __init__(self, clock: VirtualClock) -> None:
        super().__init__(logging.WARNING)
        self._clock = clock
        self.counts: dict[str, int] = {}
        self.first: dict[str, str] = {}
        self.slow: list[str] = []
        self.errors: list[tuple[float, str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        line = record.getMessage()
        if record.name == timing.LOGGER and line.startswith(SLOW_STATEMENT):
            self.slow.append(line[:400])
            return
        key = f"{record.name} {record.msg}"[:120]
        self.counts[key] = self.counts.get(key, 0) + 1
        error = record.exc_info[1] if record.exc_info else None
        # without an exception the whole line, however long: an error over several pull requests names each
        # (`actors.explains`), and what is shown of it is cut only once it is judged (`invariants.unexplained`)
        text = line if error is None else f"{line[:200]} {_raised(error)}"
        if key not in self.first:
            self.first[key] = f"{self._clock.elapsed():.0f}s {text[:600]}"
        if record.levelno >= logging.ERROR:
            self.errors.append((self._clock.elapsed(), f"{record.name} {text}"))


class HubProcess:
    """The app, its database and the scene (module docstring)."""

    def __init__(self, clock: VirtualClock, github: GitHub, driver: Driver, *, leads: bool = True) -> None:
        """`leads`: the hub leads the pull requests of the scene's workgroup, the setting under trial. The stand-in of
        GitHub judges the hub's retries by it."""
        self.clock = clock
        self.github = github
        self.driver = driver
        self.leads = github.leads = leads
        self.audit_lock = AuditLock(timing.statement_done)
        self.statements, self.calls, self.builds = Statements(), Calls(), Builds()
        driver.on_death, driver.on_pass = self.restart, self.builds.passed
        self.notes = Notes(clock)
        self.published = publish.MemoryPublisher()
        self.restarts = 0
        self.ops: Ops
        self.desk: Desk
        self.fleet: Fleet
        self.hub: HubHarness
        self._key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self._patch = pytest.MonkeyPatch()
        self._ends: list[Callable[[], object]] = []
        self._running: Iterator[HubHarness] | None = None
        self._memory: Memory
        self.network: list[str] = []
        """Each attempt to reach a network, whatever the hub made of the refusal."""
        self._wrote = False
        self._own: psycopg.Connection[Any] | None = None

    # --- begin and end ---

    def open(self) -> None:
        local_server(os.environ)  # before anything connects
        logging.getLogger("agent_hub").addHandler(self.notes)
        self._ends.append(lambda: logging.getLogger("agent_hub").removeHandler(self.notes))
        self._patched()
        self._memory = Memory()
        database = own_database(empty=False)
        found = database.__enter__()
        self._ends.append(lambda: database.__exit__(None, None, None))
        copy_template(found, migrated_template(found.admin_params))
        self.database = found
        with found.admin() as admin:
            names = {"start": sql.Literal(self.clock()), "writer": sql.Identifier(found.writer_role)}
            admin.execute(sql.SQL(DATABASE_CLOCK).format(**names))
            self.statements.begin(admin, found.name)  # before the hub connects
        self.clock.moved = lambda now: self.execute("UPDATE trial.moment SET at = %s", now)
        self.config = load_config(hub_environ(found, AGENT_HUB_PUBLIC_URL=ORIGIN))
        self.pool = db_pool.open_pool(parse_connection_string(found.writer_url), min_size=2, max_size=20)
        self._ends.append(self.pool.close)
        self._start()  # the first hub knows no core organization: the scene makes it
        self._scene()
        self._stop()
        self._forget()
        delivery = DfxAppDelivery(INSTALLATION, Path("/nonexistent/trial.sock"))
        self.config = dataclasses.replace(self.config, core_repos_org=self.desk.org, dfx_app=delivery)
        self._start()
        self._rebind()
        self._measured()

    def _measured(self) -> None:
        """The figures of the statements begin with the hub under trial, without what built the scene."""
        self._patch.setattr(timing, "TIMINGS", timing.Timings())
        self._patch.setattr(timing, "statement_done", self._done)
        cursor, connection, request = timing.TimedCursor, timing.TimedConnection, timing.RequestClock
        self._patch.setattr(cursor, "fetchone", self.audit_lock.reading(cursor.fetchone))
        self._patch.setattr(cursor, "execute", self.statements.executing(cursor.execute))
        self._patch.setattr(connection, "_timed_command", self.statements.commanding(connection._timed_command))
        self._patch.setattr(request, "_record", self.calls.recording(request._record))
        self.notes.slow.clear()

    def _done(self, query: Any, seconds: float, *, command: bool = False, fixed: Any = None) -> None:
        """A statement of the hub was answered (`agent_hub.http.timing.statement_done`)."""
        self.audit_lock.done(query, seconds, command=command, fixed=fixed)
        self.statements.done(query, seconds, command=command, fixed=fixed)
        if isinstance(query, str) and MODES in query and not query.startswith("SELECT"):
            self._wrote = True

    def slow_statements(self) -> list[Judged]:
        """The statements the hub's timer saw over its budget, each with the server's own time."""
        with self.database.admin() as admin:
            return self.statements.judged(admin)

    def wrote(self) -> bool:
        """Whether the hub wrote something of a working mode since this was asked last (`actors.Crew.look`)."""
        found, self._wrote = self._wrote, False
        return found

    def close(self) -> None:
        """End everything the trial began; one end that fails keeps none of the others from its turn (`each`)."""
        each(
            [
                self.driver.close,
                self._stop,
                functools.partial(shared.configure, None),
                functools.partial(setattr, self.clock, "moved", None),
                *reversed(self._ends),
                self._patch.undo,
            ]
        )

    def _refused(self, request: httpx.Request) -> Any:
        self.network.append(f"{self.clock.elapsed():.0f}s {request.method} {request.url.host}")
        raise NoNetwork("a request left the stand-in of GitHub")

    def _patched(self) -> None:
        put = self._patch.setattr
        put(httpx.HTTPTransport, "handle_request", lambda _transport, request: self._refused(request))
        put(httpx.AsyncHTTPTransport, "handle_async_request", lambda _transport, request: self._refused(request))
        put(db_pool, "SESSION", db_pool.SESSION.replace("search_path = ", "search_path = trial, "))
        put(access, "SPREAD", timedelta(0))
        put(fleet_store, "KEEP_SECONDS", 0.0)
        put(hubfacts, "_monotonic", self.clock.monotonic)
        put(hubfacts, "_build_one", self.builds.building(hubfacts._build_one))
        # the error over late facts names every late pull request, not the five longest waits alone: one that no
        # disturbance explains must not hide behind five that one does (`actors.explains`)
        put(hubfacts, "LATE_SHOWN", hubfacts.WAITING_ROWS)
        put(told, "_monotonic", self.clock.monotonic)
        # the rest of a decided task ends in virtual time, or `coordinator.step` runs again and again until the real
        # clock has moved on; the driver measures the real time of a pass itself
        put(coordinator_jobs, "_monotonic", self.clock.monotonic)
        put(pull_queue.QUEUE, "_clock", self.clock.monotonic)
        put(pull_ready, "GATHER_SECONDS", 0.0)  # a real pause, in which nothing arrives in virtual time
        archive = httpx.MockTransport(lambda _request: httpx.Response(200, stream=httpx.ByteStream(_no_files())))
        put(skips, "SOURCE", [skips.Source(archive)])
        put(merging_jobs, "AppWriter", functools.partial(AppWriter, transport=self.github.transport()))
        build = functools.partial(
            shared.build,
            fetch=lambda _path: self._key,
            transport=self.github.transport(),
            clock=self.clock.epoch,
            binding=lambda _org, _app: Binding(INSTALLATION, ACCOUNT_ID),
        )
        put(shared, "build", build)
        # the scope of the installation asks GitHub again after a span of the process's clock
        put(github_access, "Scope", functools.partial(github_access.Scope, clock=self.clock.monotonic))

    # --- the process ---

    def _start(self) -> None:
        for cache in (logs.ORG_LOGS, logs.PLATFORM_LOGS):
            cache.clear()
        scheduler_signals._context.clear()
        device_signals._context.clear()
        device_state.configure()
        signals.configure()
        publish.set_publisher(self.published)
        self._running = start_hub(self.config, self.pool, self.clock)  # type: ignore[arg-type]
        self.hub = next(self._running)
        self.context = self.hub.app.state.hub
        selfmerge._BOUND[0] = self.config.features.enabled("hub_self_merge")
        merge_engine.install(self.context)

    def _stop(self) -> None:
        if self._running is None:
            return
        running, self._running = self._running, None
        each([scheduler_signals.wait, device_signals.wait, merge_engine.uninstall, lambda: next(running, None)])

    def _forget(self) -> None:
        """What ends with a process: its open loop and its switches, then everything its modules keep (`Memory`)."""
        if pull_ready._Lane.loop is not None:
            pull_ready._Lane.loop.close()
        github_echo.ECHO.switch(False)
        shared.configure(None)
        hubfacts.reset()
        self._memory.restore()

    def restart(self) -> None:
        """End the hub and start it again on the same database; its jobs begin anew with their delays."""
        self.restarts += 1
        self.driver.stop_jobs()
        self._stop()
        self._forget()
        self._start()
        self._rebind()
        self.start_jobs()

    def start_jobs(self) -> None:
        every = check_jobs(concat_sequences(JOBS))
        chosen = [job for job in every if job.name.startswith(AREAS)]
        self.driver.start_jobs(chosen, self.run_job, spread_offsets(every))

    def run_job(self, job: Job) -> object:
        with timing.attributed(job.name), self.builds.of_pass(job.name):
            return job.run(self.context)

    # --- the scene ---

    def _scene(self) -> None:
        world = World(self.hub)
        self.desk = Desk.build(world)
        self.fleet = Fleet(world)
        self.ops = Ops(Outbox(self.desk, self.fleet), self.fleet)
        lead(self.desk, enabled=self.leads)
        # the hub merges by itself only what an admin's task published, with the workgroup's merge account and within
        # its merge constraints (`agent_hub.automerge.admins`, `agent_hub.coordinator.finish`)
        self.desk.execute(
            "UPDATE hub.org_member SET role = 'admin' WHERE org_id = %s AND principal_id = %s",
            self.desk.org,
            self.desk.scene.writer.id,
        )
        merge_account(self.ops)
        kept(cast(Any, self.ops))

    def hold(self, task: str, number: int) -> object:
        """What the hub itself says keeps it from the merge of a pull request (`agent_hub.coordinator.finish`)."""
        found = self.rows(
            "SELECT p.repo_id, p.base, f.facts FROM hub.core_pull p JOIN hub.core_pull_facts f"
            " ON f.repo_id = p.repo_id AND f.number = p.number WHERE p.number = %s",
            number,
        )
        if not found:
            return "no facts"
        repo_id, base, facts = found[0]
        with self.pool.connection() as connection:
            return finish.hold_of(connection, uuid.UUID(task), repo_id, number, base, kept=facts)

    def _rebind(self) -> None:
        """The scene's clients speak with the hub that runs now."""
        world, scene = self.desk.scene.world, self.desk.scene
        world.hub = self.hub
        self.fleet.hub = self.hub
        self.fleet.platform.hub = self.hub
        for actor in (scene.admin, scene.writer, scene.reader):
            actor.client = self.hub.browser(uuid.UUID(actor.id))

    # --- reads of the trial's own ---

    def rows(self, query: str, *params: object) -> list[tuple[Any, ...]]:
        """A read of the trial, on a connection of its own, so it is no statement of the hub."""
        return self._connection().execute(query, params).fetchall()

    def execute(self, query: str, *params: object) -> None:
        self._connection().execute(query, params)

    def _connection(self) -> psycopg.Connection[Any]:
        if self._own is None:
            self._own = self.database.connect(self.database.writer_role, autocommit=True)
            self._ends.append(self._own.close)
        return self._own

    def review2_model(self, repo: str, base: str) -> str | None:
        return texts.review2_model(repo, base)
