"""The hub process of a trial: the real app on one database, which a restart ends and builds again.

`HubProcess.open` migrates a database, builds the scene (an organization, a workgroup the hub leads, two devices) on a
first hub, and starts the hub of the trial: the app with the production environment's switches (its public address is
the production one, `ORIGIN`), its GitHub App provider built by the hub's own job `dfx_app.verify`, and every request
to GitHub answered by the stand-in. `restart` ends that app, clears what a process keeps in memory (`MEMORY` and the
holders beside it) and starts it anew on the same database.

No request leaves the process: the transports of `httpx` that reach a network raise while a trial runs.
"""

from __future__ import annotations

import copy
import dataclasses
import functools
import importlib
import io
import logging
import tarfile
import uuid
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import httpx
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from psycopg import sql

from agent_core.record.connection import parse_connection_string
from agent_hub import github_access, github_echo, signals
from agent_hub.automerge import hubdecide, hubfacts, selfmerge
from agent_hub.config import load_config
from agent_hub.coordinator import finish, texts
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
from agent_hub.prflow import live
from agent_hub.pulls import queue as pull_queue
from agent_hub.pulls import reader as pull_reader
from agent_hub.pulls import ready as pull_ready
from agent_hub.pulls import skips, told
from agent_hub.registry import JOBS, concat_sequences
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.stream import publish
from tests.platform.hub.automerge.test_executor_handover import kept
from tests.platform.hub.conftest import (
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
MEMORY = (
    ("agent_hub.automerge.hubdecide", "_FINISHED_AFTER"),
    ("agent_hub.automerge.hubdecide", "_UNLINKED_AFTER"),
    ("agent_hub.automerge.hubdecide", "_GONE"),
    ("agent_hub.automerge.hubdecide", "_GONE_FLOOR"),
    ("agent_hub.coordinator.carry", "_after"),
    ("agent_hub.coordinator.jobs", "_after"),
    ("agent_hub.coordinator.scope", "_after"),
    ("agent_hub.coordinator.writes", "_after"),
    ("agent_hub.earlystop.jobs", "_after"),
    ("agent_hub.movedtarget.jobs", "_after"),
    ("agent_hub.openpulls.jobs", "_after"),
    ("agent_hub.prflow.cistatus", "_AFTER"),
    ("agent_hub.prflow.cistatus", "_DUE"),
    ("agent_hub.prflow.dispatch", "RESUME"),
    ("agent_hub.prflow.jobs", "_after"),
    ("agent_hub.prflow.runchecks", "_LATE_AFTER"),
    ("agent_hub.prflow.runchecks", "_TRIED"),
    ("agent_hub.prflow.runchecks", "_SCANNED"),
    ("agent_hub.scheduler.reschedule", "_AFTER"),
    ("agent_hub.scheduler.reschedule", "_JUDGED"),
    ("agent_hub.supervision.jobs", "_after"),
)
"""The lists and mappings in which modules of these areas keep a place or a time between two passes: a new process has
them as the module makes them."""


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


class NoNetwork(AssertionError):
    """The hub tried to reach a network."""


def _refused(*_args: Any, **_options: Any) -> Any:
    raise NoNetwork("a request left the stand-in of GitHub")


def _no_files() -> bytes:
    """The archive `pulls.skips` reads: it looks for skipped tests only, and the trial has none."""
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz"):
        pass
    return data.getvalue()


def _memory() -> dict[tuple[str, str], Any]:
    found = {}
    for module, name in MEMORY:
        value = getattr(importlib.import_module(module), name, None)
        if value is not None:  # a module may lose its cursor: the trial follows the hub, it does not hold it
            found[(module, name)] = copy.copy(value)
    return found


def _restore(kept: dict[tuple[str, str], Any]) -> None:
    for (module, name), value in kept.items():
        held = getattr(importlib.import_module(module), name)
        if isinstance(held, list):
            held[:] = value
        else:
            held.clear()
            held.update(value)


class Notes(logging.Handler):
    """The warnings and errors the hub logged, by their first words, with the first full line of each."""

    def __init__(self, clock: VirtualClock) -> None:
        super().__init__(logging.WARNING)
        self._clock = clock
        self.counts: dict[str, int] = {}
        self.first: dict[str, str] = {}
        self.slow: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        line = record.getMessage()
        if record.name == timing.LOGGER:
            self.slow.append(line[:400])
            return
        key = f"{record.name} {record.msg}"[:120]
        self.counts[key] = self.counts.get(key, 0) + 1
        if key not in self.first:
            text = line if record.exc_info is None else f"{line} {record.exc_info[1]!r}"
            self.first[key] = f"{self._clock.elapsed():.0f}s {text[:600]}"


class HubProcess:
    """The app, its database and the scene (module docstring)."""

    def __init__(self, clock: VirtualClock, github: GitHub, driver: Driver, *, leads: bool = True) -> None:
        """`leads`: the hub leads the pull requests of the scene's workgroup, the setting under trial."""
        self.clock = clock
        self.github = github
        self.driver = driver
        self.leads = leads
        self.audit_lock = AuditLock(timing.statement_done)
        driver.on_death = self.restart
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
        self._memory: dict[tuple[str, str], Any] = {}
        self._own: psycopg.Connection[Any] | None = None

    # --- begin and end ---

    def open(self) -> None:
        logging.getLogger("agent_hub").addHandler(self.notes)
        self._ends.append(lambda: logging.getLogger("agent_hub").removeHandler(self.notes))
        self._patched()
        self._memory = _memory()
        database = own_database(empty=False)
        found = database.__enter__()
        self._ends.append(lambda: database.__exit__(None, None, None))
        copy_template(found, migrated_template(found.admin_params))
        self.database = found
        with found.admin() as admin:
            names = {"start": sql.Literal(self.clock()), "writer": sql.Identifier(found.writer_role)}
            admin.execute(sql.SQL(DATABASE_CLOCK).format(**names))
        self.clock.moved = lambda now: self.execute("UPDATE trial.moment SET at = %s", now)
        self.config = load_config(hub_environ(found, AGENT_HUB_PUBLIC_URL=ORIGIN))
        self.pool = db_pool.open_pool(parse_connection_string(found.writer_url), min_size=2, max_size=20)
        self._ends.append(self.pool.close)
        self._start()  # the first hub knows no core organization: the scene makes it
        self._scene()
        self._stop()
        delivery = DfxAppDelivery(INSTALLATION, Path("/nonexistent/trial.sock"))
        self.config = dataclasses.replace(self.config, core_repos_org=self.desk.org, dfx_app=delivery)
        self._start()
        self._rebind()
        # the figures of the statements begin with the hub under trial, without what built the scene
        self._patch.setattr(timing, "TIMINGS", timing.Timings())
        self._patch.setattr(timing, "statement_done", self.audit_lock.done)

    def close(self) -> None:
        self.driver.close()
        self._stop()
        shared.configure(None)
        self.clock.moved = None
        for end in reversed(self._ends):
            end()
        self._patch.undo()

    def _patched(self) -> None:
        put = self._patch.setattr
        put(httpx.HTTPTransport, "handle_request", _refused)
        put(httpx.AsyncHTTPTransport, "handle_async_request", _refused)
        put(db_pool, "SESSION", db_pool.SESSION.replace("search_path = ", "search_path = trial, "))
        put(access, "SPREAD", timedelta(0))
        put(fleet_store, "KEEP_SECONDS", 0.0)
        put(hubfacts, "_monotonic", self.clock.monotonic)
        put(told, "_monotonic", self.clock.monotonic)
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
        scheduler_signals.wait()
        device_signals.wait()
        merge_engine.uninstall()
        running, self._running = self._running, None
        next(running, None)

    def _forget(self) -> None:
        """What ends with a process."""
        _restore(self._memory)
        hubfacts.reset()
        hubdecide.WAITING.clear()
        merging_jobs._Wired.done, merging_jobs._Wired.scope = False, None
        pull_reader._state["reader"] = None
        lane = pull_ready._Lane
        if lane.loop is not None:
            lane.loop.close()
        lane.app, lane.loop = None, None
        live.PACE[0] = live.Pace()
        github_echo.ECHO.switch(False)
        shared.configure(None)
        queue = pull_queue.QUEUE
        for held in (queue._waiting, queue._reading, queue._last_read):
            held.clear()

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
        with timing.attributed(job.name):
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
