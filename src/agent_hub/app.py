"""The hub app factory (00-overview.md section 5.1, ADR-027 section 4).

`create_app(config)` builds the FastAPI app: the routers of every area (`agent_hub/<area>/routes.py:router`, each a
`HubRouter`; a route without declaration or a method and path registered twice stops the build; the routes of a
feature that is off in the hub's environment are left out, `agent_hub.http.routing.served_routes`), the web build as
the last routes (`agent_hub.static_routes`), the key resolvers of the signature gate (`<area>/keys.py:RESOLVERS`), the
jobs (`<area>/jobs.py:JOBS`), the signal subscribers (`<area>/signals.py:SUBSCRIBERS`), the task fields
(`<area>/task_fields.py:FIELDS`), the fields of the per-reader object (`<area>/task_reader.py:FIELDS`) and the
notification kinds of work management (`<area>/notification_kinds.py:KINDS`). The
middleware stack is `SecurityHeaders` → `HubPipeline` → routes. Only `/v1/…` (API), `/assets/…` and the SPA routes
exist; none of the legacy routes (`/api/…`, `/sync/…`, `/auth/…`, `/pair…`, `/health`).

The lifespan opens the writer pool (unless one is given), verifies the stored platform log once
(`agent_hub.orgs.logs.warm_platform_state`) and the membership logs (`warm_org_logs`), does ahead what the first
requests of a process would do (`_first_requests_prepared`), starts the read-log writer, the live service of the process
(`agent_hub.stream.service`, `app.state.stream`: browser streams, device sockets, the LISTEN/NOTIFY bus) and the job
runner - with the jobs the lanes of the jobs a mirror process takes over (`agent_hub.mirror.standin`, ADR-4716) and one
build of the platform overview's stored answer (`agent_hub.platform.fleet_store`) - and on
shutdown closes the live channels, stops the jobs, writes the remaining read-log rows, stops the bus and closes the
pool it opened. A hub that runs its jobs with the switch `merge_executor` on puts the merge assessment in place as the
merge executor's assessor (`agent_hub.mergepolicy.engine.install`, ADR-1688) and restores the fail-closed one at stop.
"""

from __future__ import annotations

import asyncio
import gc
import re
from collections.abc import AsyncIterator, Callable, Iterable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any

import anyio.lowlevel
import psycopg
from fastapi import FastAPI
from psycopg_pool import ConnectionPool
from starlette.routing import BaseRoute

from agent_hub import __version__, signals, static_routes
from agent_hub.auth.keys import KeyResolver, check_resolvers
from agent_hub.automerge import review_columns, selfmerge
from agent_hub.clock import Clock, system_clock
from agent_hub.config import HubConfig
from agent_hub.db.pool import HubPool, open_served_pool
from agent_hub.device import decisions as device_decisions
from agent_hub.device import rehearsal
from agent_hub.device import state as device_state
from agent_hub.dfx_app import socket_key as dfx_socket_key
from agent_hub.dfx_app import tokens as dfx_tokens
from agent_hub.events import hooks as event_hooks
from agent_hub.events import store as event_store
from agent_hub.features import MERGE_CRITERIA_HUB, MERGE_EXECUTOR
from agent_hub.health import restarts as hub_restarts
from agent_hub.http import handlers, timing
from agent_hub.http.context import HubContext
from agent_hub.http.headers import SecurityHeaders
from agent_hub.http.limits import RateLimiter
from agent_hub.http.pipeline import HubPipeline
from agent_hub.http.readlog import READ_WINDOW_SECONDS, ReadLog
from agent_hub.http.routing import HubRouter, install_routes, route_spec, served_routes
from agent_hub.jobs import Job, check_jobs
from agent_hub.loki import pending as log_answers
from agent_hub.mergepolicy import engine as merge_engine
from agent_hub.merging import jobs as merging_jobs
from agent_hub.merging import policy as merging_policy
from agent_hub.mirror.standin import HubJobs
from agent_hub.notifications import kinds as notification_kinds
from agent_hub.notifications import preferences
from agent_hub.notifications import signals as notification_signals
from agent_hub.operations import later as registration_answers
from agent_hub.operations import limits as operation_limits
from agent_hub.orgs import logs as org_logs
from agent_hub.platform import fleet_store
from agent_hub.platform.routes import fleet_builds
from agent_hub.prflow import ready_writer
from agent_hub.records import outside
from agent_hub.registry import (
    DECISION_FIELDS,
    JOBS,
    KEY_RESOLVERS,
    OPERATION_DECISION_FIELDS,
    ROUTERS,
    SESSION_DECISION_FIELDS,
    RegistryError,
    concat_sequences,
    discover,
    merge_mappings,
)
from agent_hub.runplace import store as runplace_store
from agent_hub.scheduler import load as scheduler_load
from agent_hub.scheduler import occupancy as scheduler_occupancy
from agent_hub.sessions import rows as session_rows
from agent_hub.stream.service import StreamService
from agent_hub.subscriptions import orders as summary_orders
from agent_hub.subscriptions.rehearsal import Rehearsal
from agent_hub.tasks import completion
from agent_hub.tasks import days as task_days
from agent_hub.tasks import fields as task_fields
from agent_hub.tasks import query as task_query
from agent_hub.tasks import reader as task_reader
from agent_hub.workflows import conditions as transition_conditions

