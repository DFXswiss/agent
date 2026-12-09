"""U-RUN-sync (hub lanes, c92f3ca0): the runner's hub client against an exhausted connection pool (05-runner.md section
2.3).

On 2026-12-08 a runner failed every hub request with `hub_unreachable` (`PoolTimeout`, `ConnectError`, `ReadTimeout`)
for over an hour while the hub answered other devices and a fresh connection; only a restart helped. A real HTTP/1.1
server on a loopback port stands for the hub here: it answers like the hub (signed by the pinned key), holds a request
without an answer (`/v1/device/hold`), answers late (`/v1/device/slow`) or lets its answer trickle in one byte at a
time (`/v1/device/trickle`). The client's real httpx pools are made small so that a few such requests exhaust them:

- a full pool fails the next request of its lane with `PoolTimeout` and counts it;
- large transfers (`bulk`) and the requests that steer the device (`control`) have pools of their own;
- a trickling answer ends at the lane's deadline and gives its connection back;
- a lane that keeps failing while a probe on a fresh connection gets an answer is rebuilt and reports it; a probe that
  fails too changes nothing.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from agent_cli.keys import response_text
from agent_runner.encoding import b64u_encode
from agent_runner.sync import http
from agent_runner.sync.http import (
    BULK,
    CONTROL,
    HubClient,
    HubEvent,
    HubRefusal,
    HubTransportError,
    format_time,
    lane_of,
    sha256_hex,
)

KEY_ID = "device." + "cd" * 16
SMALL = {CONTROL: 2, BULK: 1, http.PROBE: 1}
"""Pool bounds of these tests: two connections steer, one transfers."""


@dataclass
class Hub:
    """A loopback HTTP/1.1 server that answers like the hub; the path decides how (module docstring)."""

    key: Ed25519PrivateKey
    paths: list[str] = field(default_factory=list)
    connections: int = 0
    slow_s: float = 1.0

    def signed(self, headers: dict[str, str], body: bytes) -> bytes:
        """The head of a signed `200` answer with `body`."""
        found = hub_headers(self.key, headers, 200, body)
        lines = "".join(f"{name}: {value}\r\n" for name, value in found.items())
        head = f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n"
        return f"{head}{lines}\r\n".encode()

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        try:
            while True:
                try:
                    head = await reader.readuntil(b"\r\n\r\n")
                except (asyncio.IncompleteReadError, ConnectionError):
                    return
                lines = head.decode("ascii").split("\r\n")
                headers = {k.lower(): v.strip() for k, _, v in (line.partition(":") for line in lines[1:] if line)}
                await reader.readexactly(int(headers.get("content-length", "0")))
                path = lines[0].split(" ")[1]
                self.paths.append(path)
                if path == "/v1/device/hold":
                    await reader.read()  # never answers; ends when the client closes the connection
                    return
                if path == "/v1/device/slow":
                    await asyncio.sleep(self.slow_s)
                if path == "/v1/device/trickle":  # one byte every 50 ms: 10 s for the whole answer
                    body = b'{"ok":true,"pad":"' + b"x" * 200 + b'"}'
                    writer.write(self.signed(headers, body))
                    for byte in body:
                        writer.write(bytes([byte]))
                        await writer.drain()
                        await asyncio.sleep(0.05)
                    continue
                body = b'{"ok":true}'
                writer.write(self.signed(headers, body) + body)
                await writer.drain()
        except ConnectionError:
            return  # the client ended the request (a deadline, a closed pool)
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()


def hub_headers(key: Ed25519PrivateKey, request: Any, status: int, body: bytes) -> dict[str, str]:
    """The hub's signature headers of an answer to `request` (its lower-case headers)."""
    hub_time = format_time(time.time())
    text = response_text(
        request["agent-key"], request["agent-nonce"], request["agent-time"], status, hub_time, sha256_hex(body)
    )
    signature = b64u_encode(key.sign(text.encode()))
    return {"Agent-Hub-Key": "hub-1", "Agent-Hub-Time": hub_time, "Agent-Hub-Signature": signature}


