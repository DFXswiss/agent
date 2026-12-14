"""The duration of every hub request and statement (`agent_hub.http.timing`, owner rule of 2026-12-14: every API
call answers within 100 ms; 08-monitoring.md section 3.1): the clock of a plain route, an error answer, an unmatched
path, a stream, a long poll and a WebSocket; statements attributed to their route or job; the slow-statement line;
the histogram and the textfile; that no value, path ID or secret reaches a line or a figure; and that a failure of
the measurement never breaks a request or a statement."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from fastapi import WebSocket
from fastapi.responses import JSONResponse, StreamingResponse
from psycopg import sql
from psycopg_pool import ConnectionPool
from starlette.websockets import WebSocketDisconnect

from agent_hub import cli
from agent_hub.audit import recorder
from agent_hub.config import HubConfig
from agent_hub.db.pool import configure
from agent_hub.errors import HubError
from agent_hub.hostbridge import routes as hostbridge_routes
from agent_hub.http import timing
from agent_hub.http.context import Context
from agent_hub.http.pipeline import route_kind
from agent_hub.http.routing import HubRouter, make_spec, route_spec
from agent_hub.jobs import Job, JobRunner
from agent_hub.storage import textfile
from agent_hub.storage.sizes import Sizes
from tests.platform.hub.conftest import FixedClock, HubHarness, start_hub

SECRET = "sk-live-7f3a9c2e5b1d4a8f"
"""A value that looks like a secret: it must never reach a line or a figure."""
PATH_ID = "0192f3a0-0000-7000-8000-0000000000aa"
TEMPLATE = "/v1/test/timing/item/{item}"
STREAM_PAUSE = 0.3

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


@router.get("/v1/test/timing/stream", auth="anon", right="anon", streaming=True)
async def stream() -> StreamingResponse:
    async def parts() -> AsyncIterator[bytes]:
        yield b"first"
        await asyncio.sleep(STREAM_PAUSE)
        yield b"last"

    return StreamingResponse(parts(), media_type="text/plain")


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
    assert float(line["ms"]) >= float(line["db_ms"]) > 0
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
    response = timed.anon.get("/v1/test/timing/stream")
    assert response.content == b"firstlast"
    [line] = request_lines(lines)
    found = fields(line)
    assert (found["kind"], found["status"]) == ("stream", "200")
    assert float(found["ms"]) < STREAM_PAUSE * 1000


def test_a_long_poll_is_timed_with_its_kind(
    timed: HubHarness, figures: timing.Timings, lines: pytest.LogCaptureFixture
) -> None:
    assert timed.anon.post("/v1/test/timing/poll").json() == {"request": None}
    [line] = request_lines(lines)
    found = fields(line)
    assert (found["route"], found["kind"], found["status"]) == ("/v1/test/timing/poll", "long_poll", "200")
    assert float(found["ms"]) >= 50
    assert route_of(figures, "/v1/test/timing/poll").kind == "long_poll"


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


def test_a_new_connection_gets_the_timed_cursor(migrated_db: Any) -> None:
    with psycopg.connect(migrated_db.writer_url) as connection:
        configure(connection)
        assert connection.cursor_factory is timing.TimedCursor


def test_statements_of_a_job_are_attributed_to_it(hub_pool: ConnectionPool[Any], figures: timing.Timings) -> None:
    def run(context: Any) -> None:
        with context.pool.connection() as connection:
            connection.execute("SELECT %s::text", (SECRET,))

    runner = JobRunner([Job("test.timing", 60.0, run)], SimpleNamespace(pool=hub_pool))
    assert asyncio.run(runner.run_once(runner.jobs[0])) is True
    owners = {item.owner for item in figures.snapshot().statements if item.shape.text == "SELECT %s::text"}
    assert owners == {"job test.timing"}
    assert timing.CURRENT.get() is None


def test_a_slow_statement_writes_one_line(
    hub_pool: ConnectionPool[Any], figures: timing.Timings, lines: pytest.LogCaptureFixture
) -> None:
    with timing.attributed("test.slow"), hub_pool.connection() as connection:
        connection.execute("SELECT pg_sleep(0.12), %s::text", (SECRET,))
        connection.execute("SELECT 1")
    slow = [record for record in lines.records if record.getMessage().startswith("hub.statement ")]
    assert len(slow) == 1
    assert slow[0].levelno == logging.WARNING
    text = slow[0].getMessage()
    assert text.startswith('hub.statement owner="job test.slow" ms=')
    assert text.endswith('sql="SELECT pg_sleep(?), %s::text"')
    [found] = [item for item in figures.snapshot().statements if item.shape.text.startswith("SELECT pg_sleep")]
    assert (found.count, found.over) == (1, 1)
    assert found.largest >= 0.12


def test_shapes_carry_no_values() -> None:
    assert timing.shape_of("SELECT 'it''s'  ,\n 12.5, x1, %(name)s").text == "SELECT ? , ?, x1, %(name)s"
    assert timing.shape_of(b"SELECT 7").text == "SELECT ?"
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


def test_the_shapes_remembered_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(timing, "_SHAPES", {})
    monkeypatch.setattr(timing, "MAX_SHAPES", 1)
    first = timing.shape_of("SELECT a")
    assert timing.shape_of("SELECT a") is first
    second = timing.shape_of("SELECT b")
    assert timing.shape_of("SELECT b") == second
    assert list(timing._SHAPES) == ["SELECT a"]


def test_statement_figures_are_bounded() -> None:
    found = timing.Timings(max_statements=1)
    one, two = timing.Shape("a", "A"), timing.Shape("b", "B")
    found.statement("job x", one, 0.01)
    found.statement("job x", two, 0.2)
    found.statement("job x", one, 0.02)
    figures = {item.shape: item for item in found.snapshot().statements}
    assert figures[one].count == 2
    assert (figures[timing.OVERFLOW].count, figures[timing.OVERFLOW].over) == (1, 1)


# --- figures and textfile --------------------------------------------------------------------------------------------


def test_the_histogram_buckets_and_the_budget() -> None:
    assert timing.bucket_index(0.0) == 0
    assert timing.bucket_index(0.1) == timing.BUCKETS.index(0.1)
    assert timing.bucket_index(0.1001) == timing.BUCKETS.index(0.1) + 1
    assert timing.bucket_index(11.0) == len(timing.BUCKETS)
    assert timing.cumulative([1, 0, 2]) == (1, 1, 3)
    found = timing.Timings()
    for seconds in (0.004, 0.1, 0.1001, 20.0):
        found.request("GET", "/v1/x", "plain", seconds)
    [route] = found.snapshot(restart_window=True).routes
    assert route.buckets == (1, 1, 1, 1, 1, 2, 3, 3, 3, 3, 3, 3, 4)
    assert (route.count, route.over, route.largest) == (4, 2, 20.0)
    assert route.seconds == pytest.approx(20.2041)
    assert found.snapshot().routes[0].largest == 0.0  # a new window


def test_the_figures_in_the_textfile(tmp_path: Path, figures: timing.Timings, writer: psycopg.Connection[Any]) -> None:
    figures.request("GET", "/v1/a/{b}", "plain", 0.15)
    figures.request("POST", '/v1/odd"route\\', "long_poll", 0.01)
    figures.statement("GET /v1/a/{b}", timing.Shape("0123456789ab", 'SELECT "x" FROM t'), 0.2)
    text = (textfile.write(writer, tmp_path, 1.0)).read_text(encoding="utf-8")
    named = 'method="GET",route="/v1/a/{b}",kind="plain"'
    assert f'agent_hub_request_duration_seconds_bucket{{{named},le="0.1"}} 0\n' in text
    assert f'agent_hub_request_duration_seconds_bucket{{{named},le="0.25"}} 1\n' in text
    assert f'agent_hub_request_duration_seconds_bucket{{{named},le="+Inf"}} 1\n' in text
    assert f"agent_hub_request_duration_seconds_sum{{{named}}} 0.150000\n" in text
    assert f"agent_hub_request_duration_seconds_count{{{named}}} 1\n" in text
    assert f"agent_hub_requests_over_budget_total{{{named}}} 1\n" in text
    assert f"agent_hub_request_duration_seconds_max{{{named}}} 0.150000\n" in text
    assert 'route="/v1/odd\\"route\\\\",kind="long_poll"' in text
    statement = 'owner="GET /v1/a/{b}",statement="0123456789ab"'
    assert f"agent_hub_statements_total{{{statement}}} 1\n" in text
    assert f"agent_hub_statement_seconds_total{{{statement}}} 0.200000\n" in text
    assert f"agent_hub_statements_over_budget_total{{{statement}}} 1\n" in text
    assert f"agent_hub_statement_duration_seconds_max{{{statement}}} 0.200000\n" in text
    assert 'agent_hub_statement_info{statement="0123456789ab",sql="SELECT \\"x\\" FROM t"} 1\n' in text
    assert "agent_hub_timing_failures_total 0\n" in text
    # the file was written: the next one starts the maxima of a new interval
    assert figures.snapshot().routes[0].largest == 0.0
    assert "agent_hub_request_duration_seconds" not in textfile.render(Sizes(1, ()), 1, 0.0)
    assert timing.label("a\nb") == "a\\nb"


def test_no_value_path_id_or_secret_reaches_a_line_or_a_figure(
    timed: HubHarness, figures: timing.Timings, lines: pytest.LogCaptureFixture, hub_pool: ConnectionPool[Any]
) -> None:
    timed.anon.get(f"/v1/test/timing/item/{PATH_ID}", headers={"Authorization": f"Bearer {SECRET}"})
    timed.anon.post(f"/v1/nothing/{PATH_ID}?token={SECRET}", content=SECRET.encode())
    with timing.attributed("test.privacy"), hub_pool.connection() as connection:
        connection.execute(f"SELECT pg_sleep(0.11), '{SECRET}'")
    written = lines.text + "\n".join(timing.prom_lines(figures.snapshot()))
    assert "hub.request" in written
    assert "hub.statement" in written
    assert SECRET not in written
    assert PATH_ID not in written
    assert "token" not in written
    assert "testclient" not in written  # no client address


def test_the_log_configuration_enables_the_timing_lines() -> None:
    settings = cli.log_config()
    assert settings["loggers"][timing.LOGGER] == {"handlers": ["default"], "level": "INFO", "propagate": False}