Pool = ConnectionPool[psycopg.Connection[Any]]
# How long the start waits for the first database connection before it fails (uvicorn then exits).
POOL_OPEN_TIMEOUT_SECONDS = 30.0


def discovered_routers() -> list[tuple[str, Any]]:
    """`(area, router)` of every area with a `routes.py`."""
    return discover(ROUTERS)


def collect_routes(routers: Iterable[tuple[str, Any]]) -> list[BaseRoute]:
    """The routes of the routers in order, followed by the web build; refuses undeclared and duplicate routes."""
    routes: list[BaseRoute] = []
    seen: set[tuple[str, str]] = set()
    for area, router in [*routers, ("static_routes", static_routes.router)]:
        if not isinstance(router, HubRouter):
            raise RegistryError(f"{area}: router must be a HubRouter")
        for route in router.routes:
            if route_spec(route) is None:
                raise RegistryError(f"{area}: route {getattr(route, 'path', '?')} has no hub declaration")
            path = re.sub(r"\{[^}]*\}", "{}", str(getattr(route, "path", "")))
            for method in sorted(getattr(route, "methods", None) or {"WEBSOCKET"}):
                if (method, path) in seen:
                    raise RegistryError(f"{area}: {method} {path} is registered twice")
                seen.add((method, path))
            routes.append(route)
    return routes


def configure_registries(config: HubConfig) -> None:
    """The registries the routes read on first use, discovered at the build of the app (`create_app`), so that no
    request imports their modules on the event loop (a broken registration stops the start instead of failing a
    request), and the parts of them that follow the hub's feature switches."""
    task_fields.configure()
    task_reader.configure()
    notification_kinds.configure()
    # `work_notifications` is a field of a settings body only while a preference key exists here (ADR-906 section 11)
    preferences.configure(config.features)
    task_query.configure()
    transition_conditions.configure()
    # the list of zone names is read from the zone database once (a walk of its directory): here, so that the
    # first request that names `tz` does not read it on the event loop
    task_days.zone_names()
    # a task row carries the fields of work management only while this hub serves the feature (ADR-906 section 11)
    session_rows.bind(config.features)
    # the device of a workgroup's booked Mac is the scheduler's preference only while the switch is on (ADR-1106)
    scheduler_load.bind(config.features)
    # auto-merge's decision takes the reviews of the review columns only while `records_decide` is on (its report path
    # has no switches at hand)
    review_columns.bind(config.features)
    # the hub merges every finished pull request by itself only while `hub_self_merge` is on (KONZEPT E-60)
    selfmerge.bind(config.features)
    # a resting task names what a pull request outside the core repositories lacks only while the hub keeps those
    outside.bind(config.features)
    # an open to-do keeps a task open only while the switch `task_todos` is on (pull-request-records.md)
    completion.bind(config.features)
    # the live builds of the images of the VMs count in the occupancy only while the switch is on (ML-05)
    scheduler_occupancy.bind(config.features)
    # the sealed event kinds of a feature that is off in this hub's environment are not taken (ADR-906 section 12)
    event_store.configure(config.features.off_kinds())
    # the sections of `GET /v1/device/state` (30 modules, about 9.4 ms on one CPU), the fields of its `decisions` and of
    # its sessions (ADR-820, about 3 ms) and the budget check of the operation protocol (about 1.4 ms) are read by the
    # device calls: discovered here, so that the first device calls of a process discover none of them (V1 of
    # docs/platform/hub-call-inventory/V1.md, ADR-1191); the outbox chains are discovered with the routers
    # (`agent_hub.outbox.routes`)
    device_state.configure()
    device_decisions.configure(DECISION_FIELDS)
    device_decisions.configure(SESSION_DECISION_FIELDS)
    # the fields of a registration's answer: read under the audit lock, so the first registration of a process looked
    # through every area with every writer of the hub behind it (ADR-5802)
    device_decisions.configure(OPERATION_DECISION_FIELDS)
    # the post-processors of new events: run under the audit lock by the first push of a process (ADR-5802)
    event_hooks.configure()
    operation_limits.configure()