def signed_response(key: Ed25519PrivateKey, request: httpx.Request, status: int, data: object) -> httpx.Response:
    """A signed answer of the hub for a mocked transport."""
    body = json.dumps(data).encode()
    return raw_response(status, body, hub_headers(key, request.headers, status, body))


def raw_response(status: int, body: bytes, headers: dict[str, str] | None = None) -> httpx.Response:
    """An answer of a mocked transport whose body the client still streams (`content=` would read it at once)."""
    return httpx.Response(status, headers=headers or {}, stream=httpx.ByteStream(body))


@contextlib.asynccontextmanager
async def serve(hub: Hub) -> AsyncIterator[str]:
    server = await asyncio.start_server(hub.handle, "127.0.0.1", 0)
    try:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    finally:
        server.close()


@dataclass
class Clock:
    now: float = 100.0

    def __call__(self) -> float:
        return self.now


def client_for(url: str, key: Ed25519PrivateKey, **extra: Any) -> HubClient:
    public = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    settings: dict[str, Any] = {"timeout": httpx.Timeout(5.0, pool=0.2), "heal_failures": 1000, **extra}
    return HubClient(hub_url=url, key_id=KEY_ID, signing_key=Ed25519PrivateKey.generate(), hub_key=public, **settings)


def stats(client: HubClient, lane: str) -> http.LaneStats:
    return next(found for found in client.stats() if found.lane == lane)


async def until(predicate: Any, seconds: float = 3.0) -> None:
    end = time.monotonic() + seconds
    while not predicate():
        assert time.monotonic() < end, "condition not reached"
        await asyncio.sleep(0.01)


@pytest.fixture
def small_pools(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http, "LANE_CONNECTIONS", SMALL)


def run(body: Any) -> None:
    asyncio.run(body())


# -- lanes ------------------------------------------------------------------------------------------------------------


def test_large_bodies_and_context_chunks_go_through_the_bulk_lane() -> None:
    assert lane_of("/v1/device/inbox?after=3", b"") == CONTROL
    assert lane_of("/v1/device/outbox", b"x" * http.BULK_BODY_BYTES) == CONTROL
    assert lane_of("/v1/device/outbox", b"x" * (http.BULK_BODY_BYTES + 1)) == BULK
    assert lane_of("/v1/device/contexts/01a2/chunks/0", b"") == BULK
    assert lane_of("/v1/device/contexts/01a2/commit", b"{}") == CONTROL
    assert (http.LANE_CONNECTIONS[CONTROL], http.LANE_CONNECTIONS[BULK]) == (100, 8)


@pytest.mark.usefixtures("small_pools")
def test_a_full_pool_fails_the_next_request_with_pool_timeout() -> None:
    """The finding of 2026-12-08: requests that hold their connections exhaust the pool, and the next request of the
    lane gets no connection (`PoolTimeout`) although the hub answers."""
    hub = Hub(Ed25519PrivateKey.generate())

    async def body() -> None:
        async with serve(hub) as url:
            client = client_for(url, hub.key)
            held = [asyncio.create_task(client.request("GET", "/v1/device/hold")) for _ in range(2)]
            await until(lambda: hub.paths.count("/v1/device/hold") == 2)
            assert stats(client, CONTROL).in_flight == 2
            with pytest.raises(HubTransportError) as raised:
                await client.request("GET", "/v1/device/state")
            assert raised.value.describe() == "reason=hub_unreachable cause=PoolTimeout"
            control = stats(client, CONTROL)
            assert (control.pool_timeouts, control.failure_streak, control.max_connections) == (1, 1, 2)
            assert stats(client, BULK).pool_timeouts == 0
            await client.aclose()
            failed = await asyncio.gather(*held, return_exceptions=True)
        assert all(isinstance(item, HubTransportError) for item in failed)
        assert hub.connections == 2

    run(body)


