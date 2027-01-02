"""The app factory (ADR-027 section 4): discovered routers only, every route declared, lifespan, WebSocket gate."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import gc
import json
import threading
import time
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from fastapi import APIRouter, WebSocket
from psycopg_pool import ConnectionPool
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from agent_core.signing import b64url_encode, format_time, request_text, sha256_hex
from agent_hub.app import collect_routes, create_app
from agent_hub.config import HubConfig
from agent_hub.db.pool import GENERAL_POOL_MAX, HubPool
from agent_hub.device import decisions as device_decisions
from agent_hub.device import state as device_state
from agent_hub.events import hooks as event_hooks
from agent_hub.events import notify
from agent_hub.features import MERGE_EXECUTOR, Switches
from agent_hub.http.context import CurrentPrincipal
from agent_hub.http.routing import HubRouter
from agent_hub.jobs import Job
from agent_hub.mergepolicy import engine as merge_engine
from agent_hub.merging import policy as merging_policy
from agent_hub.notifications import signals as notification_signals
from agent_hub.operations import limits as operation_limits
from agent_hub.registry import (
    DECISION_FIELDS,
    DEVICE_STATE_SECTIONS,
    OPERATION_DECISION_FIELDS,
    SESSION_DECISION_FIELDS,
    RegistryError,
    concat_sequences,
    discover,
)
from agent_hub.stream.service import StreamService
from tests.platform.hub.conftest import FixedClock, HubHarness, SigningKey, start_hub

NO_ORG = "01a20000-0000-7000-8000-000000000001"
ws_router = HubRouter()


@ws_router.hub_websocket("/v1/test/ws", auth="device", right="device")
async def device_socket(websocket: WebSocket, principal: CurrentPrincipal) -> None:
    await websocket.accept()
    await websocket.send_json({"kind": principal.kind})
    await websocket.close()


@ws_router.hub_websocket("/v1/test/ws-anon", auth="anon", right="anon")
async def anon_socket(websocket: WebSocket, principal: CurrentPrincipal) -> None:
    await websocket.accept()
    await websocket.send_json({"kind": principal.kind})
    await websocket.close()


@pytest.fixture
def sockets(hub_config: HubConfig, hub_pool: ConnectionPool[Any], clock: FixedClock) -> Iterator[HubHarness]:
    yield from start_hub(hub_config, hub_pool, clock, routers=[("test", ws_router)])


def test_routers_must_be_hub_routers(hub_config: HubConfig) -> None:
    with pytest.raises(RegistryError, match="must be a HubRouter"):
        create_app(hub_config, routers=[("bad", APIRouter())])


def test_undeclared_routes_are_refused() -> None:
    router = HubRouter()

    @router.api_route("/v1/undeclared", methods=["GET"])
    async def undeclared() -> None: ...

    with pytest.raises(RegistryError, match="has no hub declaration"):
        collect_routes([("bad", router)])


def test_duplicate_routes_are_refused() -> None:
    first, second = HubRouter(), HubRouter()
    for router in (first, second):

        @router.get("/v1/same", auth="anon", right="anon")
        async def same() -> None: ...

    with pytest.raises(RegistryError, match="GET /v1/same is registered twice"):
        collect_routes([("a", first), ("b", second)])
    third, fourth = HubRouter(), HubRouter()

    @third.get("/v1/items/{a}", auth="anon", right="anon")
    async def by_a(a: str) -> None: ...

    @fourth.get("/v1/items/{b}", auth="anon", right="anon")
    async def by_b(b: str) -> None: ...

    with pytest.raises(RegistryError, match="registered twice"):
        collect_routes([("c", third), ("d", fourth)])


def test_static_routes_come_last(hub_config: HubConfig) -> None:
    app = create_app(hub_config, run_jobs=False)
    paths = [getattr(route, "path", "") for route in app.router.routes]
    assert paths[-1] == "/{rest:path}"
    assert paths.index("/v1/health") < paths.index("/assets/{name:path}")
    assert app.openapi_url is None


def test_the_registries_of_the_device_calls_are_discovered_at_the_build(
    hub_config: HubConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sections of the device state and the budget check are discovered by `create_app`, so the first device calls
    of a process discover (import) neither (V1, ADR-1191): after the build, a discovery fails."""
    for module, key in ((device_state, "sections"), (operation_limits, "check")):
        monkeypatch.delitem(module._state, key, raising=False)
    create_app(hub_config, run_jobs=False)

    def no_discovery(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("a device call discovered a registry")

    for module in (device_state, operation_limits):
        monkeypatch.setattr(module, "discover", no_discovery)
    assert device_state.sections()
    assert callable(operation_limits._state["check"])


def test_lifespan_opens_and_closes_its_own_pool(hub_config: HubConfig, clock: FixedClock) -> None:
    ran: list[str] = []
    job = Job("test.mark", 3600, lambda _context: ran.append("ran"))
    app = create_app(hub_config, clock=clock, jobs=[job])
    with TestClient(app, base_url=hub_config.public.origin) as client:
        assert client.get("/v1/health").status_code == 200
        pool = app.state.hub.pool
        # ADR-1191: the served hub lends every borrower but the device calls a pool of its own (`db.pool.HubPool`)
        general = pool.general
        assert isinstance(general, HubPool)
        assert general.max_size == GENERAL_POOL_MAX
        assert not general.closed
        deadline = time.monotonic() + 30
        while not ran and time.monotonic() < deadline:
            time.sleep(0.01)
    assert ran == ["ran"]
    assert pool.closed
    assert general.closed


def test_the_bus_sends_what_a_job_stores_while_the_hub_stops(
    hub_config: HubConfig, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The live streams end first, then the jobs, and the bus last (HUB-07, decision 5): the notification of an event a
    job commits in between still leaves."""
    ids = {"org_id": NO_ORG, "scope": "org", "scope_id": NO_ORG}
    text = json.dumps({**ids, "scope_seq": 1, "kind": "org.profile", "session": None})
    running, closed = threading.Event(), threading.Event()
    end_channels = StreamService.end_channels

    async def ending(service: StreamService) -> None:
        await end_channels(service)
        closed.set()

    def last(context: Any) -> None:
        running.set()
        assert closed.wait(30)
        with context.pool.connection() as connection:
            assert notify.carried(connection)
            connection.hold([text])

    monkeypatch.setattr(StreamService, "end_channels", ending)
    app = create_app(hub_config, clock=clock, jobs=[Job("test.last", 3600, last)])
    with psycopg.connect(**hub_config.database.connect_kwargs(), autocommit=True) as listener:
        listener.execute(f"LISTEN {notify.CHANNEL}")
        with TestClient(app, base_url=hub_config.public.origin):
            assert running.wait(30)
        assert [found.payload for found in listener.notifies(timeout=5, stop_after=1)] == [text]


@pytest.mark.parametrize("on", [True, False])
def test_the_lifespan_installs_the_merge_assessment_while_the_executor_runs(
    hub_config: HubConfig, clock: FixedClock, hub_pool: ConnectionPool[psycopg.Connection[Any]], on: bool
) -> None:
    """ADR-1688: a hub that runs its jobs with the switch `merge_executor` on puts the merge assessment in place as the
    executor's assessor and restores the fail-closed one at its stop; off, or without jobs, it stays fail-closed."""
    switches = hub_config.features if on else Switches(hub_config.features.environment)
    config = dataclasses.replace(hub_config, features=switches)
    assert on is switches.enabled(MERGE_EXECUTOR)
    merging_policy.configure()
    try:
        for run_jobs in (True, False):
            app = create_app(config, pool=hub_pool, clock=clock, jobs=[], run_jobs=run_jobs)
            with TestClient(app, base_url=config.public.origin):
                installed = isinstance(merging_policy.current(), merge_engine.HubAssessor)
                assert installed is (on and run_jobs)
                assert isinstance(merging_policy.writer(), merging_policy.Unconfigured)
            assert isinstance(merging_policy.current(), merging_policy.Unassessed)
    finally:
        merging_policy.configure()


@pytest.mark.parametrize("configured", [True, False])
def test_the_one_apps_tokens_are_in_place_before_merging_starts(
    hub_config: HubConfig,
    clock: FixedClock,
    hub_pool: ConnectionPool[psycopg.Connection[Any]],
    monkeypatch: pytest.MonkeyPatch,
    configured: bool,
) -> None:
    """ADR-1759 section 7: the hub's start puts `context.github_tokens` (the merge writer's tokens of the one App of
    DFX Agent, `agent_hub.dfx_app.tokens.HubTokens`) on the context before the merge assessment is installed and before
    any job runs, so the merge job's first pass finds it; the start reads no socket and calls no GitHub for it, and
    without the App's settings the context holds None and the writer stays fail-closed."""
    from agent_hub.dfx_app.tokens import HubTokens  # noqa: PLC0415

    config = dataclasses.replace(hub_config, features=hub_config.features)
    if configured:
        delivery = dataclasses.make_dataclass("Delivery", ["installation_id", "socket"])(4242, "/nonexistent/s.sock")
        config = dataclasses.replace(config, dfx_app=delivery, core_repos_org="01a20964-2442-7c23-b94c-000000000001")
    seen: list[tuple[str, object]] = []
    original = merge_engine.install

    def install(context: Any) -> bool:
        seen.append(("merge_assessment", context.github_tokens))
        return original(context)

    def first_job(context: Any) -> None:
        seen.append(("job", context.github_tokens))

    monkeypatch.setattr(merge_engine, "install", install)
    merging_policy.configure()
    try:
        job = Job("test.first", 3600, first_job)
        app = create_app(config, pool=hub_pool, clock=clock, jobs=[job], run_jobs=True)
        with TestClient(app, base_url=config.public.origin):
            deadline = time.monotonic() + 5
            while len(seen) < 2 and time.monotonic() < deadline:
                time.sleep(0.01)
            tokens = app.state.hub.github_tokens
    finally:
        merging_policy.configure()
    assert [name for name, _ in seen] == ["merge_assessment", "job"]
    assert all(found is tokens for _, found in seen)
    assert isinstance(tokens, HubTokens) if configured else tokens is None


def test_the_notification_worker_is_bound_before_the_live_service_takes_a_device(
    hub_config: HubConfig, hub_pool: HubPool, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A device signal right after the start finds its subscribers at work (ADR-4581): the context of the notification
    worker is bound before the live service starts, not by the first run of the job `notifications.bind_context`."""
    bound_at_start: list[object] = []
    original = StreamService.start

    async def start(self: StreamService) -> None:
        # work queued now runs only with a bound context; an unbound worker drops it
        notification_signals.queue(bound_at_start.append)
        await original(self)

    monkeypatch.setattr(StreamService, "start", start)
    notification_signals.bind(None)
    try:
        app = create_app(hub_config, pool=hub_pool, clock=clock, jobs=[], run_jobs=True)
        with TestClient(app, base_url=hub_config.public.origin):
            notification_signals.wait()
            assert bound_at_start == [app.state.hub]
    finally:
        notification_signals.wait()
        notification_signals.bind(None)


def test_the_build_discovers_the_registries_of_the_device_state(
    hub_config: HubConfig,
    clock: FixedClock,
    hub_pool: ConnectionPool[psycopg.Connection[Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """V1 (ADR-1191): the sections of `GET /v1/device/state` and the fields of its `decisions` and of its sessions are
    discovered when the app is built, not by the first device state of the process."""
    monkeypatch.setattr(device_state, "_state", {})
    monkeypatch.setattr(device_decisions, "_registered", {})
    create_app(hub_config, pool=hub_pool, clock=clock, jobs=[], run_jobs=False)
    assert device_state._state["sections"] == device_state.collect(discover(DEVICE_STATE_SECTIONS))
    # those of a registration's answer as well: it reads them under the audit lock (ADR-5802)
    for point in (DECISION_FIELDS, SESSION_DECISION_FIELDS, OPERATION_DECISION_FIELDS):
        assert device_decisions._registered[point.module] == device_decisions.collect(discover(point), point)


def test_the_build_discovers_the_hooks_of_new_events(
    hub_config: HubConfig, hub_pool: HubPool, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-5802: a push runs the hooks under the audit lock, so the build discovers them, not the first push."""
    monkeypatch.setattr(event_hooks, "_state", {})
    create_app(hub_config, pool=hub_pool, clock=clock, jobs=[], run_jobs=False)
    assert event_hooks._state["hooks"] == tuple(concat_sequences(event_hooks.EVENT_HOOKS))
    assert event_hooks.current() is event_hooks._state["hooks"]


def test_a_failing_at_start_job_stops_the_start_and_closes_the_own_pool(
    hub_config: HubConfig, clock: FixedClock, hub_pool: ConnectionPool[psycopg.Connection[Any]]
) -> None:
    def broken(context: Any) -> None:
        opened.append(context.pool)
        raise RuntimeError("broken")

    opened: list[Any] = []
    job = Job("test.broken", 3600, broken, at_start=True)
    app = create_app(hub_config, clock=clock, jobs=[job], run_jobs=False)
    with pytest.raises(RuntimeError, match="failed at start"), TestClient(app, base_url=hub_config.public.origin):
        pass
    assert opened[0].closed
    app = create_app(hub_config, pool=hub_pool, clock=clock, jobs=[job], run_jobs=False)
    with pytest.raises(RuntimeError, match="failed at start"), TestClient(app, base_url=hub_config.public.origin):
        pass
    assert opened[1] is hub_pool
    assert not hub_pool.closed


class Later:
    """An object made while the hub serves (the collector tracks instances of a class with a `__dict__`)."""


def test_the_served_hub_freezes_what_its_start_built(
    hub_config: HubConfig, hub_pool: ConnectionPool[psycopg.Connection[Any]], clock: FixedClock
) -> None:
    """ADR-1300: with `freeze_heap` (the served hub) the objects of the start are in the permanent generation once the
    hub serves, so a full collection no longer walks them; without it (every other app of this suite) nothing is
    frozen. The hub serves the same either way."""
    gc.unfreeze()
    try:
        with contextlib.contextmanager(start_hub)(hub_config, hub_pool, clock) as plain:
            route = plain.app.router.routes[0]
            before = gc.get_freeze_count()  # a library may freeze a few objects of its own
            assert any(item is route for item in gc.get_objects())
            assert plain.anon.get("/v1/health").status_code == 200
        with contextlib.contextmanager(start_hub)(hub_config, hub_pool, clock, freeze_heap=True) as frozen:
            route = frozen.app.router.routes[0]
            assert gc.get_freeze_count() > before + 10_000
            assert not any(item is route for item in gc.get_objects())  # no generation a collection walks holds it
            assert frozen.anon.get("/v1/health").status_code == 200
            created = Later()  # what the hub allocates while it serves is walked and collected as before
            assert any(item is created for item in gc.get_objects())
    finally:
        gc.unfreeze()


def test_websocket_gate(sockets: HubHarness) -> None:
    key = sockets.keys.device()
    with sockets.base.websocket_connect("/v1/test/ws", headers=signed_upgrade(sockets, key, "/v1/test/ws")) as socket:
        assert socket.receive_json() == {"kind": "device"}


def signed_upgrade(harness: HubHarness, key: SigningKey, target: str) -> dict[str, str]:
    agent_time = format_time(int(harness.clock().timestamp()))
    nonce = b64url_encode(b"\x07" * 16)
    text = request_text(key.key_id, "GET", "localhost:8788", target, agent_time, nonce, sha256_hex(b""))
    return {
        "Agent-Key": key.key_id,
        "Agent-Time": agent_time,
        "Agent-Nonce": nonce,
        "Agent-Signature": b64url_encode(key.sign(text)),
    }


def test_websocket_nonce_replay(sockets: HubHarness) -> None:
    key = sockets.keys.device()
    headers = signed_upgrade(sockets, key, "/v1/test/ws")
    with sockets.base.websocket_connect("/v1/test/ws", headers=headers) as socket:
        socket.receive_json()
    with pytest.raises(WebSocketDisconnect) as closed, sockets.base.websocket_connect("/v1/test/ws", headers=headers):
        pass
    assert closed.value.code == 1008


@pytest.mark.parametrize("case", ["unsigned", "browser", "unknown_route"])
def test_websocket_refusals(sockets: HubHarness, case: str) -> None:
    path = "/v1/test/none" if case == "unknown_route" else "/v1/test/ws"
    headers = {} if case == "unsigned" else signed_upgrade(sockets, sockets.keys.session(), path)
    with pytest.raises(WebSocketDisconnect) as closed, sockets.base.websocket_connect(path, headers=headers):
        pass
    assert closed.value.code == 1008


def test_anonymous_websocket(sockets: HubHarness) -> None:
    with sockets.base.websocket_connect("/v1/test/ws-anon") as socket:
        assert socket.receive_json() == {"kind": "anonymous"}


def test_lifespan_scope_passes_through(hub_config: HubConfig) -> None:
    app = create_app(hub_config, run_jobs=False)

    async def lifespan() -> list[str]:
        messages = [{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}]
        sent: list[str] = []

        async def receive() -> dict[str, str]:
            return messages.pop(0)

        async def send(message: Any) -> None:
            sent.append(message["type"])

        await app({"type": "lifespan", "state": {}}, receive, send)
        return sent

    assert asyncio.run(lifespan()) == ["lifespan.startup.complete", "lifespan.shutdown.complete"]


def test_the_start_with_the_secrets_socket_then_the_background_job_makes_the_writer_ready_without_a_restart(
    hub_config: HubConfig,
    clock: FixedClock,
    hub_pool: ConnectionPool[psycopg.Connection[Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADR-1759 sections 5 and 7 with the real start (`create_app`, `dfx_tokens.install(config, pool)`) and a bound
    secrets socket that hands over a key: the start reads no socket and calls no GitHub, the merge writer is not
    available and names no organization; the background job `dfx_app.verify` then takes the key from the socket,
    binds the organization's choice and verifies, and the very same `context.github_tokens` is ready for exactly that
    organization - no restart. The test hub's URL stands in for the production hub here (`boundary.production`), the
    organization's binding and GitHub are the inert doubles of `tests/platform/hub/dfx_app/support.py`."""
    import httpx  # noqa: PLC0415
    from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: PLC0415

    from agent_hub.dfx_app import boundary, jobs, shared  # noqa: PLC0415
    from agent_hub.dfx_app.tokens import HubTokens  # noqa: PLC0415
    from agent_hub.merging.github_writer import AppWriter  # noqa: PLC0415
    from tests.platform.hub.dfx_app.socket_fixture import b64, serve  # noqa: PLC0415
    from tests.platform.hub.dfx_app.support import INSTALLATION, TENANT, Bindings, GitHub  # noqa: PLC0415

    monkeypatch.setattr(boundary, "production", lambda origin: True)
    key, github = rsa.generate_private_key(public_exponent=65537, key_size=2048), GitHub()
    original = shared.build

    def build(config: Any, pool: Any, **options: Any) -> Any:
        return original(
            config,
            pool,
            binding=Bindings(),
            transport=httpx.MockTransport(github.handler),
            clock=lambda: github.clock[0],
        )

    monkeypatch.setattr(shared, "build", build)
    shared.configure(None)
    with serve(f"AGENT_HUB_DFX_APP_KEY={b64(key)}\n".encode()) as path:
        delivery = dataclasses.make_dataclass("Delivery", ["installation_id", "socket"])(INSTALLATION, path)
        config = dataclasses.replace(hub_config, dfx_app=delivery, core_repos_org=TENANT)
        merging_policy.configure()
        try:
            app = create_app(config, pool=hub_pool, clock=clock, jobs=[], run_jobs=True)
            with TestClient(app, base_url=config.public.origin):
                context = app.state.hub
                tokens = context.github_tokens
                assert isinstance(tokens, HubTokens)
                writer = AppWriter(tokens, access=lambda _org, _repo: True)  # the scope of ADR-1778 is not asked here
                assert (writer.available(), writer.organizations()) == (False, frozenset())
                assert not github.calls  # the start read no socket and called no GitHub
                assert jobs.verify(context) == 1  # the background job: key from the socket, binding, verification
                assert (writer.available(), writer.organizations()) == (True, frozenset({TENANT}))
                assert context.github_tokens is tokens
        finally:
            merging_policy.configure()
            shared.configure(None)