def freeze_start_heap() -> None:
    """Collect once, then move every object the start built into the permanent generation (`gc.freeze`), right before
    the hub serves (ADR-1300).

    Those objects - modules, the routes, the models and their validators, the registries - live as long as the process.
    Each full collection of the collector walks every object of the oldest generation, so these alone made each one
    take tens of milliseconds, and it runs inside whichever request allocated at that moment. Frozen, they are no
    longer walked; what the hub allocates while it serves is collected as before."""
    gc.collect()
    gc.freeze()


def attributed_lifespan(
    serving: Callable[[FastAPI], AbstractAsyncContextManager[None]],
) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    """The lifespan of the app around `serving`: the statements of the start and the shutdown count under `task
    lifespan` (`agent_hub.http.timing`); the tasks started there name their own owner."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        with timing.attributed("lifespan", "task"):
            async with serving(app):
                yield

    return lifespan


async def _live_started(stream: StreamService, context: Any, *, run_jobs: bool) -> None:
    """Start the live service of the process. A process that runs its jobs binds the notification worker first, so its
    subscribers work from the first signal on: the signal of a device that connects right after the start is not one
    nobody takes (ADR-4581, `agent_hub.sessions.signals`); the job `notifications.bind_context` binds the same context
    again later."""
    if run_jobs:
        notification_signals.bind(context)
    await stream.start()


def _merging_started(context: Any, config: HubConfig, *, run_jobs: bool) -> bool:
    """The merge pieces at the hub's start: the executor's job decides with the merge assessment while its switch is on
    (ADR-1688), and auto-merge hands its orders to the executor in every process alike (ADR-1660 section 3); whether
    the assessor was put in place."""
    features = config.features
    missing = merging_jobs.not_wired(context, config)
    if missing is not None:  # the executor is on but has no writer: said once at the start, never a value (ADR-1778)
        merging_jobs.LOG.warning(missing)
    merging_policy.set_hand_over(
        features.enabled(MERGE_EXECUTOR)
        and features.enabled(MERGE_CRITERIA_HUB)
        # the writer's one token source by configuration (`merging.jobs.source_of`): the shared credential provider of
        # the one App of DFX Agent, else the organization's own installation with `writer=yes` (ADR-1778); the reader
        # App's settings are no condition of the shared provider's path
        and merging_jobs.source_of(context, config)[0] is not None
        # without the workgroups' own constraints kept the executor refuses every request (ADR-1316 D-7): the device
        # keeps carrying auto-merge out instead
        and merge_engine.keeps_criteria(),
        # only the organizations that token source can give a writer's token for now are handed over, read per report
        # from memory: the executor claims no other organization's request (`merging.policy.hand_over_orgs`)
        writable=merging_jobs.writable_of(context, config),
    )
    # a refusal for the missing permission `workflows` waits for the grant only where the job of the shared provider
    # watches it (`merging.policy.grant_watched`, `automerge.granted`): with the organization's own installation as
    # the writer nothing would clear that wait (Review 2 of #4187 at 515e2272)
    merging_policy.set_grant_watched(merging_jobs.source_of(context, config)[0] == merging_jobs.SHARED)
    # the writer of the installation's organization: the full one of the orchestration while the switch `hub_pr_live` is
    # on, else the Ready-only one while the hub marks a pull request ready itself; without the one App none
    ready_writer.register(config, wanted=ready_writer.wanted)
    return run_jobs and merge_engine.install(context)


async def _shutdown_begun(context: HubContext, stream: StreamService) -> None:
    """The first steps of the orderly shutdown: the row `stop` of `agent_hub.health.restarts` (before the jobs are
    stopped, which may take up to 10 s, so Docker's stop timeout does not turn an orderly deploy into an unclean
    start; only in a process that recorded its start, and a failure never holds the shutdown up), then the live
    streams; the bus stops after everything that stores events (`create_app`)."""
    await asyncio.to_thread(hub_restarts.stop, context)
    await stream.end_channels()


def _merging_stopped(*, installed: bool) -> None:
    if installed:
        merge_engine.uninstall()
    merging_policy.set_hand_over(False)
    merging_policy.set_grant_watched(False)
    ready_writer.unregister()


async def _answers_stopped(app: FastAPI, context: HubContext) -> None:
    """The answers made outside the requests end before the pool closes: a running build of the fleet's answer, the
    summary of the subscriptions being made, and the verification of a membership log."""
    await fleet_store.stop(app.state)
    await asyncio.to_thread(summary_orders.stop, context)
    await asyncio.to_thread(org_logs.LATER.stop)


async def _accepted_ended() -> None:
    """What was accepted and is answered later ends while the pool is open: the log queries record their outcome, the
    registrations their decision."""
    await log_answers.stop()
    await registration_answers.stop()


def _context_started(app: FastAPI, context: HubContext) -> None:
    """The app's context is in place; placed runs (ADR-1776): this app has served nothing yet, so a lease counts only
    one whole lease after its first request of placed runs, and the hub's own downtime never ends a target's attempt
    (`runplace_store`)."""
    app.state.hub = context
    runplace_store.started()


async def _pools(given: Pool | None, config: HubConfig, clock: Clock) -> tuple[Pool, HubPool | None]:
    """The pool the hub works with, and the same pool once more when the hub opened it itself and closes it at its
    stop: None for a pool of the caller."""
    if given is not None:
        return given, None
    # the device calls and every other borrower each get their own connections (`agent_hub.db.pool.HubPool`)
    # and what the summary reads is read once before the hub serves (ADR-2721)
    own_pool = await asyncio.to_thread(
        open_served_pool,
        config.database,
        timeout=POOL_OPEN_TIMEOUT_SECONDS,
        rehearse=Rehearsal(config, clock),
    )
    return own_pool, own_pool


async def _logs_verified(pool: Pool, config: HubConfig) -> None:
    """The stored logs are verified here, before the hub serves, not in the first request that needs one (ADR-1300): the
    whole platform log, then the membership logs, the longest first and within limits of time and memory. What the
    limits left out is verified outside the request that needs it (`agent_hub.orgs.logs.LaterLogs`)."""
    await asyncio.to_thread(org_logs.warm_platform_state, pool, config.platform_root_key)
    if not await asyncio.to_thread(org_logs.warm_org_logs, pool, config.platform_root_key):
        org_logs.LATER.begin(pool, config.platform_root_key)


async def _start_failed(own_pool: HubPool | None, runner: HubJobs) -> None:
    """A start that failed or was cancelled leaves no log to verify and no open pool."""
    org_logs.LATER.stop()
    await runner.discard()
    if own_pool is not None:
        await asyncio.to_thread(own_pool.close)


async def _first_requests_prepared(own_pool: HubPool | None, config: HubConfig, clock: Clock) -> None:
    """What every process does once and the first requests after its start did before (V1 of
    docs/platform/hub-call-inventory/V1.md, ADR-1191), before the hub listens: the asynchronous library loads its
    backend (thirteen modules, 5 to 31 ms on one CPU, on the event loop), which it does at its first use; and the
    connections of the device calls prepare the statements of the device state (`agent_hub.device.rehearsal.prepare`,
    at most about 5 s), when the hub opened the pool itself."""
    await anyio.lowlevel.checkpoint()
    if own_pool is not None:
        await asyncio.to_thread(rehearsal.prepare, own_pool, config, clock)


def create_app(
    config: HubConfig,
    *,
    pool: Pool | None = None,
    clock: Clock = system_clock,
    routers: Sequence[tuple[str, Any]] | None = None,
    resolvers: Mapping[str, KeyResolver] | None = None,
    jobs: Iterable[Job] | None = None,
    run_jobs: bool = True,
    read_log_window: float = READ_WINDOW_SECONDS,
    freeze_heap: bool = False,
) -> FastAPI:
    """The hub app; the defaults discover every extension point (tests pass their own). With `freeze_heap` (the
    served hub, `agent_hub.cli.build_server`) the start ends with `freeze_start_heap`."""
    key_resolvers = dict(merge_mappings(KEY_RESOLVERS) if resolvers is None else resolvers)
    check_resolvers(key_resolvers)
    job_list = check_jobs(concat_sequences(JOBS) if jobs is None else jobs)
    # every router is checked (declaration, duplicates); the routes of a feature that is off here are then left out
    routes = served_routes(collect_routes(discovered_routers() if routers is None else routers), config.features)
    signals.configure()
    configure_registries(config)
    signer = config.signer()

    @asynccontextmanager
    async def serving(app: FastAPI) -> AsyncIterator[None]:
        active, own_pool = await _pools(pool, config, clock)
        read_log = ReadLog(active, window=read_log_window, clock=clock)
        context = HubContext(
            config=config,
            pool=active,
            clock=clock,
            signer=signer,
            resolvers=key_resolvers,
            limiter=RateLimiter(clock),
            read_log=read_log,
            # the one App's tokens are in place before the merge assessment and before any job (ADR-1759 section 7)
            github_tokens=dfx_tokens.install(config, active),
        )
        _context_started(app, context)
        # the jobs a build of merge facts depends on have threads and connections of their own there (ADR-4716)
        runner = HubJobs(job_list, context, lanes=run_jobs)
        try:
            await _logs_verified(active, config)
            await runner.prepare()
            await _first_requests_prepared(own_pool, config, clock)
        except BaseException:  # also a cancelled start closes the own pool
            await _start_failed(own_pool, runner)
            raise
        stream = StreamService(context)
        app.state.stream = stream
        await read_log.start()
        await _live_started(stream, context, run_jobs=run_jobs)
        installed = _merging_started(context, config, run_jobs=run_jobs)
        if run_jobs:
            runner.start()
            # one build of the platform overview's answer, outside every request and not awaited here: the row holds
            # an answer before the first reader comes (`agent_hub.platform.fleet_store`, "Built at the start")
            fleet_builds(app.state, context).start()
        if freeze_heap:
            freeze_start_heap()
        try:
            yield
        finally:
            await _shutdown_begun(context, stream)
            dfx_socket_key.stop()  # a pending key delivery ends now, not at its deadline (ADR-1759 section 5)
            await _accepted_ended()
            await runner.stop()
            _merging_stopped(installed=installed)
            await read_log.stop()
            await _answers_stopped(app, context)
            await stream.end_bus()  # after the jobs: it sends the notifications of the events they stored last
            if own_pool is not None:
                await asyncio.to_thread(own_pool.close)

    app = FastAPI(
        title="agent-hub",
        version=__version__,
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
        lifespan=attributed_lifespan(serving),
    )
    install_routes(app.router, routes)
    handlers.install(app)
    app.add_middleware(HubPipeline, hub=app)
    app.add_middleware(SecurityHeaders)
    return app