@pytest.mark.usefixtures("small_pools")
def test_large_transfers_never_take_the_connections_that_steer_the_device() -> None:
    """A slow upload fills the bulk lane; the steering requests still get answers, and only a second large transfer
    waits for the bulk lane."""
    hub = Hub(Ed25519PrivateKey.generate(), slow_s=1.5)
    chunk = {"session_id": "s", "ct": "x" * (http.BULK_BODY_BYTES + 1)}

    async def body() -> None:
        async with serve(hub) as url:
            client = client_for(url, hub.key)
            try:
                upload = asyncio.create_task(client.request("PUT", "/v1/device/slow", chunk))
                await until(lambda: "/v1/device/slow" in hub.paths)
                assert stats(client, BULK).in_flight == 1
                for _ in range(3):
                    assert await client.request("GET", "/v1/device/state") == {"ok": True}
                with pytest.raises(HubTransportError) as raised:
                    await client.request("GET", "/v1/device/contexts/o1/chunks/0")
                assert raised.value.cause == "PoolTimeout"
                assert await upload == {"ok": True}
            finally:
                await client.aclose()
        assert (stats(client, BULK).pool_timeouts, stats(client, CONTROL).pool_timeouts) == (1, 0)

    run(body)


def test_a_trickling_answer_ends_at_the_deadline_and_gives_its_connection_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every byte arrives well within the read timeout, so httpx alone would wait 10 s; the lane's deadline ends the
    attempt, and the lane's only connection is free for the next request."""
    monkeypatch.setattr(http, "LANE_CONNECTIONS", {CONTROL: 1, BULK: 1, http.PROBE: 1})
    hub = Hub(Ed25519PrivateKey.generate())

    async def body() -> None:
        async with serve(hub) as url:
            client = client_for(url, hub.key, deadlines={CONTROL: 0.5})
            try:
                started = time.monotonic()
                with pytest.raises(HubTransportError) as raised:
                    await client.request("GET", "/v1/device/trickle")
                assert time.monotonic() - started < 3.0
                assert raised.value.describe() == "reason=hub_unreachable reused=no cause=DeadlineExceeded"
                assert stats(client, CONTROL).deadlines == 1
                assert stats(client, CONTROL).in_flight == 0
                assert await client.request("GET", "/v1/device/state") == {"ok": True}
                assert stats(client, CONTROL).failure_streak == 0
            finally:
                await client.aclose()

    run(body)


# -- self-healing -----------------------------------------------------------------------------------------------------


@pytest.mark.usefixtures("small_pools")
def test_a_stuck_lane_is_rebuilt_when_a_fresh_connection_gets_an_answer() -> None:
    """The control pool is full of requests that never end; after the threshold the probe gets an answer on a fresh
    connection, the lane gets a new pool, the hung requests end and the next request is answered."""
    hub = Hub(Ed25519PrivateKey.generate())
    clock = Clock()
    events: list[HubEvent] = []

    async def record(event: HubEvent) -> None:
        events.append(event)

    async def body() -> None:
        async with serve(hub) as url:
            client = client_for(
                url, hub.key, heal_failures=3, heal_after_s=30.0, clock=clock, on_event=record, probe_every_s=60.0
            )
            try:
                held = [asyncio.create_task(client.request("GET", "/v1/device/hold")) for _ in range(2)]
                await until(lambda: hub.paths.count("/v1/device/hold") == 2)
                for _ in range(3):  # three failures within 30 s: not due yet
                    with pytest.raises(HubTransportError):
                        await client.request("POST", "/v1/device/outbox", {"items": []})
                    clock.now += 5.0
                assert events == []
                assert "/v1/device/state" not in hub.paths
                assert stats(client, CONTROL).unreachable_s == 15.0
                clock.now += 20.0
                with pytest.raises(HubTransportError):  # the fourth, 35 s after the first: probe and rebuild
                    await client.request("POST", "/v1/device/outbox", {"items": []})
                assert events == [HubEvent("rebuilt", CONTROL, 4, 35.0, "PoolTimeout")]
                assert hub.paths.count("/v1/device/state") == 1
                failed = await asyncio.gather(*held, return_exceptions=True)  # the old pool was closed under them
                assert [getattr(item, "reason", None) for item in failed] == ["hub_unreachable"] * 2
                assert stats(client, CONTROL).rebuilds == 1
                assert await client.request("POST", "/v1/device/outbox", {"items": []}) == {"ok": True}
                control = stats(client, CONTROL)
                assert (control.failure_streak, control.unreachable_s, control.in_flight) == (0, 0.0, 0)
            finally:
                await client.aclose()

    run(body)


