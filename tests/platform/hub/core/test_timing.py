"""The duration of every hub request and statement (`agent_hub.http.timing`, owner rule of 2026-12-14: every API
call answers within the maximum of its endpoint; 08-monitoring.md section 3.1): the clock of a plain route, an error
answer, an unmatched path, a stream, a long poll and a WebSocket; statements attributed to their route, job, signal
worker, thread or task, and named apart after the answer; what remains unattributed; the slow-statement line; the
histogram, the textfile and its interval maximum; that no value, path ID or secret reaches a line or a figure; and that
a failure of the measurement never breaks a request or a statement. An assertion that a duration is over the budget
rests on a server-side sleep longer than it or on a duration the test gives, and one that a duration is at or under it
on a duration the test gives; no assertion requires another statement to be faster than the budget."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import threading
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import psycopg
import pytest
from fastapi import WebSocket
from fastapi.responses import JSONResponse, StreamingResponse
from psycopg import sql
from psycopg.adapt import PyFormat
from psycopg_pool import ConnectionPool, PoolTimeout
from starlette.types import Message, Receive, Scope, Send
from starlette.websockets import WebSocketDisconnect

from agent_core.record.connection import parse_connection_string
from agent_hub import cli
from agent_hub.audit import recorder
from agent_hub.capacity import later as work_starts
from agent_hub.capacity import starts
from agent_hub.config import HubConfig, LokiLogin
from agent_hub.db import pool as pool_module
from agent_hub.db.pool import POOL_OWNER, SESSION, configure, open_pool
from agent_hub.device import signals as device_signals
from agent_hub.errors import HubError
from agent_hub.hostbridge import routes as hostbridge_routes
from agent_hub.http import headers, maximum, timing
from agent_hub.http.context import Context
from agent_hub.http.pipeline import route_kind
from agent_hub.http.readlog import ReadLog
from agent_hub.http.routing import HubRouter, make_spec, route_spec
from agent_hub.invites import signals as invite_signals
from agent_hub.jobs import Job, JobRunner
from agent_hub.loki import client as loki_client
from agent_hub.modes import signals as modes_signals
from agent_hub.notifications import signals as notification_signals
from agent_hub.push import sender as push_sender
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.storage import textfile
from agent_hub.storage.sizes import Sizes
from agent_hub.stream import bus as bus_module
from agent_hub.stream.bus import Bus, encode
from agent_hub.stream.publish import Audience, Published
from agent_hub.stream.service import StreamService
from agent_hub.subscriptions import checks as subscription_checks
from tests.platform.hub import driver_waits, statement_budget
from tests.platform.hub.conftest import FixedClock, HubDatabase, HubHarness, start_hub

SECRET = "sk-live-7f3a9c2e5b1d4a8f"
"""A value that looks like a secret: it must never reach a line or a figure."""
PATH_ID = "0192f3a0-0000-7000-8000-0000000000aa"
QUERY_NAME = "querynameofthistest"
"""The name of a query parameter; no table, column or route of the hub holds it, so a line that does took it from the
request."""
TEMPLATE = "/v1/test/timing/item/{item}"

router = HubRouter()


def _lookup(context: Any, item: str) -> str:
    with context.pool.connection() as connection:
        row = connection.execute("SELECT %s::text || %s::text", (item, SECRET)).fetchone()
        connection.execute(f"SELECT '{SECRET}' AS literal, 42 AS number")
    assert row is not None
    return str(row[0])


@router.get(TEMPLATE, auth="anon", right="anon")
async def item(item: str, context: Context) -> JSONResponse:
    value = await asyncio.to_thread(_lookup, context, item)
    return JSONResponse({"length": len(value)})


@router.get("/v1/test/timing/refused", auth="anon", right="anon")
async def refused() -> JSONResponse:
    raise HubError("not_found")


@router.get("/v1/test/timing/broken", auth="anon", right="anon")
async def broken() -> JSONResponse:
    raise RuntimeError("route bug")


STREAM_SEEN: list[bool] = []
"""Whether the stream's request was recorded when its body began (the clock stops at the response start)."""


@router.get("/v1/test/timing/stream", auth="anon", right="anon", streaming=True)
async def stream() -> StreamingResponse:
    async def parts() -> AsyncIterator[bytes]:
        STREAM_SEEN.append(any(item.route == "/v1/test/timing/stream" for item in timing.TIMINGS.snapshot().routes))
        yield b"first"
        yield b"last"

    return StreamingResponse(parts(), media_type="text/plain")


def _write(context: Any, label: str) -> None:
    with context.pool.connection() as connection:
        connection.execute("SELECT %s::text AS after", (label,))


LATE: list[asyncio.Task[None]] = []


@router.get("/v1/test/timing/late", auth="anon", right="anon")
async def late(context: Context) -> JSONResponse:
    """A route that starts a task which runs a statement once the request's line is written."""

    async def after() -> None:
        owner = timing.CURRENT.get()  # the request's owner: the task copied its context
        while owner is not None and not owner.answered:
            await asyncio.sleep(0.001)
        await asyncio.to_thread(_write, context, "late")

    LATE.append(asyncio.create_task(after()))
    return JSONResponse({"ok": True})


async def finished(tasks: list[asyncio.Task[None]]) -> None:
    await asyncio.gather(*tasks)


COMMIT_TABLE = "public.timing_commit"
"""A table whose deferred constraint trigger runs at `COMMIT` (`commits` fixture): it sleeps 0.52 s on the server, or
raises for a row marked `fail` - a slow or failing commit without a race against the clock."""


def _insert(context: Any, *, fail: bool = False) -> None:
    with context.pool.connection() as connection, connection.transaction():
        connection.execute(f"INSERT INTO {COMMIT_TABLE} (fail) VALUES (%s)", (fail,))


@router.get("/v1/test/timing/commit", auth="anon", right="anon")
async def slow_commit(context: Context) -> JSONResponse:
    await asyncio.to_thread(_insert, context)
    return JSONResponse({"ok": True})


def _rolled_back(context: Any) -> None:
    with context.pool.connection() as connection, connection.transaction():
        connection.execute("SELECT 1 AS before_the_error")
        raise RuntimeError("route bug inside a transaction")


@router.get("/v1/test/timing/rollback", auth="anon", right="anon")
async def rolled_back(context: Context) -> JSONResponse:
    await asyncio.to_thread(_rolled_back, context)
    return JSONResponse({"ok": True})


@router.hub_websocket("/v1/test/timing/ws-db", auth="anon", right="anon")
async def socket_with_statements(websocket: WebSocket, context: Context) -> None:
    """A WebSocket that runs statements while it is open, also in a task it starts."""
    await websocket.accept()
    await asyncio.to_thread(_write, context, "open")
    await asyncio.create_task(asyncio.to_thread(_write, context, "watcher"))
    await websocket.send_json({"ok": True})
    await websocket.close()


@router.post("/v1/test/timing/poll", auth="anon", right="anon", long_poll=True)
async def poll() -> JSONResponse:
    recorder.unchanged()
    await asyncio.sleep(0.05)
    return JSONResponse({"request": None})


@router.hub_websocket("/v1/test/timing/ws", auth="anon", right="anon")
async def socket(websocket: WebSocket) -> None:
    await websocket.accept()
    await websocket.send_json({"ok": True})
    await websocket.close()


@router.hub_websocket("/v1/test/timing/ws-broken", auth="anon", right="anon")
async def broken_socket(websocket: WebSocket) -> None:
    raise RuntimeError("socket bug")


@pytest.fixture
def figures(monkeypatch: pytest.MonkeyPatch) -> timing.Timings:
    """Fresh figures of the process for one test."""
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    return found


@pytest.fixture
def lines(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    return caplog


@pytest.fixture
def timed(
    hub_config: HubConfig, hub_pool: ConnectionPool[Any], clock: FixedClock, figures: timing.Timings
) -> Iterator[HubHarness]:
    yield from start_hub(hub_config, hub_pool, clock, routers=[("test", router)])


@pytest.fixture
def commits(migrated_db: HubDatabase) -> HubDatabase:
    """`COMMIT_TABLE` with its deferred constraint trigger, writable by the test's writer role."""
    with migrated_db.admin() as admin:
        admin.execute(
            f"CREATE TABLE {COMMIT_TABLE} (id bigint GENERATED ALWAYS AS IDENTITY, fail boolean NOT NULL)"
            ";\nCREATE FUNCTION public.timing_commit_check() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN"
            " IF NEW.fail THEN RAISE EXCEPTION 'deferred check failed'; END IF;"
            " PERFORM pg_sleep(0.52); RETURN NULL; END $$"
            f";\nCREATE CONSTRAINT TRIGGER timing_commit_check AFTER INSERT ON {COMMIT_TABLE}"
            " DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.timing_commit_check()"
            f";\nGRANT USAGE ON SCHEMA public TO {migrated_db.writer_role}"
            f";\nGRANT SELECT, INSERT ON {COMMIT_TABLE} TO {migrated_db.writer_role}"
        )
    return migrated_db


def counted(figures: timing.Timings, owner: str) -> dict[str, int]:
    """The statements of `owner` by the text of their shape."""
    return {item.shape.text: item.count for item in figures.snapshot().statements if item.owner == owner}


def pool_check_text() -> str:
    """The shape of the text psycopg_pool's full check (`check_connection`) sends, which the hub's check
    (`agent_hub.db.pool.check`) runs only for a connection that shows a sign of a break."""
    sent: list[str] = []
    probe = cast(psycopg.Connection[Any], SimpleNamespace(autocommit=True, execute=sent.append))
    ConnectionPool.check_connection(probe)
    [check] = sent
    return timing.shape_of(check).text


def request_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.getMessage().startswith("hub.request ")]


def wait_for(caplog: pytest.LogCaptureFixture, count: int) -> list[str]:
    """The request lines once `count` are there (a WebSocket's app task may end just after the client's)."""
    deadline = time.monotonic() + 5
    while len(request_lines(caplog)) < count and time.monotonic() < deadline:
        time.sleep(0.01)
    return request_lines(caplog)


def fields(line: str) -> dict[str, str]:
    return dict(part.split("=", 1) for part in line.split(" ")[1:])


def route_of(figures: timing.Timings, route: str) -> timing.RouteFigures:
    [found] = [item for item in figures.snapshot().routes if item.route == route]
    return found


# --- requests --------------------------------------------------------------------------------------------------------


def test_a_plain_route_is_timed_by_its_template_with_its_statements(
    timed: HubHarness, figures: timing.Timings, lines: pytest.LogCaptureFixture
) -> None:
    response = timed.anon.get(f"/v1/test/timing/item/{PATH_ID}?filter={SECRET}", extensions={"contract": False})
    assert response.status_code == 400  # an undeclared query parameter: refused before the route
    response = timed.anon.get(f"/v1/test/timing/item/{PATH_ID}")
    assert response.status_code == 200
    first, second = request_lines(lines)
    assert fields(first)["status"] == "400"
    line = fields(second)
    assert (line["method"], line["route"], line["kind"], line["status"]) == ("GET", TEMPLATE, "plain", "200")
    assert line["budget"] in ("ok", "over")
    assert float(line["ms"]) >= float(line["db_ms"])  # the statements' time lies inside the request's
    assert int(line["statements"]) >= 2
    found = route_of(figures, TEMPLATE)
    assert (found.method, found.kind, found.count, found.buckets[-1]) == ("GET", "plain", 2, 2)
    owners = {item.owner for item in figures.snapshot().statements}
    assert f"GET {TEMPLATE}" in owners
    shapes = {item.shape.text for item in figures.snapshot().statements if item.owner == f"GET {TEMPLATE}"}
    assert "SELECT %s::text || %s::text" in shapes
    assert "SELECT ? AS literal, ? AS number" in shapes


def test_error_answers_are_timed_with_their_status(timed: HubHarness, lines: pytest.LogCaptureFixture) -> None:
    assert timed.anon.get("/v1/test/timing/refused").status_code == 404
    assert timed.anon.get("/v1/test/timing/broken").status_code == 503
    refused, broken = (fields(line) for line in request_lines(lines))
    assert (refused["route"], refused["status"]) == ("/v1/test/timing/refused", "404")
    assert (broken["route"], broken["status"]) == ("/v1/test/timing/broken", "503")


def test_an_unmatched_path_and_an_unknown_method_have_one_fixed_name(
    timed: HubHarness, figures: timing.Timings, lines: pytest.LogCaptureFixture
) -> None:
    timed.anon.post(f"/v1/nothing/{PATH_ID}")
    timed.anon.request("BREW", f"/v1/nothing/{PATH_ID}")
    timed.anon.get(f"/no/such/page/{PATH_ID}")
    posted, brewed, page = (fields(line) for line in request_lines(lines))
    assert (posted["method"], posted["route"]) == ("POST", timing.UNMATCHED)
    assert (brewed["method"], brewed["route"]) == (timing.OTHER, timing.UNMATCHED)
    # every other GET is answered by the web build's catch-all, the route the router matched
    assert (page["method"], page["route"]) == ("GET", "/{rest:path}")
    assert {(item.method, item.route) for item in figures.snapshot().routes} == {
        ("POST", timing.UNMATCHED),
        (timing.OTHER, timing.UNMATCHED),
        ("GET", "/{rest:path}"),
    }


def test_a_stream_is_timed_to_its_start(timed: HubHarness, lines: pytest.LogCaptureFixture) -> None:
    """Independent of the clock: the request is recorded before its body is produced."""
    STREAM_SEEN.clear()
    response = timed.anon.get("/v1/test/timing/stream")
    assert response.content == b"firstlast"
    assert STREAM_SEEN == [True]
    [line] = request_lines(lines)
    found = fields(line)
    assert (found["kind"], found["status"]) == ("stream", "200")


def test_work_after_the_answer_is_named_apart(
    timed: HubHarness, figures: timing.Timings, lines: pytest.LogCaptureFixture
) -> None:
    """A task a plain route started counts as `(late)` once the request's line is written; the statements of an open
    WebSocket and of a task it started count as `(open)` once it was accepted - never under the answered request."""
    assert timed.anon.get("/v1/test/timing/late").json() == {"ok": True}
    portal = timed.base.portal
    assert portal is not None
    portal.call(finished, list(LATE))
    LATE.clear()
    with timed.base.websocket_connect("/v1/test/timing/ws-db") as connected:
        assert connected.receive_json() == {"ok": True}
    wait_for(lines, 2)
    owners = {item.owner: item.count for item in figures.snapshot().statements if item.shape.text.endswith("AS after")}
    assert owners == {"GET /v1/test/timing/late (late)": 1, "GET /v1/test/timing/ws-db (open)": 2}
    assert fields(request_lines(lines)[0])["statements"] == "0"