def test_no_rebuild_while_the_hub_does_not_answer_a_fresh_connection_either() -> None:
    """The probe fails too: the event `probe_failed` names its cause, nothing is rebuilt, and the next probe waits for
    `probe_every_s`."""
    calls: list[str] = []
    clock = Clock()
    events: list[HubEvent] = []

    def down(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        raise httpx.ConnectError("connection refused")

    async def record(event: HubEvent) -> None:
        events.append(event)

    async def body() -> None:
        client = client_for(
            "http://hub.test",
            Ed25519PrivateKey.generate(),
            transport=httpx.MockTransport(down),
            heal_failures=2,
            heal_after_s=0.0,
            clock=clock,
            on_event=record,
        )
        try:
            for _ in range(4):
                with pytest.raises(HubTransportError):
                    await client.request("GET", "/v1/device/inbox")
            assert events == [HubEvent("probe_failed", CONTROL, 2, 0.0, "ConnectError")]
            clock.now += http.PROBE_EVERY_S
            with pytest.raises(HubTransportError):
                await client.request("GET", "/v1/device/inbox")
            assert [event.kind for event in events] == ["probe_failed", "probe_failed"]
            assert events[1].failures == 5
            assert calls.count(http.PROBE_TARGET) == 2
            assert stats(client, CONTROL).rebuilds == 0
        finally:
            await client.aclose()

    run(body)


@pytest.mark.parametrize(
    ("answer", "cause"),
    [("unsigned", "response_unsigned"), ("late", "DeadlineExceeded")],
)
def test_a_probe_without_a_verified_answer_in_time_is_a_failed_probe(answer: str, cause: str) -> None:
    events: list[HubEvent] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != http.PROBE_TARGET:
            raise httpx.PoolTimeout("no connection")
        if answer == "late":
            await asyncio.sleep(1.0)
        return raw_response(200, b'{"ok":true}')

    async def record(event: HubEvent) -> None:
        events.append(event)

    async def body() -> None:
        client = client_for(
            "http://hub.test",
            Ed25519PrivateKey.generate(),
            transport=httpx.MockTransport(handler),
            heal_failures=1,
            heal_after_s=0.0,
            probe_deadline_s=0.1,
            on_event=record,
        )
        try:
            with pytest.raises(HubTransportError):
                await client.request("GET", "/v1/device/inbox")
        finally:
            await client.aclose()
        assert [(event.kind, event.cause) for event in events] == [("probe_failed", cause)]

    run(body)


def pool_full_but_probe_answered(key: Ed25519PrivateKey) -> httpx.MockTransport:
    """Every request of a lane finds its pool full; the probe on its own connection gets a signed answer."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != http.PROBE_TARGET:
            raise httpx.PoolTimeout("full")
        return signed_response(key, request, 200, {"ok": True})

    return httpx.MockTransport(handler)


def test_a_rebuild_without_a_listener_or_with_a_failing_one_changes_nothing_else() -> None:
    """The event goes nowhere without `on_event`, and a failing listener does not fail the request that healed."""
    key = Ed25519PrivateKey.generate()

    async def broken(_event: HubEvent) -> None:
        raise RuntimeError("store gone")

    async def body() -> None:
        for listener in (None, broken):
            transport = pool_full_but_probe_answered(key)
            client = client_for(
                "http://hub.test", key, transport=transport, heal_failures=1, heal_after_s=0.0, on_event=listener
            )
            try:
                with pytest.raises(HubTransportError) as raised:
                    await client.request("GET", "/v1/device/inbox")
                assert raised.value.cause == "PoolTimeout"
                assert stats(client, CONTROL).rebuilds == 1
            finally:
                await client.aclose()

    run(body)


def test_a_rebuild_that_does_not_help_keeps_counting_and_rebuilds_once_a_minute() -> None:
    """Only an answer ends the failures in a row: a lane whose new pools fail as well passes the alert's 600 s and is
    rebuilt once per `PROBE_EVERY_S`, each time with the time since its first failure."""
    key = Ed25519PrivateKey.generate()
    clock = Clock()
    events: list[HubEvent] = []

    async def record(event: HubEvent) -> None:
        events.append(event)

    async def body() -> None:
        client = client_for(
            "http://hub.test",
            key,
            transport=pool_full_but_probe_answered(key),
            heal_failures=1,
            heal_after_s=0.0,
            clock=clock,
            on_event=record,
        )
        try:
            for _ in range(25):  # a failure every 30 s from 100 to 820
                with pytest.raises(HubTransportError):
                    await client.request("GET", "/v1/device/inbox")
                clock.now += 30.0
            control = stats(client, CONTROL)
            assert (control.rebuilds, control.failure_streak, control.unreachable_s) == (13, 25, 750.0)
            assert {event.kind for event in events} == {"rebuilt"}
            assert [event.seconds for event in events][-2:] == [660.0, 720.0]
        finally:
            await client.aclose()

    run(body)


def test_an_idle_lane_with_an_old_failure_is_no_outage() -> None:
    """One failure and then no request for longer than `QUIET_S` (the bulk lane at night): the figures are 0, and the
    next failure starts a new count."""
    clock = Clock()

    def down(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    async def body() -> None:
        key = Ed25519PrivateKey.generate()
        client = client_for("http://hub.test", key, transport=httpx.MockTransport(down), clock=clock)
        try:
            with pytest.raises(HubTransportError):
                await client.request("PUT", "/v1/device/contexts/o1/chunks/0", {"ct": ""})
            clock.now += 60.0
            assert (stats(client, BULK).failure_streak, stats(client, BULK).unreachable_s) == (1, 60.0)
            clock.now += http.QUIET_S
            assert (stats(client, BULK).failure_streak, stats(client, BULK).unreachable_s) == (0, 0.0)
            with pytest.raises(HubTransportError):
                await client.request("PUT", "/v1/device/contexts/o1/chunks/0", {"ct": ""})
            clock.now += 30.0
            assert (stats(client, BULK).failure_streak, stats(client, BULK).unreachable_s) == (1, 30.0)
        finally:
            await client.aclose()

    run(body)


def test_a_cancelled_request_still_closes_the_old_pool_and_reports_the_rebuild() -> None:
    """The request that healed the lane is cancelled while the rebuild is reported (a hedged push's slower copy, the
    daemon's shutdown): the report still arrives, and `aclose` waits for it."""
    key = Ed25519PrivateKey.generate()
    entered, gate = asyncio.Event(), asyncio.Event()
    events: list[HubEvent] = []

    async def slow(event: HubEvent) -> None:
        entered.set()
        await gate.wait()
        events.append(event)

    async def body() -> None:
        client = client_for(
            "http://hub.test",
            key,
            transport=pool_full_but_probe_answered(key),
            heal_failures=1,
            heal_after_s=0.0,
            on_event=slow,
        )
        healing = asyncio.create_task(client.request("GET", "/v1/device/inbox"))
        await entered.wait()
        healing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await healing
        assert events == []
        assert stats(client, CONTROL).rebuilds == 1
        asyncio.get_running_loop().call_later(0.05, gate.set)
        await client.aclose()
        assert [event.kind for event in events] == ["rebuilt"]

    run(body)


def test_a_verified_refusal_ends_the_failures_in_a_row() -> None:
    """The hub answered: a verified refusal (and every other verified answer) ends the lane's failures in a row."""
    key = Ed25519PrivateKey.generate()
    attempts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(request.url.path)
        if len(attempts) == 1:
            raise httpx.ReadTimeout("slow")
        return signed_response(key, request, 404, {"error": "not_found"})

    async def body() -> None:
        client = client_for("http://hub.test", key, transport=httpx.MockTransport(handler))
        try:
            with pytest.raises(HubTransportError):
                await client.request("GET", "/v1/device/thing")
            assert stats(client, CONTROL).failure_streak == 1
            with pytest.raises(HubRefusal) as refused:
                await client.request("GET", "/v1/device/thing")
            assert refused.value.code == "not_found"
            assert stats(client, CONTROL).failure_streak == 0
        finally:
            await client.aclose()

    run(body)


def test_an_answer_that_does_not_verify_neither_counts_nor_ends_the_failures() -> None:
    key = Ed25519PrivateKey.generate()
    attempts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(request.url.path)
        if len(attempts) == 1:
            raise httpx.ConnectTimeout("slow")
        return raw_response(502, b"bad gateway")

    async def body() -> None:
        client = client_for("http://hub.test", key, transport=httpx.MockTransport(handler))
        try:
            with pytest.raises(HubTransportError):
                await client.request("GET", "/v1/device/thing")
            with pytest.raises(HubTransportError) as unsigned:
                await client.request("GET", "/v1/device/thing")
            assert unsigned.value.reason == "response_unsigned"
            assert stats(client, CONTROL).failure_streak == 1
        finally:
            await client.aclose()

    run(body)


# -- edges of the transport -------------------------------------------------------------------------------------------


def test_a_request_on_a_closed_lane_is_a_transport_error_and_other_runtime_errors_stay() -> None:
    async def body() -> None:
        client = client_for("http://hub.test", Ed25519PrivateKey.generate())
        await client._client.aclose()
        with pytest.raises(HubTransportError) as raised:
            await client.request("GET", "/v1/device/state")
        assert raised.value.describe() == "reason=hub_unreachable cause=ClientRebuilt"
        await client.aclose()

        def broken(_request: httpx.Request) -> httpx.Response:
            raise RuntimeError("a bug of the transport")

        other = client_for("http://hub.test", Ed25519PrivateKey.generate(), transport=httpx.MockTransport(broken))
        try:
            with pytest.raises(RuntimeError, match="a bug"):
                await other.request("GET", "/v1/device/state")
            assert stats(other, CONTROL).in_flight == 0
        finally:
            await other.aclose()

    run(body)


def test_the_injected_transport_is_shared_by_the_lanes_and_closed_once() -> None:
    closed: list[int] = []

    class Counting(httpx.MockTransport):
        async def aclose(self) -> None:
            closed.append(1)

    async def body() -> None:
        transport = Counting(lambda _request: httpx.Response(500))
        client = client_for("http://hub.test", Ed25519PrivateKey.generate(), transport=transport)
        await client.aclose()
        assert closed == [1]
        assert [found.lane for found in client.stats()] == [CONTROL, BULK]

    run(body)


def test_closing_an_old_pool_that_hangs_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http, "CLOSE_WAIT_S", 0.05)

    class Hanging:
        async def aclose(self) -> None:
            await asyncio.sleep(10)

    async def body() -> None:
        started = time.monotonic()
        await HubClient._close_quietly(Hanging())  # type: ignore[arg-type]
        assert time.monotonic() - started < 1.0

    run(body)


def test_the_answer_of_the_probe_is_capped_like_every_answer() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != http.PROBE_TARGET:
            raise httpx.PoolTimeout("full")
        return raw_response(200, json.dumps({"pad": "x" * 64}).encode())

    events: list[HubEvent] = []

    async def record(event: HubEvent) -> None:
        events.append(event)

    async def body() -> None:
        client = client_for(
            "http://hub.test",
            Ed25519PrivateKey.generate(),
            transport=httpx.MockTransport(handler),
            heal_failures=1,
            heal_after_s=0.0,
            max_response_bytes=16,
            on_event=record,
        )
        try:
            with pytest.raises(HubTransportError):
                await client.request("GET", "/v1/device/inbox")
        finally:
            await client.aclose()
        assert [(event.kind, event.cause) for event in events] == [("probe_failed", "response_too_large")]

    run(body)