def test_a_long_poll_is_timed_with_its_kind(
    timed: HubHarness, figures: timing.Timings, lines: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A long poll is timed like a plain route, to the last body message of its answer: its line is written only
    after the body, with the kind `long_poll`."""
    assert timed.anon.post("/v1/test/timing/poll").json() == {"request": None}
    [line] = request_lines(lines)
    found = fields(line)
    assert (found["route"], found["kind"], found["status"]) == ("/v1/test/timing/poll", "long_poll", "200")
    assert float(found["ms"]) >= 50
    assert route_of(figures, "/v1/test/timing/poll").kind == "long_poll"
    # a deterministic clock: 50 ms to the response start, 500 ms more to the last body message
    lines.clear()
    now = [0.0]
    monkeypatch.setattr(timing, "time", SimpleNamespace(perf_counter=lambda: now[0]))
    clock = timing.begin({"type": "http", "method": "POST"}, 0.0)
    timing.route_found("/v1/test/timing/poll", "long_poll")
    now[0] = 0.05
    clock.started(200)
    assert (clock.recorded, request_lines(lines)) == (False, [])
    now[0] = 0.55
    clock.sent()
    clock.finish()
    [line] = request_lines(lines)
    found = fields(line)
    assert (found["kind"], found["status"], found["ms"], found["budget"]) == ("long_poll", "200", "550.0", "over")
    assert found["max_ms"] == "500"


def test_a_websocket_is_timed_until_it_is_accepted_or_closed(
    timed: HubHarness, figures: timing.Timings, lines: pytest.LogCaptureFixture
) -> None:
    with timed.base.websocket_connect("/v1/test/timing/ws") as connected:
        assert connected.receive_json() == {"ok": True}
    with pytest.raises(WebSocketDisconnect), timed.base.websocket_connect(f"/v1/test/none/{PATH_ID}"):
        pass
    with pytest.raises(RuntimeError, match="socket bug"), timed.base.websocket_connect("/v1/test/timing/ws-broken"):
        pass
    accepted, closed, failed = (fields(line) for line in wait_for(lines, 3))
    assert (accepted["route"], accepted["kind"], accepted["status"]) == ("/v1/test/timing/ws", "websocket", "101")
    assert (closed["route"], closed["kind"], closed["status"]) == (timing.UNMATCHED, "websocket", "403")
    assert (failed["route"], failed["status"]) == ("/v1/test/timing/ws-broken", "500")
    assert route_of(figures, "/v1/test/timing/ws").count == 1


async def _nothing_received() -> Message:
    return {"type": "websocket.disconnect"}


async def _dropped(message: Message) -> None:
    del message


def test_a_websocket_without_an_answer_and_a_cancelled_one_are_499(
    figures: timing.Timings, lines: pytest.LogCaptureFixture
) -> None:
    """A WebSocket whose app returns without accepting or closing it, and one cancelled before either, end without an
    accept, close or failure: `CLIENT_GONE`. A cancellation passes through unchanged."""

    async def silent(scope: Scope, receive: Receive, send: Send) -> None:
        del scope, receive, send

    async def cancelled(scope: Scope, receive: Receive, send: Send) -> None:
        raise asyncio.CancelledError

    async def run() -> None:
        scope: Scope = {"type": "websocket", "path": "/v1/x", "headers": []}
        await headers.SecurityHeaders(silent)(scope, _nothing_received, _dropped)
        with pytest.raises(asyncio.CancelledError):
            await headers.SecurityHeaders(cancelled)(dict(scope), _nothing_received, _dropped)

    asyncio.run(run())
    found = [fields(line) for line in request_lines(lines)]
    assert [(line["kind"], line["status"]) for line in found] == [("websocket", "499"), ("websocket", "499")]


def test_a_cancelled_request_keeps_the_status_sent_so_far(
    figures: timing.Timings, lines: pytest.LogCaptureFixture
) -> None:
    """An HTTP request cancelled before its response start is `CLIENT_GONE`; one cancelled after it keeps that status.
    A cancellation passes through unchanged."""

    async def before(scope: Scope, receive: Receive, send: Send) -> None:
        raise asyncio.CancelledError

    async def after(scope: Scope, receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        raise asyncio.CancelledError

    async def run() -> None:
        for app in (before, after):
            scope: Scope = {"type": "http", "method": "GET", "path": "/page", "headers": []}
            with pytest.raises(asyncio.CancelledError):
                await headers.SecurityHeaders(app)(scope, _nothing_received, _dropped)

    asyncio.run(run())
    assert [fields(line)["status"] for line in request_lines(lines)] == ["499", "200"]


def test_only_the_methods_of_hub_routes_are_named() -> None:
    """The hub's routes have GET, HEAD, POST, PUT and DELETE (`HubRouter`); every other method is `OTHER`."""
    for method in ("GET", "HEAD", "POST", "PUT", "DELETE"):
        assert timing.method_of({"method": method}) == method
    for method in ("PATCH", "OPTIONS", "BREW", "get"):
        assert timing.method_of({"method": method}) == timing.OTHER
    assert {"patch", "options"}.isdisjoint(vars(HubRouter))  # the hub router declares no such route


def test_the_long_polls_of_the_laptop_bridge_are_declared() -> None:
    held: dict[str, bool] = {}
    for route in hostbridge_routes.router.routes:
        spec = route_spec(route)
        assert spec is not None
        held[str(getattr(route, "path", ""))] = spec.long_poll
    assert held["/v1/me/host/poll"] is True
    assert held["/v1/device/host/request"] is True
    assert held["/v1/me/host/answer"] is False


def test_route_kind() -> None:
    def spec(**options: Any) -> Any:
        return make_spec("POST", "/v1/x", auth="anon", right="anon", read_resource=None, max_body=0, **options)

    assert route_kind(spec(streaming=False)) == "plain"
    assert route_kind(spec(streaming=True)) == "stream"
    assert route_kind(spec(streaming=False, long_poll=True)) == "long_poll"
    assert spec(streaming=False).long_poll is False


def test_a_request_without_an_answer_and_a_measurement_that_fails(
    figures: timing.Timings, lines: pytest.LogCaptureFixture
) -> None:
    clock = timing.begin({"type": "http", "method": "GET"}, time.perf_counter())
    assert timing.CURRENT.get() is clock.owner
    clock.finish()
    assert timing.CURRENT.get() is None
    assert fields(request_lines(lines)[0])["status"] == str(timing.CLIENT_GONE)
    clock.finish()  # recorded once, the context left once
    assert len(request_lines(lines)) == 1
    # outside a request nothing is named
    timing.route_found("/v1/x", "plain")
    with timing.attributed("some.job") as owner:
        timing.route_found("/v1/x", "plain")
        assert owner.route == "some.job"
    assert figures.snapshot().routes[0].route == timing.UNMATCHED


def test_a_client_that_leaves_after_its_body_is_recorded_with_the_answer(
    figures: timing.Timings, lines: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A client gone after its body was read, while `send` still returns: recorded once, with the status and the full
    duration of the answer the hub still produced (not 499)."""
    now = [10.0]
    clock = SimpleNamespace(perf_counter=lambda: now[0])
    monkeypatch.setattr(headers, "time", clock)
    monkeypatch.setattr(timing, "time", clock)
    incoming: list[Message] = [
        {"type": "http.request", "body": b"{}", "more_body": False},
        {"type": "http.disconnect"},
    ]
    sent: list[Message] = []

    async def receive() -> Message:
        return incoming.pop(0)

    async def send(message: Message) -> None:
        sent.append(message)  # the server drops it: the client is gone

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        assert (await receive())["type"] == "http.request"
        assert (await receive())["type"] == "http.disconnect"
        now[0] += 0.6  # the hub still works on the request to its end
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    scope = {"type": "http", "method": "POST", "path": "/v1/test/timing/gone", "headers": []}
    asyncio.run(headers.SecurityHeaders(app)(scope, receive, send))
    assert [message["type"] for message in sent] == ["http.response.start", "http.response.body"]
    [line] = request_lines(lines)
    assert (fields(line)["status"], fields(line)["ms"], fields(line)["budget"]) == ("200", "600.0", "over")
    [found] = figures.snapshot().routes
    assert (found.count, found.over) == (1, 1)
    assert found.seconds == pytest.approx(0.6)


# --- slow requests and where their time went -------------------------------------------------------------------------


def slow_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.getMessage().startswith("hub.slow ")]


@pytest.fixture
def slow_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    """The bound of a slow request as the process had it, restored after the test."""
    monkeypatch.setattr(timing, "SLOW_SECONDS", timing.SLOW_SECONDS)


def test_a_slow_request_writes_where_its_time_went(
    timed: HubHarness, lines: pytest.LogCaptureFixture, slow_bound: None
) -> None:
    """Below the bound no line `hub.slow`; above it one, with its statements and its wait for the pool (the pool's check
    of the lent connection is part of it; `test_the_waits_of_a_slow_request_add_up` holds a wait that shows), named by
    the route's template. A long poll holds on purpose: no such line."""
    timing.configure(slow_seconds=60.0)
    assert timed.anon.get(f"/v1/test/timing/item/{PATH_ID}").status_code == 200
    assert slow_lines(lines) == []
    timing.configure(slow_seconds=1e-9)
    assert timed.anon.get(f"/v1/test/timing/item/{PATH_ID}").status_code == 200
    assert timed.anon.post("/v1/test/timing/poll").status_code == 200
    [line] = slow_lines(lines)
    found = fields(line)
    assert (found["method"], found["route"], found["kind"], found["status"]) == ("GET", TEMPLATE, "plain", "200")
    assert int(found["statements"]) >= 2
    assert float(found["ms"]) >= float(found["db_ms"]) > 0
    assert float(found["pool_wait_ms"]) >= 0  # a quiet connection is lent without a round trip: often below 0.05 ms
    assert (found["outbound_ms"], found["outbound"]) == ("0.0", "0")
    assert float(found["thread_wait_ms"]) == 0.0  # the test client's loop has no timed executor
    assert int(found["in_flight"]) >= 1
    assert PATH_ID not in line
    assert SECRET not in line


def test_the_waits_of_a_slow_request_add_up(
    figures: timing.Timings, lines: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, slow_bound: None
) -> None:
    """A deterministic clock: each wait counts under the request whose context it runs in."""
    now = [0.0]
    monkeypatch.setattr(timing, "time", SimpleNamespace(perf_counter=lambda: now[0]))
    clock = timing.begin({"type": "http", "method": "POST"}, 0.0)
    timing.route_found("/v1/test/timing/{item}", "plain")
    timing.pool_waited(0.25)
    timing.waited(clock.owner, "thread", 0.125)
    turn = timing.turn_waiting()
    with timing.outbound_call():
        now[0] = 0.5
    now[0] = 0.75
    turn.ended()
    now[0] = 2.0
    clock.started(503)
    clock.sent()
    clock.finish()
    [line] = slow_lines(lines)
    assert line == (
        "hub.slow method=POST route=/v1/test/timing/{item} kind=plain status=503 ms=2000.0 db_ms=0.0 statements=0"
        " pool_wait_ms=250.0 thread_wait_ms=125.0 turn_wait_ms=750.0 outbound_ms=500.0 outbound=1 in_flight=1"
    )
    # a stream counts at its response start, so a slow start writes the line too
    lines.clear()
    stream = timing.begin({"type": "http", "method": "GET"}, 2.0)
    timing.route_found("/v1/test/timing/stream", "stream")
    now[0] = 3.5
    stream.started(200)
    stream.finish()
    assert fields(slow_lines(lines)[0])["kind"] == "stream"


def test_a_wait_for_a_turn_that_still_runs_is_in_the_line_and_counts_once(
    figures: timing.Timings, lines: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, slow_bound: None
) -> None:
    """A request that ends, also cancelled, while its kept work still waits for its turn names the wait it had so far;
    the turn it gets later adds only the rest, and a wait ends once."""
    now = [0.0]
    monkeypatch.setattr(timing, "time", SimpleNamespace(perf_counter=lambda: now[0]))
    clock = timing.begin({"type": "http", "method": "POST"}, 0.0)
    timing.route_found("/v1/test/timing/{item}", "plain")
    first, second = timing.turn_waiting(), timing.turn_waiting()  # a push may wait for a turn again
    now[0] = 0.5
    first.ended()
    now[0] = 2.0
    clock.finish()  # no response start: the client is gone
    [line] = slow_lines(lines)
    found = fields(line)
    assert (found["status"], found["ms"], found["turn_wait_ms"]) == ("499", "2000.0", "2500.0")
    clock.owner.turn_waits_so_far(2.0)  # counted up to there: nothing is added
    assert clock.owner.turn_wait_seconds == 2.5
    now[0] = 3.0
    second.ended()
    assert clock.owner.turn_wait_seconds == 3.5  # 0.5 of the first, 3.0 of the second
    first.ended()
    second.ended()
    clock.owner.turn_waits_so_far(9.0)
    assert clock.owner.turn_wait_seconds == 3.5
    assert figures.failures == 0


def test_a_wait_for_a_turn_whose_end_cannot_be_measured_is_dropped(
    figures: timing.Timings, lines: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, slow_bound: None
) -> None:
    """The clock fails once, at the end of the wait: the failure is counted and the wait runs no more, so the request's
    line does not count the work behind the turn as waiting. What the line counted before stays."""
    now = [0.0]
    broken: list[None] = []

    def read() -> float:
        if broken:
            broken.clear()
            raise RuntimeError("measurement bug")
        return now[0]

    monkeypatch.setattr(timing, "time", SimpleNamespace(perf_counter=read))
    clock = timing.begin({"type": "http", "method": "POST"}, 0.0)
    timing.route_found("/v1/test/timing/{item}", "plain")
    turn = timing.turn_waiting()
    now[0] = 0.25
    clock.owner.turn_waits_so_far(now[0])
    now[0] = 0.5
    broken.append(None)
    turn.ended()  # it has its turn, and the clock fails
    assert (figures.failures, clock.owner._turn_waits, clock.owner.turn_wait_seconds) == (1, [], 0.25)
    now[0] = 2.0  # the work behind the turn
    clock.started(200)
    clock.sent()
    clock.finish()
    [line] = slow_lines(lines)
    assert (fields(line)["ms"], fields(line)["turn_wait_ms"]) == ("2000.0", "250.0")
    turn.ended()  # the end of its task: nothing is left to count
    assert (figures.failures, clock.owner.turn_wait_seconds) == (1, 0.25)


def test_a_failing_end_and_a_failing_cleanup_of_a_wait_for_a_turn_stay_inside(
    figures: timing.Timings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The clock fails at the end of the wait and dropping the wait fails too: neither reaches the work that ended the
    wait, and each is counted as a failure of the measurement."""
    owner = timing.Owner("POST", "/v1/test/timing/{item}")
    turn = timing.TurnWait(owner, 0.0)
    owner.turn_wait_begun(turn)
    asked: list[str] = []

    def broken_clock() -> float:
        asked.append("clock")
        raise RuntimeError("measurement bug")

    def broken_drop(wait: timing.TurnWait) -> None:
        asked.append("drop")
        raise RuntimeError("cleanup bug")

    monkeypatch.setattr(timing, "time", SimpleNamespace(perf_counter=broken_clock))
    monkeypatch.setattr(owner, "turn_wait_dropped", broken_drop)
    turn.ended()  # raises nothing
    assert asked == ["clock", "drop"]
    assert figures.failures == 2
    assert owner.turn_wait_seconds == 0.0  # nothing was counted by a clock that failed


def test_an_owner_keeps_no_list_of_waits_until_it_waits_for_a_turn(figures: timing.Timings) -> None:
    """Nearly no owner waits for a turn: the list is made with the first wait, and every reader does without it."""
    owner = timing.Owner("POST", "/v1/test/timing/{item}")

    def waits() -> list[timing.TurnWait] | None:
        return owner._turn_waits

    assert waits() is None
    stray = timing.TurnWait(owner, 0.0)
    owner.turn_waits_so_far(1.0)
    owner.turn_wait_ended(stray, 1.0)
    owner.turn_wait_dropped(stray)
    stray.ended()
    assert (waits(), owner.turn_wait_seconds, figures.failures) == (None, 0.0, 0)
    owner.turn_wait_begun(stray)
    assert waits() == [stray]
    owner.turn_wait_dropped(stray)
    assert (waits(), owner.turn_wait_seconds) == ([], 0.0)


def test_the_bound_of_a_slow_request_is_above_zero(slow_bound: None) -> None:
    timing.configure(slow_seconds=0.25)
    assert timing.SLOW_SECONDS == 0.25
    for wrong in (0.0, -1.0, float("nan")):
        with pytest.raises(ValueError, match="above 0"):
            timing.configure(slow_seconds=wrong)
    assert timing.SLOW_SECONDS == 0.25


def test_a_wait_outside_a_request_and_a_failing_wait(figures: timing.Timings, monkeypatch: pytest.MonkeyPatch) -> None:
    """A wait without an owner counts nowhere; an unknown wait and a failing context are counted as failures of the
    measurement and never stop the work."""
    timing.pool_waited(1.0)
    timing.turn_waiting().ended()
    timing.waited(None, "pool", 1.0)
    with timing.outbound_call():
        pass
    assert figures.failures == 0
    owner = timing.Owner("GET", "/v1/x")
    with pytest.raises(ValueError, match="a wait is one of"):
        owner.waited("lunch", 1.0)
    timing.waited(owner, "lunch", 1.0)
    assert figures.failures == 1
    monkeypatch.setattr(timing, "CURRENT", Broken())
    timing.pool_waited(1.0)
    timing.turn_waiting().ended()
    ran = []
    with timing.outbound_call():
        ran.append(True)
    assert (ran, figures.failures) == ([True], 4)
    assert (owner.pool_wait_seconds, owner.thread_wait_seconds, owner.outbound_seconds) == (0.0, 0.0, 0.0)
    assert owner.turn_wait_seconds == 0.0


def test_the_requests_in_flight(figures: timing.Timings) -> None:
    """The oldest request that is no long poll; a request leaves at its line, or at its end without one."""
    assert timing.in_flight(10.0) == timing.InFlight(0, 0.0, "")
    poll = timing.begin({"type": "http", "method": "POST"}, 1.0)
    timing.route_found("/v1/test/poll", "long_poll")
    assert timing.in_flight(10.0) == timing.InFlight(1, 0.0, "")
    first = timing.begin({"type": "http", "method": "GET"}, 2.0)
    timing.route_found("/v1/test/{item}", "plain")
    second = timing.begin({"type": "websocket"}, 3.0)
    assert timing.in_flight(10.0) == timing.InFlight(3, 8.0, "GET /v1/test/{item}")
    assert timing.in_flight(1.0) == timing.InFlight(3, 0.0, "GET /v1/test/{item}")  # never negative
    second.started(101)  # recorded at its accept: an open WebSocket is no longer waiting
    assert timing.in_flight(10.0).count == 2
    second.finish()
    first.finish()
    poll.finish()
    assert timing.in_flight(10.0) == timing.InFlight(0, 0.0, "")


def test_a_failing_record_of_the_requests_in_flight_never_breaks_a_request(
    figures: timing.Timings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(timing, "_IN_FLIGHT_LOCK", Broken())
    clock = timing.begin({"type": "http", "method": "GET"}, 0.0)
    assert not clock.recorded
    # its lines are written; entering, counting for the slow line and leaving (at its line and at its end) fail, counted
    clock.finish()
    assert figures.failures == 4
    assert clock.owner.answered  # what still runs in its context is named apart all the same
    assert timing.CURRENT.get() is None


def test_the_executor_counts_the_wait_for_a_thread(figures: timing.Timings) -> None:
    """Work handed over in a request's context counts its wait for a thread under that request; the executor tells
    how many threads work and how much waits."""
    executor = timing.TimedExecutor(1)
    assert executor.max_workers == 1
    release = threading.Event()
    owner = timing.Owner("GET", "/v1/test/{item}")
    token = timing.CURRENT.set(owner)
    try:
        blocking = executor.submit(release.wait, 10)
        queued = executor.submit(lambda value: value * 2, 21)
    finally:
        timing.CURRENT.reset(token)
    deadline = time.monotonic() + 5
    while executor.busy != 1 and time.monotonic() < deadline:
        time.sleep(0.001)
    assert (executor.busy, executor.queued) == (1, 1)
    time.sleep(0.05)
    release.set()
    assert blocking.result(5) is True
    assert queued.result(5) == 42
    executor.shutdown(wait=True)
    assert (executor.busy, executor.queued) == (0, 0)
    assert owner.thread_wait_seconds >= 0.05
    with pytest.raises(RuntimeError):
        executor.submit(int)
    assert executor.queued == 0


def _named(names: list[str]) -> int:
    """Note the name of the thread that runs this; 1."""
    names.append(threading.current_thread().name)
    return 1


def test_device_calls_cannot_take_the_threads_of_other_work(figures: timing.Timings) -> None:
    """ADR-1191: every call answers within its maximum, also while device calls are busy, so the work of the device
    calls runs on a lane of its own. While it holds every device thread and more device work waits, the work of a
    browser read and of a job starts at once on the general lane; the device lane keeps as many threads as the one lane
    had."""
    executor = timing.TimedExecutor(1)
    assert (executor.max_workers, executor.device_workers, executor.report_workers) == (1, 1, 1)
    assert executor.start_workers == 1
    assert executor.threads == 4
    release = threading.Event()
    device = timing.Owner("GET", "/v1/device/state")
    browser = timing.Owner("GET", "/v1/orgs/{org}/pulls/open-counts")
    names: list[str] = []
    token = timing.CURRENT.set(device)
    try:
        holding = executor.submit(release.wait, 10)
        waiting = executor.submit(lambda: threading.current_thread().name)
    finally:
        timing.CURRENT.reset(token)
    deadline = time.monotonic() + 5
    while executor.device_busy != 1 and time.monotonic() < deadline:
        time.sleep(0.001)
    assert (executor.busy, executor.queued, executor.device_busy, executor.device_queued) == (1, 1, 1, 1)
    token = timing.CURRENT.set(browser)
    try:
        read = executor.submit(_named, names)
    finally:
        timing.CURRENT.reset(token)
    assert read.result(5) == 1  # not behind the device work: the device lane is still full
    with timing.attributed("test.job"):
        assert executor.submit(lambda: threading.current_thread().name).result(5).startswith("agent-hub-worker")
    assert names[0].startswith("agent-hub-worker")
    assert browser.thread_wait_seconds < 1
    release.set()
    assert holding.result(5) is True
    assert waiting.result(5).startswith("agent-hub-device")
    executor.shutdown(wait=True)
    assert (executor.busy, executor.queued, executor.device_busy, executor.device_queued) == (0, 0, 0, 0)
    assert device.thread_wait_seconds > 0
    with pytest.raises(RuntimeError):  # every lane is shut down
        executor.submit(int)
    token = timing.CURRENT.set(device)
    try:
        with pytest.raises(RuntimeError):
            executor.submit(int)
    finally:
        timing.CURRENT.reset(token)
    assert (executor.queued, executor.device_queued) == (0, 0)


def test_which_work_is_device_work() -> None:
    assert timing.device_work(timing.Owner("GET", "/v1/device/pull"))
    assert timing.device_work(timing.Owner("POST", "/v1/device/outbox", answered=True))
    assert not timing.device_work(timing.Owner("GET", "/v1/orgs/{org}/pulls/open-counts"))
    assert not timing.device_work(timing.Owner("", "/v1/device/pull", "job"))  # never a job of that name
    assert not timing.device_work(None)


def test_which_work_is_report_work() -> None:
    assert timing.report_work(timing.Owner("POST", "/v1/device/outbox"))
    assert timing.report_work(timing.Owner("POST", "/v1/device/outbox", answered=True))  # its work after the answer
    assert timing.report_work(timing.Owner("POST", "/v1/device/operations"))
    for route in timing.WRITER_ROUTES:  # the other writers behind the audit lock; the reads of these routes are none
        assert timing.report_work(timing.Owner("POST", route))
        assert not timing.report_work(timing.Owner("GET", route))
    assert not timing.report_work(timing.Owner("POST", "/v1/device/work-start"))
    assert not timing.report_work(timing.Owner("GET", "/v1/device/workgroups/{wg}/operations"))
    assert not timing.report_work(timing.Owner("GET", "/v1/device/outbox-state"))  # the route itself, no prefix
    assert not timing.report_work(timing.Owner("", "/v1/device/outbox", "job"))  # never a job of that name
    assert not timing.report_work(None)


def test_which_work_is_start_work() -> None:
    assert timing.start_work(timing.Owner("POST", "/v1/device/work-start"))
    assert timing.start_work(timing.Owner("POST", "/v1/device/work-start", answered=True))  # its work after the answer
    assert timing.device_work(timing.Owner("POST", "/v1/device/work-start"))  # its connections are the device calls'
    assert not timing.start_work(timing.Owner("POST", "/v1/device/work-placements/report"))
    assert not timing.start_work(timing.Owner("POST", "/v1/device/work-starts"))  # the route itself, no prefix
    assert not timing.start_work(timing.Owner("", "/v1/device/work-start", "job"))  # never a job of that name
    assert not timing.start_work(None)


@pytest.mark.parametrize(
    "owner",
    [
        timing.Owner("GET", "/v1/device/state"),
        timing.Owner("POST", "/v1/device/work-placements/report"),
        timing.Owner("POST", "/v1/device/outbox"),
    ],
    ids=["orders", "confirmation", "push"],
)
def test_a_device_call_waits_for_no_thread_behind_the_work_starts(figures: timing.Timings, owner: timing.Owner) -> None:
    """Every start that waits asks again every few seconds. While work starts hold every thread of their lane and more
    of them wait, a device still reads the VMs placed on it, confirms them and pushes its reports at once."""
    executor = timing.TimedExecutor(1)
    release = threading.Event()
    token = timing.CURRENT.set(timing.Owner("POST", "/v1/device/work-start"))
    try:
        holding = executor.submit(release.wait, 10)
        waiting = executor.submit(lambda: threading.current_thread().name)
    finally:
        timing.CURRENT.reset(token)
    try:
        deadline = time.monotonic() + 5
        while executor.start_busy != 1 and time.monotonic() < deadline:
            time.sleep(0.001)
        assert (executor.start_busy, executor.start_queued) == (1, 1)
        assert (executor.device_busy, executor.device_queued) == (0, 0)
        assert (executor.busy, executor.queued) == (1, 1)
        token = timing.CURRENT.set(owner)
        try:
            name = executor.submit(lambda: threading.current_thread().name).result(5)  # the start lane is still full
        finally:
            timing.CURRENT.reset(token)
        assert name.startswith(("agent-hub-device", "agent-hub-report"))
    finally:
        release.set()
    assert holding.result(5) is True
    assert waiting.result(5).startswith("agent-hub-start")
    executor.shutdown(wait=True)
    assert (executor.busy, executor.queued, executor.start_busy, executor.start_queued) == (0, 0, 0, 0)


def test_the_start_lane_is_half_as_wide() -> None:
    executor = timing.TimedExecutor(12)
    assert (executor.start_workers, executor.threads) == (6, 42)
    executor.shutdown()
    named = timing.TimedExecutor(4, start_workers=3)
    assert (named.start_workers, named.threads) == (3, 15)
    named.shutdown()


def test_a_work_start_cancelled_while_it_waits_waits_no_more(figures: timing.Timings) -> None:
    executor = timing.TimedExecutor(1)
    release = threading.Event()
    ran: list[bool] = []
    token = timing.CURRENT.set(timing.Owner("POST", "/v1/device/work-start"))
    try:
        executor.submit(release.wait, 10)
        executor.submit(ran.append, True)
        executor.shutdown(wait=False, cancel_futures=True)
        release.set()
        executor.shutdown(wait=True)
        assert (executor.queued, executor.start_queued, executor.start_busy, ran) == (0, 0, 0, [])
        with pytest.raises(RuntimeError):  # the start lane is shut down too
            executor.submit(int)
    finally:
        timing.CURRENT.reset(token)
    assert (executor.queued, executor.start_queued) == (0, 0)


def test_an_outbox_push_waits_for_no_thread_of_the_other_device_calls(figures: timing.Timings) -> None:
    """The reports of the devices carry the states of their sessions: while the other device calls (pulls, the
    device state) hold every device thread and more of them wait, the work of an outbox push starts at once on the
    report lane, also the work it hands over after its answer; and pushes that hold the report lane keep no other
    device call and no other work waiting."""
    executor = timing.TimedExecutor(1)
    release = threading.Event()
    polls = timing.Owner("GET", "/v1/device/state")
    push = timing.Owner("POST", "/v1/device/outbox")
    token = timing.CURRENT.set(polls)
    try:
        holding = executor.submit(release.wait, 10)
        waiting = executor.submit(lambda: threading.current_thread().name)
    finally:
        timing.CURRENT.reset(token)
    deadline = time.monotonic() + 5
    while executor.device_busy != 1 and time.monotonic() < deadline:
        time.sleep(0.001)
    assert (executor.device_busy, executor.device_queued) == (1, 1)
    names: list[str] = []
    token = timing.CURRENT.set(push)
    try:
        assert executor.submit(_named, names).result(5) == 1  # not behind the polls: the device lane is still full
        push.answered = True
        assert executor.submit(_named, names).result(5) == 1
        assert (executor.report_busy, executor.report_queued) == (0, 0)
        held = threading.Event()
        pushing = executor.submit(held.wait, 10)
        behind = executor.submit(_named, names)
    finally:
        timing.CURRENT.reset(token)
    assert [name.split("_")[0] for name in names] == ["agent-hub-report", "agent-hub-report"]
    deadline = time.monotonic() + 5
    while executor.report_busy != 1 and time.monotonic() < deadline:
        time.sleep(0.001)
    # a push holds the report lane and another waits for it: counted apart, and the other lanes go on
    assert (executor.report_busy, executor.report_queued, executor.device_busy, executor.device_queued) == (1, 1, 1, 1)
    assert (executor.busy, executor.queued) == (2, 2)
    release.set()
    assert holding.result(5) is True
    assert waiting.result(5).startswith("agent-hub-device")  # a device call got its thread while the push held its own
    with timing.attributed("test.job"):
        assert executor.submit(lambda: threading.current_thread().name).result(5).startswith("agent-hub-worker")
    held.set()
    assert pushing.result(5) is True
    assert behind.result(5) == 1
    assert names[2].startswith("agent-hub-report")
    executor.shutdown(wait=True)
    assert (executor.busy, executor.queued, executor.report_busy, executor.report_queued) == (0, 0, 0, 0)


def test_a_push_cancelled_while_it_waits_waits_no_more(figures: timing.Timings) -> None:
    executor = timing.TimedExecutor(1, report_workers=1)
    release = threading.Event()
    ran: list[bool] = []
    token = timing.CURRENT.set(timing.Owner("POST", "/v1/device/outbox"))
    try:
        executor.submit(release.wait, 10)
        executor.submit(ran.append, True)
        executor.shutdown(wait=False, cancel_futures=True)
        release.set()
        executor.shutdown(wait=True)
        assert (executor.queued, executor.report_queued, executor.report_busy, ran) == (0, 0, 0, [])
        with pytest.raises(RuntimeError):  # the report lane is shut down too
            executor.submit(int)
    finally:
        timing.CURRENT.reset(token)
    assert (executor.queued, executor.report_queued) == (0, 0)


def test_a_shutdown_tells_every_lane_before_it_waits_for_one(figures: timing.Timings) -> None:
    """A shutdown that cancels what waits reaches every lane at once: while a push still holds the report lane, the
    device work that waits is cancelled already and never runs once its lane's thread is free."""
    executor = timing.TimedExecutor(1)
    pushing, polling = threading.Event(), threading.Event()
    ran: list[bool] = []
    token = timing.CURRENT.set(timing.Owner("POST", "/v1/device/outbox"))
    try:
        push = executor.submit(pushing.wait, 10)
    finally:
        timing.CURRENT.reset(token)
    token = timing.CURRENT.set(timing.Owner("GET", "/v1/device/state"))
    try:
        poll = executor.submit(polling.wait, 10)
        behind = executor.submit(ran.append, True)
    finally:
        timing.CURRENT.reset(token)
    deadline = time.monotonic() + 5
    while (executor.report_busy, executor.device_busy) != (1, 1) and time.monotonic() < deadline:
        time.sleep(0.001)
    assert (executor.report_busy, executor.device_busy, executor.device_queued) == (1, 1, 1)
    ending = threading.Thread(target=executor.shutdown, kwargs={"wait": True, "cancel_futures": True})
    ending.start()
    try:
        deadline = time.monotonic() + 5
        while not behind.cancelled() and time.monotonic() < deadline:
            time.sleep(0.001)
        cancelled_while_the_push_held = behind.cancelled() and not push.done()
        polling.set()  # the device thread is free now: nothing that waited there may run
        assert poll.result(5) is True
    finally:
        polling.set()
        pushing.set()
        ending.join(10)
    assert cancelled_while_the_push_held
    assert not ending.is_alive()
    assert (ran, executor.queued, executor.device_queued, executor.busy) == ([], 0, 0, 0)


def test_device_work_cancelled_while_it_waits_waits_no_more(figures: timing.Timings) -> None:
    executor = timing.TimedExecutor(1, device_workers=1)
    release = threading.Event()
    ran: list[bool] = []
    token = timing.CURRENT.set(timing.Owner("GET", "/v1/device/github-events"))
    try:
        executor.submit(release.wait, 10)
        executor.submit(ran.append, True)
    finally:
        timing.CURRENT.reset(token)
    executor.shutdown(wait=False, cancel_futures=True)
    release.set()
    executor.shutdown(wait=True)
    assert (executor.queued, executor.device_queued, executor.device_busy, ran) == (0, 0, 0, [])


def test_work_cancelled_while_it_waits_for_a_thread_waits_no_more(figures: timing.Timings) -> None:
    """A request's work cancelled in the queue (its task cancelled, a client gone) never runs: it leaves the count of
    the waiting work at once, so the watch reports no queue that is not there."""
    executor = timing.TimedExecutor(1)
    release = threading.Event()
    ran: list[bool] = []

    async def run() -> None:
        loop = asyncio.get_running_loop()
        loop.set_default_executor(executor)
        blocking = asyncio.ensure_future(asyncio.to_thread(release.wait, 10))
        waiting = asyncio.ensure_future(asyncio.to_thread(ran.append, True))
        await asyncio.sleep(0.05)
        assert (executor.busy, executor.queued) == (1, 1)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert executor.queued == 0
        release.set()
        assert await blocking is True

    asyncio.run(run())
    assert (executor.busy, executor.queued, ran) == (0, 0, [])
    executor = timing.TimedExecutor(1)
    release.clear()
    executor.submit(release.wait, 10)
    executor.submit(ran.append, True)
    executor.shutdown(wait=False, cancel_futures=True)
    release.set()
    executor.shutdown(wait=True)
    assert (executor.busy, executor.queued, ran) == (0, 0, [])


def test_the_executor_serves_asyncio_and_survives_a_failing_context(
    figures: timing.Timings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def run() -> tuple[int, timing.Owner]:
        asyncio.get_running_loop().set_default_executor(timing.TimedExecutor(2))
        with timing.attributed("test.executor") as owner:
            return await asyncio.to_thread(lambda: 7), owner

    value, owner = asyncio.run(run())
    assert value == 7
    assert owner.thread_wait_seconds > 0
    executor = timing.TimedExecutor(1)
    monkeypatch.setattr(timing, "CURRENT", Broken())
    assert executor.submit(lambda: 8).result(5) == 8
    executor.shutdown(wait=True)
    assert figures.failures == 1
    assert timing.default_workers() == min(32, (os.cpu_count() or 1) + 4)


def test_the_pool_counts_a_wait_that_fails(migrated_db: HubDatabase, figures: timing.Timings) -> None:
    """A borrower that waits in vain for the one connection of a full pool counts that wait too."""
    pool = open_pool(parse_connection_string(migrated_db.writer_url), min_size=1, max_size=1)
    try:
        with pool.connection(), timing.attributed("test.pool") as owner, pytest.raises(PoolTimeout):
            pool.getconn(timeout=0.05)
        assert owner.pool_wait_seconds >= 0.05
    finally:
        pool.close()


def test_a_call_to_the_log_store_is_an_outbound_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(loki_client, "transport", httpx.MockTransport(lambda request: httpx.Response(200, json={})))

    async def run() -> tuple[int, timing.Owner]:
        with timing.attributed("test.outbound") as owner:
            status, _body = await loki_client.fetch(LokiLogin("https://logs.example", "agent-hub", SECRET), {"q": "x"})
            return status, owner

    status, owner = asyncio.run(run())
    assert (status, owner.outbound_calls) == (200, 1)
    assert owner.outbound_seconds > 0


# --- the measurement never breaks the work ---------------------------------------------------------------------------


class Broken:
    """Stands in for a part of the measurement that fails."""

    def __getattr__(self, name: str) -> Any:
        raise RuntimeError("measurement bug")


def test_a_failing_measurement_never_breaks_a_request(
    timed: HubHarness, figures: timing.Timings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(figures, "request", _raise)
    monkeypatch.setattr(timing, "shape_of", _raise)
    assert timed.anon.get(f"/v1/test/timing/item/{PATH_ID}").status_code == 200
    assert timed.anon.get("/v1/test/timing/stream").content == b"firstlast"
    with timed.base.websocket_connect("/v1/test/timing/ws") as connected:
        assert connected.receive_json() == {"ok": True}
    assert figures.failures >= 4
    failures = [record for record in caplog.records if record.getMessage().startswith("hub.timing failed")]
    assert len(failures) == 1  # logged once per process
    monkeypatch.setattr(timing, "CURRENT", Broken())
    assert timed.anon.get("/v1/test/timing/refused").status_code == 404
    assert timing.begin({"type": "http"}, 0.0).recorded


def _raise(*_args: Any, **_kwargs: Any) -> Any:
    raise RuntimeError("measurement bug")


def test_a_failing_clock_step_is_counted(figures: timing.Timings, monkeypatch: pytest.MonkeyPatch) -> None:
    clock = timing.begin({"type": "websocket"}, time.perf_counter())
    monkeypatch.setattr(timing, "time", SimpleNamespace(perf_counter=_raise))
    clock.started(101)
    clock.sent()
    clock.finish()
    assert figures.failures == 3
    assert timing.CURRENT.get() is None


# --- statements ------------------------------------------------------------------------------------------------------


def test_the_pool_times_every_statement(hub_pool: ConnectionPool[Any], figures: timing.Timings) -> None:
    """`executemany` outside a transaction runs in the pipeline psycopg opens where libpq supports one: it counts once,
    and the `BEGIN` psycopg sends before it is part of its time, not a command of its own."""
    assert psycopg.Pipeline.is_supported()  # so `executemany` below takes the pipeline
    with hub_pool.connection() as connection:
        assert isinstance(connection.cursor(), timing.TimedCursor)
        with connection.cursor() as cursor:
            cursor.executemany("SELECT %s::int", [(1,), (2,)])
            with pytest.raises(psycopg.errors.UndefinedTable):
                cursor.execute("SELECT * FROM hub.no_such_table WHERE id = %s", (SECRET,))
        connection.rollback()
    found = {item.shape.text: item for item in figures.snapshot().statements}
    assert found["SELECT %s::int"].owner == timing.UNATTRIBUTED
    assert found["SELECT %s::int"].count == 1
    assert found["SELECT * FROM hub.no_such_table WHERE id = %s"].count == 1
    assert "BEGIN" not in counted(figures, timing.UNATTRIBUTED)


def test_a_connection_outside_the_pool_is_not_timed(migrated_db: Any, figures: timing.Timings) -> None:
    with psycopg.connect(migrated_db.writer_url) as connection:
        connection.execute("SELECT 1")
        connection.commit()
    assert figures.snapshot().statements == ()


def test_a_new_connection_gets_the_timed_cursor(migrated_db: Any) -> None:
    with psycopg.connect(migrated_db.writer_url) as connection:
        configure(connection)
        assert connection.cursor_factory is timing.TimedCursor


def test_statements_of_a_job_are_attributed_to_it(hub_pool: ConnectionPool[Any], figures: timing.Timings) -> None:
    """Also on the runner's own threads (`agent_hub.jobs.runner`): the pass runs in a copy of the context that names
    the job."""
    threads: list[str] = []

    def run(context: Any) -> None:
        threads.append(threading.current_thread().name)
        with context.pool.connection() as connection:
            connection.execute("SELECT %s::text", (SECRET,))

    runner = JobRunner([Job("test.timing", 60.0, run)], SimpleNamespace(pool=hub_pool))

    async def once() -> bool:
        try:
            return await runner.run_once(runner.jobs[0])
        finally:
            await runner.stop()

    assert asyncio.run(once()) is True
    owners = {item.owner for item in figures.snapshot().statements if item.shape.text == "SELECT %s::text"}
    assert owners == {"job test.timing"}
    assert timing.CURRENT.get() is None
    assert [name.startswith("agent-hub-job") for name in threads] == [True]


HOLD_SECONDS = 2.0
"""How long the passes of `test_a_request_gets_a_thread_while_every_job_thread_is_busy` hold their threads."""
THREADS = 3
"""The general threads of the requests and the threads of the job runner in that test: one fixed number for both, so
the test is the same on a host of any number of cores (`default_workers` and `job_workers` follow the host)."""


def test_a_request_gets_a_thread_while_every_job_thread_is_busy(
    timed: HubHarness,
    hub_pool: ConnectionPool[Any],
    figures: timing.Timings,
    lines: pytest.LogCaptureFixture,
    slow_bound: None,
) -> None:
    """Inventory F-PR2196, ADR-1191 section 3: the hub's loop runs on a `TimedExecutor` as served (`agent_hub.cli`)
    with `THREADS` general threads, and `THREADS` passes of jobs on a runner of `THREADS` threads hold their thread for
    `HOLD_SECONDS`. A request still gets a thread at once and answers while they hold. Before, the passes ran on the
    requests' threads: they held every general thread and the request waited until the first pass ended. The
    statements of the passes still name their jobs."""
    portal = timed.base.portal
    assert portal is not None
    executor = timing.TimedExecutor(THREADS)
    release = threading.Event()
    holding: list[threading.Thread] = []

    def hold(context: Any) -> None:
        with context.pool.connection() as connection:
            connection.execute("SELECT %s::text AS job_pass", ("held",))
        holding.append(threading.current_thread())
        release.wait(30)

    jobs = [Job(f"test.hold.n{number}", 3600.0, hold) for number in range(THREADS)]
    runner = JobRunner(jobs, SimpleNamespace(pool=hub_pool), workers=THREADS)
    passes: list[asyncio.Task[bool]] = []

    async def hold_every_thread() -> None:
        asyncio.get_running_loop().set_default_executor(executor)
        passes.extend(asyncio.create_task(runner.run_once(job)) for job in jobs)
        deadline = time.monotonic() + 10
        while len(holding) < len(jobs) and time.monotonic() < deadline:
            await asyncio.sleep(0.005)

    async def ended() -> list[bool]:
        try:
            return list(await asyncio.gather(*passes))
        finally:
            await runner.stop()

    timer = threading.Timer(HOLD_SECONDS, release.set)
    ended_passes: list[bool] = []
    try:
        portal.call(hold_every_thread)
        timer.start()
        assert len(holding) == len(jobs), "the passes never held their threads"
        busy_beside_the_passes = executor.busy  # the requests' threads the passes hold: none
        timing.configure(slow_seconds=1e-9)  # every request writes where its time went
        response = timed.anon.get(f"/v1/test/timing/item/{PATH_ID}")
        still_held = not release.is_set()
    finally:  # also on a failed assertion: the passes end and the runner stops
        release.set()
        timer.cancel()
        ended_passes = portal.call(ended)
    assert ended_passes == [True] * len(jobs)
    assert response.status_code == 200
    assert busy_beside_the_passes == 0, "the passes held the requests' threads"
    assert still_held, "the request answered only after the passes ended"
    [line] = slow_lines(lines)
    # it waited for no pass: a bound of the hold itself, which a loaded runner does not reach
    assert float(fields(line)["thread_wait_ms"]) < HOLD_SECONDS * 1000
    assert {thread.name.startswith("agent-hub-job") for thread in holding} == {True}
    owners = {item.owner for item in figures.snapshot().statements if item.shape.text.endswith("AS job_pass")}
    assert owners == {f"job {job.name}" for job in jobs}
    assert [thread.name for thread in holding if thread.is_alive()] == []  # the stop ended the runner's threads


def test_the_jobs_never_hold_every_connection_of_the_general_pool(
    migrated_db: HubDatabase, figures: timing.Timings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Inventory F-PR2196, ADR-1191 section 3: on a host of 8 cores `default_workers()` is 12, more than the
    `GENERAL_POOL_MAX` connections of the served hub's general pool. With every job thread holding a connection of that
    pool, a request still gets one within its normal time: the job runner never has more threads than it may hold
    connections of the general pool (`agent_hub.jobs.runner.job_workers`). Before, 10 of the 12 passes held every
    connection and the request waited for one until the pool's timeout."""
    monkeypatch.setattr(os, "cpu_count", lambda: 8)
    assert timing.default_workers() > pool_module.GENERAL_POOL_MAX
    pool = open_pool(
        parse_connection_string(migrated_db.writer_url), max_size=2, general_size=pool_module.GENERAL_POOL_MAX
    )
    release = threading.Event()
    holding: list[int] = []
    count = threading.Lock()

    def hold(context: Any) -> None:
        with context.pool.connection():
            with count:
                holding.append(1)
            release.wait(30)

    jobs = [Job(f"test.pool.n{number}", 3600.0, hold) for number in range(timing.default_workers())]
    runner = JobRunner(jobs, SimpleNamespace(pool=pool))
    request = timing.Owner("GET", TEMPLATE)

    def borrow() -> int:
        token = timing.CURRENT.set(request)
        try:
            with pool.connection(timeout=1.0) as connection:
                row = connection.execute("SELECT 1").fetchone()
        finally:
            timing.CURRENT.reset(token)
        assert row is not None
        return int(row[0])

    async def scenario() -> tuple[int, int]:
        passes = [asyncio.create_task(runner.run_once(job)) for job in jobs]
        try:
            deadline = time.monotonic() + 10
            while len(holding) < min(len(jobs), runner.workers) and time.monotonic() < deadline:
                await asyncio.sleep(0.005)
            await asyncio.sleep(0.05)  # no further pass takes a connection
            held = len(holding)
            return held, await asyncio.to_thread(borrow)
        finally:
            release.set()
            await asyncio.gather(*passes)
            await runner.stop()

    try:
        held, answered = asyncio.run(scenario())
    finally:
        pool.close()
    assert held == runner.workers < pool_module.GENERAL_POOL_MAX
    assert answered == 1
    assert request.pool_wait_seconds < 1.0


def test_a_slow_statement_writes_one_line(
    hub_pool: ConnectionPool[Any],
    figures: timing.Timings,
    lines: pytest.LogCaptureFixture,
    slow_statements: statement_budget.SlowStatements,
) -> None:
    """The slow statement sleeps longer than the budget on the server, so it is over the budget on any runner and writes
    its one line; the statements at and under the budget are given their duration, independent of the clock, and write
    none. No other statement is required to be fast."""
    with timing.attributed("test.slow"):
        with hub_pool.connection() as connection:
            connection.execute("SELECT pg_sleep(0.52), %s::text", (SECRET,))
        timing.statement_done("SELECT timing_at_budget", maximum.DEFAULT_SECONDS)
        timing.statement_done("SELECT timing_under_budget", 0.0)
    slow = [record for record in lines.records if record.getMessage().startswith("hub.statement ")]
    mine = [record for record in slow if record.getMessage().endswith('sql="SELECT pg_sleep(?), %s::text"')]
    assert len(mine) == 1
    assert mine[0].levelno == logging.WARNING
    assert mine[0].getMessage().startswith('hub.statement owner="job test.slow" ms=')
    assert not [record for record in slow if "timing_at_budget" in record.getMessage()]
    assert not [record for record in slow if "timing_under_budget" in record.getMessage()]
    [found] = [item for item in figures.snapshot().statements if item.shape.text.startswith("SELECT pg_sleep")]
    assert (found.count, found.over) == (1, 1)
    assert found.largest >= 0.52
    _take(slow_statements, "job test.slow", "SELECT pg_sleep(?), %s::text")  # made slow on purpose, every other fails


def _take(collector: statement_budget.SlowStatements, owner: str, sql: str, count: int = 1) -> list[str]:
    """The `hub.statement` line(s) of the statement this test made slow on purpose (`pg_sleep` on the server), taken
    from the collector of the running test (`slow_statements`): exactly `count` of owner `owner` and shape `sql`, else
    the test fails; every other slow statement still fails it (`tests/platform/hub/statement_budget.py`)."""
    head, tail = f"hub.statement owner={json.dumps(owner)} ms=", f" sql={json.dumps(sql)}"
    return collector.take(lambda text: text.startswith(head) and text.endswith(tail), count)


# --- pipeline mode: psycopg queues, the server's time is spent in the waits of the connection ------------------------


def of_owner(figures: timing.Timings, owner: str) -> dict[str, timing.StatementFigures]:
    """The statement figures of `owner` by the text of their shape."""
    return {item.shape.text: item for item in figures.snapshot().statements if item.owner == owner}


@pytest.mark.parametrize("nested", [False, True])
def test_a_slow_statement_in_a_pipeline_counts_under_the_pipeline_wait(
    hub_pool: ConnectionPool[Any],
    figures: timing.Timings,
    lines: pytest.LogCaptureFixture,
    slow_statements: statement_budget.SlowStatements,
    nested: bool,
) -> None:
    """Pins that psycopg waits for a pipeline through `Connection.wait` (`TimedConnection.wait`): the statement is only
    queued and counts its send under its own shape; the server's 0.52 s is in the wait of the pipeline's exit, one
    figure of `PIPELINE WAIT` over the budget with its one line, in the owner's database time. The sum of what is
    counted is not more than the time that passed, so nothing is counted twice."""
    with timing.attributed("pipe", "task") as owner, hub_pool.connection() as connection:
        before, begun = owner.statement_seconds, time.perf_counter()
        with connection.pipeline(), connection.pipeline() if nested else contextlib.nullcontext():
            connection.execute("SELECT pg_sleep(0.52), %s::text", (SECRET,))
        counted_in, passed = owner.statement_seconds - before, time.perf_counter() - begun
    found = of_owner(figures, "task pipe")
    assert found["SELECT pg_sleep(?), %s::text"].count == 1
    wait = found[timing.PIPELINE_WAIT]
    assert wait.shape is timing.PIPELINE_SHAPE
    assert wait.over == 1
    assert wait.count == 1 or nested  # a nested pipeline also waits at its own enter and exit
    assert wait.largest >= 0.52
    assert "BEGIN" not in found  # queued inside the statement
    slow = [record.getMessage() for record in lines.records if record.getMessage().startswith("hub.statement ")]
    mine = [text for text in slow if text.endswith(f'sql="{timing.PIPELINE_WAIT}"')]
    assert len(mine) == 1
    assert mine[0].startswith('hub.statement owner="task pipe" ms=')
    assert SECRET not in "\n".join(slow)
    piped = sum(found[text].seconds for text in ("SELECT pg_sleep(?), %s::text", timing.PIPELINE_WAIT))
    assert 0.52 <= piped <= counted_in + 1e-9
    assert counted_in <= passed
    _take(slow_statements, "task pipe", timing.PIPELINE_WAIT)


def test_begin_and_commit_in_a_pipeline_are_part_of_its_wait(
    commits: HubDatabase,
    hub_pool: ConnectionPool[Any],
    figures: timing.Timings,
    slow_statements: statement_budget.SlowStatements,
) -> None:
    """A transaction in a pipeline: psycopg queues its `BEGIN` and `COMMIT` and sends them in a wait of the pipeline,
    so they count as part of that wait, not as commands of their own; the deferred trigger's 0.52 s in the `COMMIT` is
    in a `PIPELINE WAIT` over the budget, and nothing is counted twice."""
    with timing.attributed("pipe tx", "task") as owner, hub_pool.connection() as connection:
        before, begun = owner.statement_seconds, time.perf_counter()
        with connection.pipeline(), connection.transaction():
            connection.execute(f"INSERT INTO {COMMIT_TABLE} (fail) VALUES (false)")
        counted_in, passed = owner.statement_seconds - before, time.perf_counter() - begun
    found = of_owner(figures, "task pipe tx")
    assert found[f"INSERT INTO {COMMIT_TABLE} (fail) VALUES (false)"].count == 1
    assert not {"BEGIN", "COMMIT", "SAVEPOINT", "RELEASE"} & set(found)
    wait = found[timing.PIPELINE_WAIT]
    assert wait.over == 1
    assert wait.largest >= 0.52
    assert 0.52 <= counted_in <= passed
    with hub_pool.connection() as connection:
        assert connection.execute(f"SELECT count(*) FROM {COMMIT_TABLE}").fetchone() == (1,)
    _take(slow_statements, "task pipe tx", timing.PIPELINE_WAIT)


def test_an_error_in_a_pipeline_raises_unchanged_and_its_wait_is_counted(
    hub_pool: ConnectionPool[Any], figures: timing.Timings
) -> None:
    with timing.attributed("pipe error", "task"), hub_pool.connection() as connection:
        with pytest.raises(psycopg.errors.DivisionByZero), connection.pipeline():
            connection.execute("SELECT 1 / %s::int", (0,))
        connection.rollback()
    found = of_owner(figures, "task pipe error")
    assert found["SELECT ? / %s::int"].count == 1
    assert found[timing.PIPELINE_WAIT].count >= 1
    assert figures.failures == 0


def test_the_results_fetched_in_a_pipeline_wait_for_the_server(
    hub_pool: ConnectionPool[Any], figures: timing.Timings, slow_statements: statement_budget.SlowStatements
) -> None:
    """A result read inside the pipeline (`fetchone` flushes and fetches) is a wait of the pipeline as well."""
    with timing.attributed("pipe fetch", "task"), hub_pool.connection() as connection, connection.pipeline():
        cursor = connection.execute("SELECT 7 FROM pg_sleep(0.52)")
        assert cursor.fetchone() == (7,)
    wait = of_owner(figures, "task pipe fetch")[timing.PIPELINE_WAIT]
    assert wait.over == 1
    assert wait.largest >= 0.52
    _take(slow_statements, "task pipe fetch", timing.PIPELINE_WAIT)


@pytest.mark.parametrize("pipelined", [True, False])
def test_executemany_is_one_statement_with_or_without_pipeline_support(
    hub_pool: ConnectionPool[Any],
    figures: timing.Timings,
    monkeypatch: pytest.MonkeyPatch,
    slow_statements: statement_budget.SlowStatements,
    pipelined: bool,
) -> None:
    """`executemany` in the pipeline psycopg opens itself where libpq supports one, and without it: one statement with
    the server's time, no `PIPELINE WAIT` (a wait inside a statement is part of it)."""
    if not pipelined:
        monkeypatch.setattr(psycopg.Pipeline, "is_supported", classmethod(lambda _cls: False))
    assert psycopg.Pipeline.is_supported() is pipelined
    with timing.attributed("many", "task"), hub_pool.connection() as connection:
        connection.cursor().executemany("SELECT pg_sleep(%s)", [(0.26,), (0.26,)])
    found = of_owner(figures, "task many")
    many = found["SELECT pg_sleep(%s)"]
    assert (many.count, many.over) == (1, 1)
    assert many.largest >= 0.52
    assert timing.PIPELINE_WAIT not in found
    _take(slow_statements, "task many", "SELECT pg_sleep(%s)")


def test_executemany_in_an_explicit_pipeline_rides_it(
    hub_pool: ConnectionPool[Any], figures: timing.Timings, slow_statements: statement_budget.SlowStatements
) -> None:
    """Inside a pipeline of the caller `executemany` rides it: one statement, and the server's time is either in it or
    in the pipeline's wait, counted once."""
    with timing.attributed("many piped", "task") as owner, hub_pool.connection() as connection:
        before, begun = owner.statement_seconds, time.perf_counter()
        with connection.pipeline():
            connection.cursor().executemany("SELECT pg_sleep(%s)", [(0.26,), (0.26,)])
        counted_in, passed = owner.statement_seconds - before, time.perf_counter() - begun
    found = of_owner(figures, "task many piped")
    assert found["SELECT pg_sleep(%s)"].count == 1
    assert "BEGIN" not in found
    assert 0.52 <= counted_in <= passed
    # the server's 0.52 s is in the statement or in the pipeline's wait (above): exactly one of the two lines
    head = 'hub.statement owner="task many piped" ms='
    tails = (f" sql={json.dumps('SELECT pg_sleep(%s)')}", f" sql={json.dumps(timing.PIPELINE_WAIT)}")
    slow_statements.take(lambda text: text.startswith(head) and text.endswith(tails))


def test_a_pipeline_waits_for_its_results_only(hub_pool: ConnectionPool[Any]) -> None:
    """psycopg waited twice for every statement of a pipeline, more often than without one; each wait gives up the
    interpreter. Red on develop d25a3a67: 20 statements took more than 40 waits."""
    with hub_pool.connection() as connection:
        connection.execute("SELECT 1")
        with driver_waits.counted() as waits:
            with connection.pipeline():
                cursors = [connection.execute("SELECT %s::int", (number,), prepare=False) for number in range(20)]
            assert [cursor.fetchone() for cursor in cursors] == [(number,) for number in range(20)]
    assert 1 <= len(waits) <= 5, waits


def test_a_pipeline_that_sends_and_gets_more_than_the_connection_holds_ends(hub_pool: ConnectionPool[Any]) -> None:
    """24 MB in each direction: once the connection takes no more, the results are read in between, so neither side
    waits for the other for ever."""
    text = "x" * 400_000
    with hub_pool.connection() as connection:
        with connection.pipeline():
            cursors = [connection.execute("SELECT %s::text", (text,)) for _ in range(60)]
        assert all(cursor.fetchone() == (text,) for cursor in cursors)


def test_a_pipeline_status_that_cannot_be_read_is_counted_and_waits_untimed(figures: timing.Timings) -> None:
    broken = cast(timing.TimedConnection, SimpleNamespace(pgconn=None))
    assert timing.TimedConnection.pipeline_on(broken) is False
    assert figures.failures == 1


# --- commands of the connection itself: BEGIN, SAVEPOINT, RELEASE, COMMIT, ROLLBACK -----------------------------------


def test_a_slow_commit_counts_under_the_request_and_writes_its_line(
    commits: HubDatabase,
    timed: HubHarness,
    figures: timing.Timings,
    lines: pytest.LogCaptureFixture,
    slow_statements: statement_budget.SlowStatements,
) -> None:
    """The deferred trigger sleeps 0.52 s in the `COMMIT`: the commit is a statement of the request, in its `db_ms`,
    and writes its `hub.statement` line; the sleep on the server makes it slow on any runner, and no other statement is
    required to be fast."""
    assert timed.anon.get("/v1/test/timing/commit").json() == {"ok": True}
    [line] = request_lines(lines)
    found = fields(line)
    assert float(found["db_ms"]) >= 520
    owner = "GET /v1/test/timing/commit"
    counts = counted(figures, owner)
    assert (counts["BEGIN"], counts["COMMIT"]) == (1, 1)
    [commit] = [item for item in figures.snapshot().statements if item.owner == owner and item.shape.text == "COMMIT"]
    assert (commit.over, commit.largest >= 0.52) == (1, True)
    slow = [record.getMessage() for record in lines.records if record.getMessage().startswith("hub.statement ")]
    mine = [text for text in slow if text.endswith('sql="COMMIT"')]
    assert len(mine) == 1
    assert mine[0].startswith(f'hub.statement owner="{owner}" ms=')
    _take(slow_statements, owner, "COMMIT")


def test_a_rollback_on_an_exception_counts_under_the_request(
    timed: HubHarness, figures: timing.Timings, lines: pytest.LogCaptureFixture
) -> None:
    assert timed.anon.get("/v1/test/timing/rollback").status_code == 503
    counts = counted(figures, "GET /v1/test/timing/rollback")
    assert (counts["BEGIN"], counts["ROLLBACK"], counts.get("COMMIT", 0)) == (1, 1, 0)


def test_every_transaction_command_passes_the_hook(hub_pool: ConnectionPool[Any], figures: timing.Timings) -> None:
    """Pins psycopg's private hook `_exec_command` (`TimedConnection`): every command of a transaction block, an
    explicit commit and rollback, and a nested block (a savepoint) with an exception that propagates unchanged. The
    `BEGIN` psycopg sends before a statement outside a transaction is part of that statement, not counted twice."""
    with timing.attributed("tx", "task"), hub_pool.connection() as connection:
        assert isinstance(connection, timing.TimedConnection)
        with connection.transaction():
            connection.execute("SELECT 1")
            with connection.transaction():
                connection.execute("SELECT 2")
            with pytest.raises(ValueError, match="inner") as raised, connection.transaction():
                raise ValueError("inner")
            assert type(raised.value) is ValueError
        connection.execute("SELECT 3")  # an implicit BEGIN inside the statement
        connection.commit()
        connection.execute("SELECT 4")
        connection.rollback()
    counts = counted(figures, "task tx")  # a quiet connection is lent without the pool's full check
    assert counts.pop("SELECT ?") == 4  # the four statements
    assert counts == {"BEGIN": 1, "SAVEPOINT": 2, "RELEASE": 2, "ROLLBACK TO SAVEPOINT": 1, "ROLLBACK": 1, "COMMIT": 2}


def test_a_command_inside_a_statement_runs_psycopgs_own_generator(hub_pool: ConnectionPool[Any]) -> None:
    """Inside a statement of a `TimedCursor` a command is psycopg's own generator, without a wrapper; outside it is
    `_timed_command` (the figures of both cases: `test_every_transaction_command_passes_the_hook`)."""
    with hub_pool.connection() as connection:
        assert isinstance(connection, timing.TimedConnection)
        connection.inside_statement = 1
        try:
            inside: Any = connection._exec_command(b"SELECT 1")
        finally:
            connection.inside_statement = 0
        outside: Any = connection._exec_command(b"SELECT 1")
        assert inside.gi_code is psycopg.Connection._exec_command.__code__
        assert outside.gi_code is timing.TimedConnection._timed_command.__code__
        inside.close()
        outside.close()


def test_a_timed_cursor_on_a_plain_connection_times_its_statement(migrated_db: Any, figures: timing.Timings) -> None:
    """A `TimedCursor` on a connection of another class times its statement and counts nothing as inside it."""
    with psycopg.connect(migrated_db.writer_url, cursor_factory=timing.TimedCursor) as connection:
        connection.execute("SELECT 1")
        connection.cursor().executemany("SELECT %s", [(1,), (2,)])
        assert not hasattr(connection, "inside_statement")
    assert {item.shape.text: item.count for item in figures.snapshot().statements} == {
        "SELECT ?": 1,
        "SELECT %s": 1,
    }


def test_a_server_side_cursor_is_timed_by_fixed_names(hub_pool: ConnectionPool[Any], figures: timing.Timings) -> None:
    """A real server-side cursor (as `agent-hub export` and `storage-cleanup` use on a pooled connection): its
    `FETCH`, `MOVE`, `CLOSE` and the check `SELECT PG_CURSORS` pass the hook and count under fixed names, never with
    the cursor's name; its `DECLARE` is sent by the cursor itself and is not timed."""
    with timing.attributed("cursor", "task"), hub_pool.connection() as connection:
        with connection.cursor(name="timing_rows_7") as cursor:
            cursor.execute("SELECT generate_series(1, 10)")
            assert len(cursor.fetchmany(3)) == 3
            cursor.scroll(2)
            assert len(cursor.fetchall()) == 5
        connection.cursor(name="timing_never_declared").close()  # inside the transaction: psycopg checks pg_cursors
    counts = counted(figures, "task cursor")  # a quiet connection is lent without the pool's full check
    assert counts == {"BEGIN": 1, "FETCH": 2, "MOVE": 1, "CLOSE": 1, "SELECT PG_CURSORS": 1, "COMMIT": 1}
    assert all(name in {name for _, name in timing.COMMANDS} for name in counts)


def test_a_failing_commit_raises_its_own_error_and_is_counted(
    commits: HubDatabase, hub_pool: ConnectionPool[Any], figures: timing.Timings
) -> None:
    with timing.attributed("tx", "task"), hub_pool.connection() as connection:
        connection.execute(f"INSERT INTO {COMMIT_TABLE} (fail) VALUES (true)")
        with pytest.raises(psycopg.errors.RaiseException, match="deferred check failed"):
            connection.commit()
    assert counted(figures, "task tx")["COMMIT"] == 1


def test_a_failing_measurement_never_breaks_a_commit(
    commits: HubDatabase, hub_pool: ConnectionPool[Any], figures: timing.Timings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(figures, "statement", _raise)
    with hub_pool.connection() as connection, connection.transaction():
        connection.execute(f"INSERT INTO {COMMIT_TABLE} (fail) VALUES (false)")
    with hub_pool.connection() as connection:
        row = connection.execute(f"SELECT count(*) FROM {COMMIT_TABLE}").fetchone()
    assert row == (1,)
    assert figures.failures >= 3  # BEGIN, the INSERT and the COMMIT went on unmeasured


def test_the_check_of_a_lent_connection_counts_under_the_borrower(
    hub_pool: ConnectionPool[Any], figures: timing.Timings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pool checks a connection in the borrower's thread when it lends it (`agent_hub.db.pool.check`): a quiet
    connection is lent without a statement, and the full check of one that shows a sign of a break (here: its socket
    taken as not quiet) counts under the borrower's owner, never under `thread pool`."""
    check_text = pool_check_text()
    with timing.attributed("quiet", "task"), hub_pool.connection():
        pass
    assert counted(figures, "task quiet") == {}
    monkeypatch.setattr(pool_module, "_quiet", lambda connection: False)
    with timing.attributed("lend", "task"), hub_pool.connection():
        pass
    assert counted(figures, "task lend").get(check_text) == 1
    assert check_text not in counted(figures, f"thread {POOL_OWNER}")


def test_the_pool_owns_the_return_of_a_connection(hub_pool: ConnectionPool[Any], figures: timing.Timings) -> None:
    """Pins psycopg_pool's private step `_return_connection` (`HubPool`): a connection returned inside a transaction is
    rolled back by the pool in its own thread, under `thread pool`, never `(unattributed)`."""
    connection = hub_pool.getconn()
    connection.execute("SELECT 1")  # leaves the connection inside a transaction
    hub_pool.putconn(connection)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and "ROLLBACK" not in counted(figures, f"thread {POOL_OWNER}"):
        time.sleep(0.01)
    assert counted(figures, f"thread {POOL_OWNER}")["ROLLBACK"] == 1
    assert "ROLLBACK" not in counted(figures, timing.UNATTRIBUTED)


@pytest.mark.parametrize(
    ("command", "name"),
    [
        (b"BEGIN", "BEGIN"),
        ("begin isolation level serializable read only", "BEGIN"),
        (b"COMMIT", "COMMIT"),
        (b"ROLLBACK", "ROLLBACK"),
        (b'SAVEPOINT "_pg3_7"', "SAVEPOINT"),
        (sql.SQL("RELEASE {}").format(sql.Identifier("_pg3_7")), "RELEASE"),
        (sql.SQL("ROLLBACK TO {n}").format(n=sql.Identifier("_pg3_7")), "ROLLBACK TO SAVEPOINT"),
        (sql.SQL("PREPARE TRANSACTION {}").format("1_secret_xid"), "PREPARE TRANSACTION"),
        (sql.SQL("{} PREPARED {}").format(sql.SQL("COMMIT"), "1_secret_xid"), "COMMIT PREPARED"),
        (sql.SQL("{} PREPARED {}").format(sql.SQL("ROLLBACK"), "1_secret_xid"), "ROLLBACK PREPARED"),
        (b"DEALLOCATE _pg3_12", "DEALLOCATE"),
        (b"DEALLOCATE ALL", "DEALLOCATE"),
        (sql.SQL("FETCH FORWARD {} FROM {}").format(sql.Literal(3), sql.Identifier("rows")), "FETCH"),
        (sql.SQL("MOVE{} {} FROM {}").format(sql.SQL(" ABSOLUTE"), sql.Literal(4), sql.Identifier("rows")), "MOVE"),
        (sql.SQL("CLOSE {}").format(sql.Identifier("rows")), "CLOSE"),
        (
            sql.SQL("SELECT 1 FROM pg_catalog.pg_cursors WHERE name = {}").format(sql.Literal("rows")),
            "SELECT PG_CURSORS",
        ),
        (b"VACUUM secret_table", timing.OTHER_COMMAND),
        (b"BEGINNING", timing.OTHER_COMMAND),
        (b"", timing.OTHER_COMMAND),
    ],
)
def test_command_shapes_are_fixed_names(command: Any, name: str) -> None:
    """Every command of `COMMANDS` (from psycopg's source, both ends of the admitted range) by its fixed name, any
    other as `OTHER COMMAND`; nothing after the prefix - a name, a number, an xid - reaches the shape."""
    shape = timing.command_shape(command)
    assert shape.text == name
    assert shape is timing._COMMAND_SHAPES[name]
    assert "secret" not in shape.text


def test_the_command_names_are_the_allow_list() -> None:
    names = {name for _, name in timing.COMMANDS}
    assert names | {timing.OTHER_COMMAND} == set(timing._COMMAND_SHAPES)
    assert len({shape.digest for shape in timing._COMMAND_SHAPES.values()}) == len(timing._COMMAND_SHAPES)


def test_the_end_of_a_request_never_raises(figures: timing.Timings, monkeypatch: pytest.MonkeyPatch) -> None:
    """Like `attributed`, the clock leaves the context without raising past the request when the reset fails."""
    clock = timing.begin({"type": "http", "method": "GET"}, time.perf_counter())
    token = clock._token
    assert token is not None
    with monkeypatch.context() as patched:
        patched.setattr(timing, "CURRENT", Broken())
        clock.finish()
    assert figures.failures == 1
    timing.CURRENT.reset(token)  # the real reset the broken one could not do
    assert timing.CURRENT.get() is None


# --- work handed to another thread or task ----------------------------------------------------------------------------

SIGNAL_SHAPE = "SELECT %s::text AS signal"


@pytest.mark.parametrize(
    ("area", "owner"),
    [
        ("scheduler", "signal scheduler"),
        ("scheduler.retired", "signal scheduler"),
        ("notifications", "signal notifications"),
        ("access-decisions", "signal access-decisions"),
        ("device", "signal device"),
        ("modes", "signal modes"),
        ("invites", "signal invites"),
        ("push", "signal push"),
        ("work-start", "signal work-start"),
        ("subscriptions", "signal subscriptions"),
    ],
)
def test_the_work_of_each_signal_worker_has_its_owner(
    area: str, owner: str, hub_pool: ConnectionPool[Any], figures: timing.Timings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one worker thread of each signal area carries no context (`ThreadPoolExecutor.submit`): what it runs counts
    under `signal <area>`, not `(unattributed)` and not the request that emitted the signal."""
    context = SimpleNamespace(pool=hub_pool)
    ids = {"device_id": uuid.uuid4(), "org_id": uuid.uuid4(), "seq": 1}

    def work(*_args: Any) -> None:
        with hub_pool.connection() as connection:
            connection.execute(SIGNAL_SHAPE, (area,))

    with timing.attributed("emitter", "task"):  # the emitter's own owner must not reach the worker
        if area.startswith("scheduler"):
            monkeypatch.setitem(scheduler_signals._context, "hub", context)
            monkeypatch.setattr(scheduler_signals, "retired" if area == "scheduler.retired" else "run", work)
            (scheduler_signals.on_retired if area == "scheduler.retired" else scheduler_signals.on_device)("x", ids)
            scheduler_signals.wait()
        elif area in notification_signals.LANES:
            monkeypatch.setitem(notification_signals._context, "hub", context)
            notification_signals.queue(work, area)
            notification_signals.wait()
        elif area in ("device", "modes"):
            monkeypatch.setitem(device_signals._context, "hub", context)
            module: Any = device_signals if area == "device" else modes_signals
            monkeypatch.setattr(module, "reconcile" if area == "device" else "run", work)
            module.on_log_appended("log.appended", ids)
            module.wait()
        elif area == "invites":
            monkeypatch.setitem(invite_signals._context, "hub", context)
            monkeypatch.setattr(invite_signals, "announce", work)
            invite_signals.on_log_appended("log.appended", ids)
            invite_signals.wait()
        elif area == "work-start":
            # `work` answers None, a judgement made: the worker is done with the entry
            monkeypatch.setattr(work_starts, "_judged", work)
            asked = starts.Request(session_id=uuid.uuid4(), ticket="0" * 16, cpus=1, kind="work", action="poll")
            work_starts.queue(cast(Any, context), uuid.uuid4(), asked)
            work_starts.wait()
        elif area == "subscriptions":
            monkeypatch.setattr(subscription_checks, "make", work)
            subscription_checks.later(context, uuid.uuid4(), [uuid.uuid4()])
            subscription_checks.wait()
        else:
            monkeypatch.setitem(push_sender._context, "hub", context)
            monkeypatch.setattr(push_sender, "_run", work)
            push_sender.deliver([SimpleNamespace(kind="task.idle", ref=None)])
            push_sender.wait()
    owners = {item.owner for item in figures.snapshot().statements if item.shape.text == SIGNAL_SHAPE}
    assert owners == {owner}


def test_a_retired_device_without_a_bound_context_queues_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scheduler_signals, "_context", {})
    scheduler_signals.on_retired("device.retired", {"device_id": uuid.uuid4()})
    assert not scheduler_signals._WRITING.pending


def test_the_live_bus_threads_have_their_owners(
    migrated_db: HubDatabase, hub_pool: ConnectionPool[Any], figures: timing.Timings
) -> None:
    """The sender's `pg_notify` counts under `thread live_bus.send`, what the listener's callbacks read under
    `thread live_bus.listen`."""
    received = threading.Event()

    def on_message(_message: Any) -> None:
        with hub_pool.connection() as connection:
            connection.execute("SELECT %s::text AS bus", ("listen",))
        received.set()

    kwargs = parse_connection_string(migrated_db.writer_url).connect_kwargs()
    bus = Bus(kwargs, hub_pool, "receiver", on_event=print, on_message=on_message, on_gap=print)
    bus.start()
    try:
        assert bus.wait_ready()
        bus.send(encode("sender", Published(Audience("device", uuid.uuid4()), "reconcile", {})))
        assert received.wait(10)
    finally:
        bus.stop()
    owners = {item.shape.text: item.owner for item in figures.snapshot().statements}
    assert owners["SELECT %s::text AS bus"] == "thread live_bus.listen"
    assert owners[timing.shape_of(bus_module.NOTIFY_ALL).text] == "thread live_bus.send"


def test_the_read_log_writer_has_its_owner(
    hub_pool: ConnectionPool[Any], figures: timing.Timings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sweeper task and the final write of `stop` count under `task read_log`."""
    read_log = ReadLog(hub_pool, sweep=0.001)
    swept = threading.Event()
    finals: list[bool] = []

    # the signature of `ReadLog.flush`: the final write of `stop` passes `final=True`; a stand-in without it made that
    # write fail (logged, not raised), and the test passed only when two sweeps happened to run before the stop
    def flush(*, all_windows: bool = True, final: bool = False) -> int:
        with hub_pool.connection() as connection:
            connection.execute("SELECT %s::text AS read_log", (str(all_windows),))
        if final:
            finals.append(True)
        elif not all_windows:
            swept.set()
        return 0

    monkeypatch.setattr(read_log, "flush", flush)

    async def run() -> None:
        await read_log.start()
        while not swept.is_set():
            await asyncio.sleep(0.001)
        await read_log.stop()

    asyncio.run(run())
    assert finals == [True]  # the final write of `stop` ran, once
    found = {item.owner: item.count for item in figures.snapshot().statements if item.shape.text.endswith("read_log")}
    assert set(found) == {"task read_log"}
    assert found["task read_log"] >= 2  # at least one sweep and the final write


def test_the_lease_work_of_the_live_service_has_its_owner(timed: HubHarness, figures: timing.Timings) -> None:
    """A lease write a stream's close starts (`_spawn`) outlives the stream's request: it counts under
    `task live.leases`, and so does the renewal task."""
    service: StreamService = timed.app.state.stream
    portal = timed.base.portal
    assert portal is not None

    async def spawned() -> None:
        service._spawn(service._sync(set(), sweep=True))
        await asyncio.gather(*service._tasks)

    portal.call(spawned)
    assert "task live.leases" in {item.owner for item in figures.snapshot().statements}


def test_the_lease_renewal_has_its_owner_also_without_a_listening_bus(
    timed: HubHarness, figures: timing.Timings, caplog: pytest.LogCaptureFixture
) -> None:
    """A second live service with a bus that never listens: its start logs that and still renews the leases, under
    `task live.leases` and not under the lifespan that started it."""
    service = StreamService(timed.app.state.hub, renew_seconds=0.001)
    service.bus = SimpleNamespace(  # type: ignore[assignment]
        start=lambda: None, wait_ready=lambda: False, send_events=lambda texts: None, stop=lambda: None
    )
    portal = timed.base.portal
    assert portal is not None

    async def run() -> None:
        with timing.attributed("lifespan", "task"):
            await service.start()
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not any(
                item.owner == "task live.leases" for item in figures.snapshot().statements
            ):
                await asyncio.sleep(0.001)
            await service.stop()

    portal.call(run)
    assert "live bus: not listening yet" in caplog.text
    assert "task live.leases" in {item.owner for item in figures.snapshot().statements}


def test_no_statement_of_a_running_hub_is_unattributed(
    hub_config: HubConfig, hub_pool: ConnectionPool[Any], clock: FixedClock, figures: timing.Timings
) -> None:
    """A hub from its start to its stop, with a request: the start and the shutdown count under `task lifespan`, the
    pool's own work - the settings of the connections it opens and the reset after a borrower that changed them,
    both in its own threads - under `thread pool`, and no statement is left without an owner."""
    for hub in start_hub(hub_config, hub_pool, clock, routers=[("test", router)]):
        assert hub.anon.get(f"/v1/test/timing/item/{PATH_ID}").status_code == 200
        with (
            timing.attributed("probe", "task"),
            hub_pool.connection(),
            hub_pool.connection(),
            hub_pool.connection() as last,
        ):
            last.execute("SET jit = off")  # the pool opens further connections in its own threads and resets this one
    expected = {timing.shape_of(SESSION).text, timing.shape_of("RESET ALL; " + SESSION).text}
    deadline = time.monotonic() + 10  # the returned connections are reset in the pool's threads, after the return
    while time.monotonic() < deadline:
        found = figures.snapshot().statements
        pool = {item.shape.text for item in found if item.owner == f"thread {POOL_OWNER}"}
        if pool == expected:
            break
        time.sleep(0.01)
    assert pool == expected
    assert "task lifespan" in {item.owner for item in found}
    assert [item.shape.text for item in found if item.owner == timing.UNATTRIBUTED] == []


@pytest.mark.parametrize(
    ("text", "changes"),
    [
        ("SELECT 1", False),
        ("UPDATE hub.task SET state = %s", False),
        ("INSERT INTO t VALUES (1) ON CONFLICT (id) DO UPDATE SET a = 1", False),
        ("SET LOCAL jit = off", False),
        ("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ; SET LOCAL jit = off", False),
        ("SET CONSTRAINTS hub.x DEFERRED", False),
        ("SELECT pg_catalog.set_config('jit', 'off', true), set_config('a', current_setting('b'), true)", False),
        ("SET jit = off", True),
        ("set role none", True),
        ("SET LOCAL jit = off; SET work_mem = '1MB'", True),
        ("/* why */ SET jit = off", True),
        ("-- why\nSET jit = off", True),
        ("SET/**/jit = off", True),
        ("RESET ALL", True),
        ("DO $$ BEGIN PERFORM 1; END $$", True),
        ("SELECT set_config('jit', 'off', %s)", True),
        ("SELECT set_config('jit', 'off', false)", True),
        ("SELECT set_config('jit', 'off', true), set_config('jit', 'off', false)", True),
    ],
)
def test_a_statement_that_may_outlive_its_transaction_in_the_session_is_known(text: str, changes: bool) -> None:
    assert timing.changes_session(text) is changes
    assert timing.shape_of(text).session is changes


def test_a_query_of_an_unknown_type_counts_as_a_change_of_the_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """And so does one whose shape could not be read."""
    assert timing.shape_of(object()).session
    connection: Any = SimpleNamespace(altered=False)
    timing._note_session(connection, "SELECT 1")
    assert not connection.altered
    monkeypatch.setattr(timing, "shape_of", lambda _query: 1 / 0)
    timing._note_session(connection, "SELECT 1")
    assert connection.altered


def test_owners_of_other_work() -> None:
    def add(first: int, second: int) -> tuple[int, str]:
        owner = timing.CURRENT.get()
        assert owner is not None
        return first + second, owner.name

    assert timing.owned("signal", "x", add)(1, 2) == (3, "signal x")
    assert timing.CURRENT.get() is None

    async def named() -> str:
        owner = timing.CURRENT.get()
        assert owner is not None
        return owner.name

    async def in_task() -> str:
        return await asyncio.create_task(named(), context=timing.owned_context("task", "y"))

    assert asyncio.run(in_task()) == "task y"
    assert timing.CURRENT.get() is None
    with pytest.raises(ValueError, match="owner kind"):
        timing.owned_context("request", "y")
    with pytest.raises(ValueError, match="owner kind"):
        timing.owned("request", "x", add)
    with pytest.raises(ValueError, match="owner kind"), timing.attributed("x", "request"):
        pass
    answered = timing.Owner("GET", "/v1/x", "stream", answered=True)
    assert (answered.name, timing.Owner("GET", "/v1/x", answered=True).name) == ("GET /v1/x (open)", "GET /v1/x (late)")


def test_a_failing_owner_never_stops_the_work(figures: timing.Timings, monkeypatch: pytest.MonkeyPatch) -> None:
    """Work handed to a thread or task runs even when the measurement cannot name its owner."""
    monkeypatch.setattr(timing, "CURRENT", Broken())
    assert timing.owned("signal", "x", lambda: 5)() == 5
    assert timing.owned_context("task", "y").run(lambda: 6) == 6
    assert figures.failures == 2


def test_shapes_carry_no_values() -> None:
    assert timing.shape_of("SELECT 'it''s'  ,\n 12.5, x1, %(name)s").text == "SELECT ? , ?, x1, %(name)s"
    assert timing.shape_of(b"SELECT 7").text == "SELECT ?"
    assert timing.shape_of(" \n").text == timing.EMPTY_STATEMENT
    composed = sql.SQL("SELECT {} FROM {} WHERE id = {} AND b = {}").format(
        sql.Literal(SECRET), sql.Identifier("hub", "task"), sql.Placeholder(), sql.Literal(3)
    )
    assert timing.shape_of(composed).text == 'SELECT ? FROM "hub"."task" WHERE id = %s AND b = ?'
    assert timing.composed_text(sql.Literal(SECRET)) == "?"
    # a template string (`string.templatelib.Template`): its literal parts, never its values
    template = SimpleNamespace(strings=("SELECT * FROM t WHERE a = ", " AND b = ", ""), values=(SECRET, 1))
    assert timing.query_text(template) == "SELECT * FROM t WHERE a = ? AND b = ?"
    assert timing.query_text(SimpleNamespace(strings=("x", 1))) == "(SimpleNamespace)"
    assert timing.query_text(SECRET.encode().hex) == "(builtin_function_or_method)"
    long = "SELECT " + ", ".join(f"c{n}" for n in range(60))
    assert len(timing.shape_of(long).text) == timing.SQL_SHOWN
    assert timing.shape_of(long).digest == timing.shape_of(long).digest
    assert timing.shape_of("SELECT 1").digest == timing.shape_of("SELECT 2").digest


@pytest.mark.parametrize(
    ("text", "shape"),
    [
        ("SELECT $$sk-live-1$$, $body$sk-live-2 'q'$body$", "SELECT ?, ?"),
        ("SELECT E'sk-\\'live\\n3'", "SELECT ?"),
        ("SELECT B'1011', X'1F2E', N'sk-4', U&'sk\\0045'", "SELECT ?, ?, ?, ?"),
        ("SELECT 0x1F, 0o17, 0b101, 1e5, 2.5E-3, .5, 1_000", "SELECT ?, ?, ?, ?, ?, ?, ?"),
        ("SELECT x1, t2.c3, $1, %s, %(name)s FROM t", "SELECT x1, t2.c3, $1, %s, %(name)s FROM t"),
    ],
)
def test_every_constant_is_masked(text: str, shape: str) -> None:
    """Dollar-quoted strings, escape strings, bit, hex, national and Unicode strings, and hex, octal, binary,
    exponent and underscore numbers become `?`; identifiers and placeholders stay."""
    assert timing.shape_of(text).text == shape


def test_a_constant_the_pattern_does_not_know_shows_no_text() -> None:
    """An unterminated string or dollar quote left after masking: the statement is named by its hash alone."""
    for text in ("SELECT 'sk-live-unterminated", "SELECT $tag$sk-live-unterminated"):
        found = timing.shape_of(text)
        assert found.text == f"(statement {found.digest})"
        assert "sk-live" not in found.text


def test_the_shapes_remembered_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(timing, "_SHAPES", {})
    monkeypatch.setattr(timing, "MAX_SHAPES", 1)
    first = timing.shape_of("SELECT a")
    assert timing.shape_of("SELECT a") is first
    second = timing.shape_of("SELECT b")
    assert timing.shape_of("SELECT b") == second
    assert list(timing._SHAPES) == ["SELECT a"]


COMPOSED_QUERIES = (
    sql.SQL("SELECT {} FROM {} WHERE id = {} AND b = {}").format(
        sql.Literal(SECRET), sql.Identifier("hub", "task"), sql.Placeholder(), sql.Literal(3)
    ),
    sql.SQL("UPDATE {} SET {} WHERE {} = {}").format(
        sql.Identifier("t"),
        sql.SQL(", ").join(sql.SQL("{} = {}").format(sql.Identifier(c), sql.Placeholder(c)) for c in ("a", "b")),
        sql.Identifier("id"),
        sql.Placeholder("id", PyFormat.BINARY),
    ),
    sql.SQL("SELECT 'x' || {}, 12 FROM t").format(sql.Literal(SECRET)),
    sql.Composed([sql.SQL("SELECT "), sql.Composed([sql.Identifier('we"ird'), sql.SQL(", 1")]), sql.Literal(None)]),
    sql.SQL("SELECT 1"),
    sql.Identifier("only"),
    sql.Literal(SECRET),
)


@pytest.mark.parametrize("query", COMPOSED_QUERIES)
def test_a_composed_shape_is_the_same_with_and_without_the_cache(
    query: sql.Composable, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The remembered shape of a composed query (SQL parts, identifiers, placeholders, literals, nested) is the shape
    of its text, as without the cache; the second call is a lookup; no value is in the shape or the key."""
    monkeypatch.setattr(timing, "_COMPOSED", {})
    uncached = timing._shape(timing.composed_text(query))
    first = timing.shape_of(query)
    assert first == uncached
    assert timing.shape_of(query) is first
    assert SECRET not in first.text
    assert SECRET not in repr(timing.composed_key(query))
    assert list(timing._COMPOSED.values()) == [first]


def test_two_composed_queries_share_a_key_only_when_their_text_is_the_same() -> None:
    """Different parts never share a key - also an SQL part and an identifier of the same letters, or a nested
    composition that spells an identifier's tag; literals do, as their values are masked in the text anyway."""
    different = [
        sql.SQL("x"),
        sql.Identifier("x"),
        sql.Composed([sql.SQL("I"), sql.SQL("x")]),
        sql.Composed([sql.Identifier("x")]),
        sql.Placeholder(),
        sql.Placeholder("x"),
        sql.Placeholder("x", PyFormat.BINARY),
        sql.Identifier("x", "y"),
        sql.Identifier("x.y"),
    ]
    keys = [timing.composed_key(query) for query in different]
    assert len(set(keys)) == len(keys)
    texts = [timing.composed_text(query) for query in different]
    for one, key_one in enumerate(keys):
        for two, key_two in enumerate(keys):
            assert (key_one == key_two) <= (texts[one] == texts[two])
    same = (sql.SQL("a = {}").format(sql.Literal(SECRET)), sql.SQL("a = {}").format(sql.Literal(7)))
    assert timing.composed_key(same[0]) == timing.composed_key(same[1]) == (timing._COMPOSED_TAG, "a = ", None)
    assert timing.shape_of(same[0]) is timing.shape_of(same[1])


class _OwnSQL(sql.SQL):
    pass


class _OwnComposed(sql.Composed):
    pass


class _OwnIdentifier(sql.Identifier):
    pass


class _OwnLiteral(sql.Literal):
    pass


def test_a_subclass_of_a_part_keys_and_shapes_as_its_base() -> None:
    """A subclass of a psycopg part takes the slower path of `composed_key` and keys as its base, as `composed_text`
    writes it; a literal of any class is `None`, its value never in the key."""
    pairs = [
        (_OwnSQL("x"), sql.SQL("x")),
        (_OwnComposed([sql.SQL("a"), sql.Identifier("b")]), sql.Composed([sql.SQL("a"), sql.Identifier("b")])),
        (_OwnIdentifier("x"), sql.Identifier("x")),
        (_OwnLiteral(SECRET), sql.Literal(1)),
    ]
    for own, base in pairs:
        assert timing.composed_key(own) == timing.composed_key(base)
        assert timing.composed_text(own) == timing.composed_text(base)
        assert timing.shape_of(own) == timing.shape_of(base)
    assert timing.composed_key(_OwnLiteral(SECRET)) is None


def test_the_composed_key_reads_psycopgs_parts() -> None:
    """`composed_key` reads psycopg's own field `_obj` of each part: this fails when psycopg moves it."""
    query = sql.SQL("SELECT {} FROM {} WHERE a = {}").format(
        sql.Literal(1), sql.Identifier("s", "t"), sql.Placeholder()
    )
    assert timing.composed_key(query) == (
        timing._COMPOSED_TAG,
        "SELECT ",
        None,
        " FROM ",
        ("s", "t"),
        " WHERE a = ",
        (timing._PLACEHOLDER_TAG, "%s"),
    )


def test_the_composed_shapes_remembered_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(timing, "_COMPOSED", {})
    monkeypatch.setattr(timing, "MAX_SHAPES", 1)
    first = timing.shape_of(sql.SQL("SELECT a"))
    assert timing.shape_of(sql.SQL("SELECT a")) is first
    second = timing.shape_of(sql.Identifier("b"))
    assert timing.shape_of(sql.Identifier("b")) == second
    assert list(timing._COMPOSED) == ["SELECT a"]


def test_a_command_seen_before_is_looked_up_and_the_commands_remembered_are_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A command text or bytes is shaped once and then looked up, at most `MAX_SHAPES` of them; a composed command is
    shaped each time and never remembered."""
    monkeypatch.setattr(timing, "_COMMAND_SEEN", {})
    monkeypatch.setattr(timing, "MAX_SHAPES", 1)
    assert timing.command_shape(b"BEGIN") is timing._COMMAND_SHAPES["BEGIN"]
    assert timing.command_shape(b"BEGIN") is timing._COMMAND_SHAPES["BEGIN"]
    assert timing.command_shape("COMMIT") is timing._COMMAND_SHAPES["COMMIT"]
    assert timing.command_shape(sql.SQL("ROLLBACK")) is timing._COMMAND_SHAPES["ROLLBACK"]
    assert list(timing._COMMAND_SEEN.items()) == [(b"BEGIN", timing._COMMAND_SHAPES["BEGIN"])]


def test_no_request_line_is_built_for_a_logger_without_info(
    figures: timing.Timings, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the timing logger above INFO the request still counts, and the line's arguments are not even computed."""
    caplog.set_level(logging.WARNING, logger=timing.LOGGER)

    def never(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("no INFO line is built")

    monkeypatch.setattr(timing.LOG, "info", never)
    clock = timing.begin({"type": "http", "method": "GET", "path": "/x"}, time.perf_counter())
    clock.finish()
    found = figures.snapshot()
    assert [(route.method, route.count) for route in found.routes] == [("GET", 1)]
    assert found.failures == 0


def test_statement_figures_are_bounded() -> None:
    found = timing.Timings(max_statements=1)
    one, two = timing.Shape("a", "A"), timing.Shape("b", "B")
    found.statement("job x", one, 0.01)
    found.statement("job x", two, 0.6)
    found.statement("job x", one, 0.02)
    figures = {item.shape: item for item in found.snapshot().statements}
    assert figures[one].count == 2
    assert (figures[timing.OVERFLOW].count, figures[timing.OVERFLOW].over) == (1, 1)


# --- figures and textfile --------------------------------------------------------------------------------------------


def _spent(monkeypatch: pytest.MonkeyPatch, route: str, seconds: float, *statements: float) -> None:
    """A request of `GET <route>` that takes `seconds` by a clock the test holds, with statements of these durations."""
    now = [0.0]
    with monkeypatch.context() as patched:
        patched.setattr(timing, "time", SimpleNamespace(perf_counter=lambda: now[0]))
        clock = timing.begin({"type": "http", "method": "GET"}, 0.0)
        timing.route_found(route, "plain")
        for duration in statements:
            timing.statement_done("SELECT spent", duration)
        now[0] = seconds
        clock.started(200)
        clock.sent()
        clock.finish()


def test_a_request_and_its_statements_are_judged_by_the_maximum_of_their_endpoint(
    figures: timing.Timings,
    lines: pytest.LogCaptureFixture,
    slow_statements: statement_budget.SlowStatements,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Three routes: one with the default, one with a justified higher maximum, one with a stricter one. A statement has
    the higher of the default and the maximum of its request (owner's rule of 2026-12-30)."""
    monkeypatch.setattr(maximum, "_SECONDS", {("GET", "/slow"): 20.5, ("GET", "/fast"): 0.05})
    for route in ("/any", "/slow", "/fast"):
        _spent(monkeypatch, route, 0.4, 0.3)
        _spent(monkeypatch, route, 0.7, 0.6)
    _spent(monkeypatch, "/slow", 20.6, 20.55)
    _spent(monkeypatch, "/fast", 0.05)
    said = [fields(line) for line in request_lines(lines)]
    assert [(line["route"], line["max_ms"], line["budget"]) for line in said] == [
        *(("/any", "500", "ok"), ("/any", "500", "over")),
        *(("/slow", "20500", "ok"), ("/slow", "20500", "ok")),
        *(("/fast", "50", "over"), ("/fast", "50", "over")),
        *(("/slow", "20500", "over"), ("/fast", "50", "ok")),
    ]
    taken = figures.snapshot()
    assert {item.route: (item.over, item.limit) for item in taken.routes} == {
        "/any": (1, 0.5),
        "/slow": (1, 20.5),
        "/fast": (2, 0.05),
    }
    assert {item.owner: (item.over, item.limit) for item in taken.statements} == {
        "GET /any": (1, 0.5),
        "GET /slow": (1, 20.5),
        "GET /fast": (1, 0.5),
    }
    text = "\n".join(timing.prom_lines(taken))
    assert 'agent_hub_request_limit_seconds{method="GET",route="/slow",kind="plain"} 20.500000\n' in text
    assert re.search(r'agent_hub_statement_limit_seconds\{owner="GET /slow",statement="\w+"\} 20\.500000\n', text)
    for route in ("/any", "/slow", "/fast"):
        _take(slow_statements, f"GET {route}", "SELECT spent")


def test_the_histogram_buckets_and_the_budget() -> None:
    assert timing.bucket_index(0.0) == 0
    assert timing.bucket_index(0.1) == timing.BUCKETS.index(0.1)
    assert timing.bucket_index(0.1001) == timing.BUCKETS.index(0.1) + 1
    assert timing.bucket_index(11.0) == len(timing.BUCKETS)
    assert timing.cumulative([1, 0, 2]) == (1, 1, 3)
    found = timing.Timings()
    for seconds in (0.004, 0.5, 0.5001, 20.0):
        found.request("GET", "/v1/x", "plain", seconds)
    taken = found.snapshot()
    [route] = taken.routes
    assert route.buckets == (1, 1, 1, 1, 1, 1, 1, 2, 3, 3, 3, 3, 4)
    assert (route.count, route.over, route.largest) == (4, 2, 20.0)
    assert route.seconds == pytest.approx(21.0041)
    assert found.snapshot().routes[0].largest == 20.0  # a plain copy starts no new interval
    found.snapshot(interval=True)
    found.written()
    assert found.snapshot().routes[0].largest == 0.0  # a new interval, nothing in it yet


def largest(found: timing.Timings) -> tuple[dict[str, float], dict[str, float]]:
    """The interval maxima of the routes and of the statements (by shape text)."""
    taken = found.snapshot()
    return {i.route: i.largest for i in taken.routes}, {i.shape.text: i.largest for i in taken.statements}


def test_a_request_between_the_copy_and_the_write_is_in_the_next_file() -> None:
    """Request 0.5 s, the copy, request 0.3 s while the file is written, the write, request
    0.02 s - the next file shows 0.3 s, so no request falls between two files; statements alike."""
    found = timing.Timings()
    shape = timing.Shape("aaaaaaaaaaaa", "SELECT a")
    found.request("GET", "/v1/x", "plain", 0.5)
    found.statement("job x", shape, 0.5)
    taken = found.snapshot(interval=True)
    assert (taken.routes[0].largest, taken.statements[0].largest) == (0.5, 0.5)
    found.request("GET", "/v1/x", "plain", 0.3)
    found.statement("job x", shape, 0.3)
    found.written()
    found.request("GET", "/v1/x", "plain", 0.02)
    found.statement("job x", shape, 0.02)
    assert largest(found) == ({"/v1/x": 0.3}, {"SELECT a": 0.3})


def test_a_failed_write_keeps_the_larger_maximum_for_the_next_file() -> None:
    found = timing.Timings()
    found.request("GET", "/v1/x", "plain", 0.5)
    found.snapshot(interval=True)  # this write fails: `written` is not called
    found.request("GET", "/v1/x", "plain", 0.2)
    taken = found.snapshot(interval=True)  # the next write takes everything since the last successful one
    assert taken.routes[0].largest == 0.5
    found.request("GET", "/v1/x", "plain", 0.1)  # while the next file is written
    found.written()
    assert largest(found) == ({"/v1/x": 0.1}, {})
    found.snapshot(interval=True)
    found.written()
    assert largest(found) == ({"/v1/x": 0.0}, {})  # an interval without a request


def test_the_snapshot_is_sorted_outside_the_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    """The copy is sorted by route and by owner and statement as before, the buckets cumulative, and both sort keys
    run while the lock is free, so recording does not wait for the sorting."""
    found = timing.Timings()
    later, earlier = timing.Shape("bbbbbbbbbbbb", "SELECT b"), timing.Shape("aaaaaaaaaaaa", "SELECT a")
    found.request("POST", "/v1/z", "plain", 0.3)
    found.request("GET", "/v1/z", "long_poll", 0.002)
    found.request("GET", "/v1/a", "plain", 0.05)
    found.request("GET", "/v1/a", "plain", 0.6)
    found.statement("job y", later, 0.01)
    found.statement("job y", earlier, 0.02)
    found.statement("job x", later, 0.55)
    held: list[bool] = []
    route_order, statement_order = timing._route_order, timing._statement_order

    def checked_route(item: Any) -> Any:
        held.append(found._lock.locked())
        return route_order(item)

    def checked_statement(item: timing.StatementFigures) -> tuple[str, str]:
        held.append(found._lock.locked())
        return statement_order(item)

    monkeypatch.setattr(timing, "_route_order", checked_route)
    monkeypatch.setattr(timing, "_statement_order", checked_statement)
    taken = found.snapshot(interval=True)
    assert held == [False] * 6
    assert [(item.method, item.route, item.kind) for item in taken.routes] == [
        ("GET", "/v1/a", "plain"),
        ("GET", "/v1/z", "long_poll"),
        ("POST", "/v1/z", "plain"),
    ]
    first = taken.routes[0]
    assert (first.count, first.over, first.largest) == (2, 1, 0.6)
    assert first.seconds == pytest.approx(0.65)
    assert first.buckets[timing.bucket_index(0.05)] == 1
    assert first.buckets[-1] == 2
    assert list(first.buckets) == sorted(first.buckets)
    assert taken.statements == (
        timing.StatementFigures("job x", later, 1, 1, 0.55, 0.55),
        timing.StatementFigures("job y", earlier, 1, 0, 0.02, 0.02),
        timing.StatementFigures("job y", later, 1, 0, 0.01, 0.01),
    )
    assert taken.failures == 0
    found.written()  # the interval copy started the maxima anew
    after = found.snapshot()
    assert [item.largest for item in after.routes] == [0.0] * 3
    assert [item.largest for item in after.statements] == [0.0] * 3


def test_concurrent_recording_loses_no_maximum_and_no_count() -> None:
    """Requests recorded from several threads while the textfile job copies and writes again and again: every count
    arrives, and the one long request is the maximum of some written copy or of the final one, wherever it fell."""
    found = timing.Timings()

    def short_ones() -> None:
        for _ in range(5000):
            found.request("GET", "/v1/x", "plain", 0.001)

    def long_one() -> None:
        time.sleep(0.005)
        found.request("GET", "/v1/x", "plain", 9.0)

    threads = [threading.Thread(target=short_ones) for _ in range(4)]
    threads.append(threading.Thread(target=long_one))
    for thread in threads:
        thread.start()
    shown: list[float] = []
    while any(thread.is_alive() for thread in threads):
        copy = found.snapshot(interval=True)
        shown += [item.largest for item in copy.routes]
        found.written()
    for thread in threads:
        thread.join()
    final = found.snapshot()
    shown += [item.largest for item in final.routes]
    assert 9.0 in shown
    assert final.routes[0].count == 4 * 5000 + 1


def test_a_failed_textfile_write_keeps_the_interval_maximum(
    tmp_path: Path, figures: timing.Timings, writer: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    figures.request("GET", "/v1/a", "plain", 0.25)
    with monkeypatch.context() as patched:
        patched.setattr(textfile, "write_atomic", _raise)
        with pytest.raises(RuntimeError):
            textfile.write(writer, tmp_path, 1.0)
    assert figures.snapshot().routes[0].largest == 0.25
    text = textfile.write(writer, tmp_path, 2.0).read_text(encoding="utf-8")
    assert 'agent_hub_request_duration_seconds_max{method="GET",route="/v1/a",kind="plain"} 0.250000\n' in text
    assert figures.snapshot().routes[0].largest == 0.0


def test_the_figures_in_the_textfile(tmp_path: Path, figures: timing.Timings, writer: psycopg.Connection[Any]) -> None:
    figures.request("GET", "/v1/a/{b}", "plain", 0.55)
    figures.request("POST", '/v1/odd"route\\', "long_poll", 0.01)
    figures.statement("GET /v1/a/{b}", timing.Shape("0123456789ab", 'SELECT "x" FROM t'), 0.6)
    text = (textfile.write(writer, tmp_path, 1.0)).read_text(encoding="utf-8")
    named = 'method="GET",route="/v1/a/{b}",kind="plain"'
    assert f'agent_hub_request_duration_seconds_bucket{{{named},le="0.5"}} 0\n' in text
    assert f'agent_hub_request_duration_seconds_bucket{{{named},le="1"}} 1\n' in text
    assert f'agent_hub_request_duration_seconds_bucket{{{named},le="+Inf"}} 1\n' in text
    assert f"agent_hub_request_duration_seconds_sum{{{named}}} 0.550000\n" in text
    assert f"agent_hub_request_duration_seconds_count{{{named}}} 1\n" in text
    assert f"agent_hub_requests_over_budget_total{{{named}}} 1\n" in text
    assert f"agent_hub_request_duration_seconds_max{{{named}}} 0.550000\n" in text
    assert f"agent_hub_request_limit_seconds{{{named}}} 0.500000\n" in text
    assert 'route="/v1/odd\\"route\\\\",kind="long_poll"' in text
    statement = 'owner="GET /v1/a/{b}",statement="0123456789ab"'
    assert f"agent_hub_statements_total{{{statement}}} 1\n" in text
    assert f"agent_hub_statement_seconds_total{{{statement}}} 0.600000\n" in text
    assert f"agent_hub_statements_over_budget_total{{{statement}}} 1\n" in text
    assert f"agent_hub_statement_duration_seconds_max{{{statement}}} 0.600000\n" in text
    assert f"agent_hub_statement_limit_seconds{{{statement}}} 0.500000\n" in text
    assert 'agent_hub_statement_info{statement="0123456789ab",sql="SELECT \\"x\\" FROM t"} 1\n' in text
    assert "agent_hub_timing_failures_total 0\n" in text
    # the file was written: the next one starts the maxima of a new interval
    assert figures.snapshot().routes[0].largest == 0.0
    assert "agent_hub_request_duration_seconds" not in textfile.render(Sizes(1, ()), 1, 0.0)
    assert timing.label("a\nb") == "a\\nb"


def test_no_value_path_id_or_secret_reaches_a_line_or_a_figure(
    timed: HubHarness,
    lines: pytest.LogCaptureFixture,
    hub_pool: ConnectionPool[Any],
    slow_statements: statement_budget.SlowStatements,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What the requests and the statement below write, lines and figures alike. The figures begin after the start of
    the hub, as the captured lines do: a job of the start names the table `hub.token_usage` in its statements
    (ADR-2880)."""
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    timed.anon.get(f"/v1/test/timing/item/{PATH_ID}", headers={"Authorization": f"Bearer {SECRET}"})
    timed.anon.post(f"/v1/nothing/{PATH_ID}?{QUERY_NAME}={SECRET}", content=SECRET.encode())
    with timing.attributed("test.privacy"), hub_pool.connection() as connection:
        connection.execute(f"SELECT pg_sleep(0.51), '{SECRET}'")
    written = lines.text + "\n".join(timing.prom_lines(figures.snapshot()))
    assert "hub.request" in written
    assert "hub.statement" in written
    assert SECRET not in written
    assert PATH_ID not in written
    assert QUERY_NAME not in written
    assert "testclient" not in written  # no client address
    _take(slow_statements, "job test.privacy", "SELECT pg_sleep(?), ?")


def test_the_log_configuration_enables_the_timing_lines() -> None:
    settings = cli.log_config()
    assert settings["loggers"][timing.LOGGER] == {"handlers": ["default"], "level": "INFO", "propagate": False}
    assert settings["handlers"]["default"]["stream"] == "ext://sys.stderr"


def test_a_statement_waits_for_no_other_thread_and_every_one_is_counted() -> None:
    """Statements of several threads are all in the next copy, also those nobody added yet, and a thread that keeps the
    figures busy holds none of them up."""
    found, shape = timing.Timings(), timing.Shape("a" * 12, "SELECT 1")
    each = timing.FOLD_EVERY + 7

    def run() -> None:
        for _ in range(each):
            found.statement("job a", shape, 0.25, 0.5)

    threads = [threading.Thread(target=run) for _ in range(4)]
    with found._folding, found._lock:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        assert not any(thread.is_alive() for thread in threads)
    found.statement("job a", shape, 1.0, 0.5)
    [kept] = found.snapshot().statements
    assert (kept.owner, kept.shape, kept.count, kept.over) == ("job a", shape, 4 * each + 1, 1)
    assert (kept.seconds, kept.largest, kept.limit) == (each + 1.0, 1.0, 0.5)  # quarters add up exactly


def test_the_waiting_statements_are_added_by_one_of_their_threads() -> None:
    """The queue stays below `FOLD_EVERY` while a thread can add to the figures, and the longest statement of the next
    file is the longest since the last copy, whether it was added before or after that copy's write."""
    found, shape = timing.Timings(), timing.Shape("b" * 12, "SELECT 2")
    for _ in range(3 * timing.FOLD_EVERY + 1):
        found.statement("job b", shape, 0.125)
    assert len(found._ended) == 1
    assert found.snapshot(interval=True).statements[0].largest == 0.125
    found.statement("job b", shape, 0.0625)
    found.written()
    assert found.snapshot().statements[0].largest == 0.0625


def test_a_held_reader_never_lets_the_queue_grow_without_a_bound() -> None:
    """A thread waits once `MAX_ENDED` statements are queued, adds one share of them and goes on; none is lost."""
    found, shape = timing.Timings(), timing.Shape("c" * 12, "SELECT 3")
    done = threading.Event()

    def run() -> None:
        for _ in range(timing.MAX_ENDED + 10):
            found.statement("job c", shape, 0.25)
        done.set()

    thread = threading.Thread(target=run)
    with found._folding:
        thread.start()
        assert not done.wait(0.5)
        assert len(found._ended) == timing.MAX_ENDED
    thread.join(30)
    assert done.is_set()
    assert found.snapshot().statements[0].count == timing.MAX_ENDED + 10


@pytest.mark.parametrize("read", ["snapshot", "written", "statement"])
def test_a_statement_that_cannot_be_added_is_a_failure_and_stops_nobody(
    monkeypatch: pytest.MonkeyPatch, read: str
) -> None:
    """Who adds the waiting statements - a reader, or a thread after a statement of its own - goes on, the failure is
    counted once, and every other statement is in the figures."""
    found, shape = timing.Timings(), timing.Shape("d" * 12, "SELECT 4")
    errors: list[str] = []
    monkeypatch.setattr(timing.LOG, "error", lambda text, *_args, **_options: errors.append(text))
    found.statement("job d", shape, cast(float, "no number"))
    found.statement("job d", shape, 0.25)
    if read == "statement":
        for _ in range(timing.FOLD_EVERY - 2):
            found.statement("job d", shape, 0.25)
        assert len(found._ended) == 0
    else:
        getattr(found, read)()
    figures = found.snapshot()
    assert (figures.failures, len(errors)) == (1, 1)
    assert sum(item.over for item in figures.statements) == 0
    assert figures.statements[0].seconds == 0.25 * (timing.FOLD_EVERY - 1 if read == "statement" else 1)
